# Outbound digests and the data health check

> Moved verbatim from CLAUDE.md on 2026-11-28 (CLAUDE.md is now a short index). Code: `health_check.py`, `adops_mail.py`; schedules in `docs/azure_scheduler.md`.

## Outbound daily digests

| Digest | Script | Workflow | Recipients (var) | Subject |
|---|---|---|---|---|
| ~~Betting CPA (Spinfinite, IO1109)~~ **RETIRED** | `betting_daily_update.py` | `.github/workflows/betting_daily_digest.yml` | `BETTING_DIGEST_TO` (var) / `BETTING_DIGEST_CC` (var, optional) | `Newsweek Betting CPA digest — <yesterday>` |
| ~~Weekly deal health (zero-bid PMP/PG deals)~~ **RETIRED** | `python -m deal_health` | ~~`.github/workflows/weekly_report.yml`~~ (deleted) | was hard-coded in the workflow (am@, adops@, revops@ + 3 sellers) | `Weekly Deal Health — <date>` |
| Direct campaign check | `direct_digest.py` | `.github/workflows/direct_digest.yml` | `DIRECT_DIGEST_TO` (var, **adops@newsweek.com** since 2026-12-01; code default roger.hirano@newsweek.com) + `DIRECT_DIGEST_CC` (var: am@newsweek.com, revops@newsweek.com; dropped on one-off `-f to=` runs) | `Direct check — N to fix in GAM, N new, N still open (<day>)` / `— ✅ nothing to flag` |
| Data health check | `health_check.py` | `.github/workflows/health_check.yml` | `HEALTH_DIGEST_TO` (var, **adops@newsweek.com** since 2026-11-27; code default roger.hirano@newsweek.com) | `Yield health — ✅ all data up to date (<day>)` / `❌ N problems need a look (<day>)` |

The health check runs after the sweep and verifies prod data invariants: DV
`line_item_id` hygiene (the ".0" float-suffix canary from #151), DV↔GAM join
rate ≥90%, per-table freshness (same-day sources must have yesterday's date;
Pubmatic +1 day, DV may lag 3; OpenSincera's four tables by `_pulled_at`
within 26h), and that the latest `refresh.yml` run succeeded within 26h.
The email leads with **plain-English lines, failures first** (each check sets
`CheckResult.friendly`, e.g. "Magnite by site: data through Fri Nov 27"; table
names map through `TABLE_LABELS`), with the technical name/detail of every
check in a "Technical details" section at the end. (A Supabase-only "public RLS
hygiene" check and the RLS lockdown at table creation were removed 2026-11-28 —
Azure Postgres has no public REST API to lock down.) **Auto-remediation:** when
a *remediable* check fails (stale table / failed sweep), the script
re-dispatches `refresh.yml` itself, waits for it, re-checks everything, and
reports the final state — transient upstream failures heal hands-free. Code-level failures (id format, join
rate) are reported as needing a human; a re-pull can't fix those. Disable
with `HEALTH_AUTO_REMEDIATE=0` or the workflow's `remediate` input.
**Retry ladder:** seconds-scale blips are retried inside the clients
(Magnite 429 ×10 / 5xx ×3, GAM SOAP ×3, Supabase pooler connect ×4 — the
six parallel sweep jobs stampede the pooler at 09:00 UTC and the initial
connect can time out, 2026-06-11); the 09:45 UTC check re-runs the sweep
once, immediately (the sweep itself fires 09:00 UTC / 05:00 ET); the
13:45 UTC follow-up check retries once more ~4h later. **No email while a retry is still coming:** a run before 09:00 ET (`HEALTH_FINAL_HOUR_ET`) whose every failure is fixable by a re-run (stale data, failed sweep) re-runs the sweep and stays quiet; the 09:45 ET run (or the 18:00 UTC dead-man) reports the outcome. Green, or a failure a re-run can't fix (id format, join rate), sends at once. **One health email per
ET day, at most** (since 2026-12-01): the first run that sends claims the
day in table `health_mail_log` (atomic insert); every later run re-checks
and remediates silently, red or green. Not clock-based — GitHub cron drifts
6-8h and an hour-based gate once silenced entire green days (2026-06-11).
The sweep jobs no longer email their own warnings (that sent ~9 mails on
2026-12-01); the health email lists them under "Notes from the refresh",
read from the latest `refresh.yml` run's job logs (`sweep_notes()`).
`SWEEP_ALERT_EMAIL=1` on a job turns its own alert back on. The email
has one ✅ line per source and adds "Technical details" only for failures.
`health_check.yml` and `refresh.yml` each run one at a time (`concurrency:`),
so the two dispatches that arrive together each morning can't start two
parallel sweeps. Max two
sweep re-runs/day — anything still failing after that needs a human, and
the ❌ email + red Actions run says so. The
subject carries the verdict, so a ✅ day needs no opening; set repo
var `HEALTH_DIGEST_ONLY_FAILURES=1` to silence every green email. It is
triggered by **Azure Logic App `la-sched-yield-health-check`** at
05:45 + 09:45 ET (since 2026-11-27; see `docs/azure_scheduler.md` — it
replaced the launchd job on Roger's Mac, `com.newsweek.yield-health-check`;
redundant fires are free thanks to the one-email-per-day claim). GitHub-native cron
drifts hours late and auto-disables after 60 days of repo inactivity, so it
is not the trigger of record. One `schedule:` cron remains (18:00 UTC) as a **dead-man
fallback**: quiet when an earlier run already sent today's verdict, but
if the Mac is off all day or gh auth breaks it becomes the first run of
the day and the verdict still goes out — late, which is the tell. The
script exits non-zero on any failing check, so the Actions run goes red
and GitHub's failure email fires as a second signal.

## Direct campaign check (daily email)

`direct_digest.py` mails adops@ one list every day at 09:00 ET (Logic App
`la-sched-yield-direct-digest`; an 11:00 ET backup run sends only if the 09:00
one didn't) of the Direct line items that need action. Lines are graded by the
Campaigns view's own prepared frame (`next/api/campaigns._build`) plus a
read-only GAM read at send time (creatives, delivery forecast, delivery setting,
the settings snapshot). Rules: `dashboard_logic.direct_line_issues`,
`gam_line_issues`, `digest_rows`; tests: `tests/test_direct_digest.py`.

### Sections — by what ops has to do

| Section | What lands there | Act today when |
|---|---|---|
| **Fix in GAM today** | running line with no delivery; running or starting-by-tomorrow line whose GAM status can't serve (Paused, Needs creatives, …) or with no active creative / an expected size without one; delivery set to "As fast as possible"; no DV invalid-traffic avoidance (`ids` ≠ 1) where DV applies | no delivery 2+ days or never; not live or no creatives and starting by tomorrow; ASAP always |
| **Won't deliver as planned** | pace under 90% of target; GAM forecast under goal; (setting unreadable) on course to reach goal more than 3 days early | pace under 75% and the last 3 days' average doesn't cover the daily need; forecast under 80% and running or starting today |
| **Quality drops** | viewability or completion down 10+ pts yesterday, CTR halved, lifetime viewability under half its benchmark, DV SIVT ≥ 3% | SIVT ≥ 10% |
| **Starting in the next 7 days** | the same GAM checks (creatives, forecast, ASAP) on lines that start after tomorrow | never (there's still time) |

A line with several problems in one section is one row with every problem
listed; the headline number is its first problem's.

### Why the numbers are what they are (`DIGEST_DEFAULTS`)

Change any of them per key in the dashboard settings JSON under
`direct_digest` — no code change. Know what you trade:

- **Forecast 90% (95% in the last 10 days), two runs in a row.** GAM's
  forecast swings 10–20 pts day to day early in a flight and on contended
  inventory; at 95% the section filled with lines that ended up fine. In the
  last 10 days a shortfall is a makegood, so the bar rises. A one-day dip
  never shows (`confirm`).
- **Pace: 3-day average, not yesterday.** One big or empty day flips
  "catching up" back and forth.
- **Runs out early: > 3 days before the end, only when GAM isn't pacing.**
  GAM slows Evenly and Frontloaded lines down near the end itself, so
  straight-line arithmetic on them is noise (the first real run flagged a
  Frontloaded line "19 days early"). It applies when the delivery setting
  couldn't be read; ASAP lines get their own check.
- **ASAP:** a Direct line set to "As fast as possible" spends its goal and
  stops. If an IO really asks for it, put "ASAP" in the line's GAM notes and
  the check skips it.
- **SIVT: Watch from 3%, Act today from 10%; 1,000+ DV-monitored ads.** It's a
  DoubleVerify/seller conversation, not a GAM fix; tiny samples read 60–100% —
  **unless the line doesn't target `ids` ≠ 1** (GAM key `ids`, "DV Invalid
  Traffic Avoidance", values 0/1; Roger, 2026-12-01). Then it's a GAM fix: the
  row moves to *Fix in GAM today*, Act today. "On" means every top-level OR
  branch of the line's custom targeting carries `ids IS_NOT 1` (or `ids IS 0`).
  **Every** running or starting-within-7-days line DV applies to is checked
  too (Roger, 2026-12-01): no `ids` ≠ 1 → *Fix in GAM today* ("DV IVT"), Act
  today, or *Starting in the next 7 days* before launch. Not checked on Apple News or newsletter lines — DV's pre-bid keys don't
  work there (`dv_targeting_skip_formats`, plus "newsletter" / "Apple News" in
  the line-item or order name, any spelling — `dv_targeting_skip_name_words`;
  an Apple News line's GAM format can read Display, so the name decides).
  Newsletter lines aren't graded on viewability either (Active View can't
  measure an email).
- **Low viewability checks `vlp`** (GAM key `vlp`, "DV Viewability Level
  Prediction", values 0–10; Roger, 2026-12-01): no `vlp IS …` on every branch →
  the row moves to *Fix in GAM today* (Watch) saying to add it; with it, the row
  says which floor is already targeted. Both DV settings are part of the
  change tracking ("DV IVT avoidance (ids ≠ 1) off → on").
- **Viewability:** Interstitial and Apple News lines are never graded (Active
  View reads ~0% for creatives outside the slot). Lifetime below-benchmark is
  left to the dashboard unless it's under half the benchmark.
- **Lines that ended on the data day are never listed** — the email lands the
  next morning, there's nothing left to do in GAM.
- **Escalation after 5 runs:** a Watch item still open five runs in a row is
  promoted to Act today. A row only leaves when the problem is gone.

### Memory: new, still open, fixed, and what changed in GAM

Each sent run stores what it flagged (`direct_digest_issues`: run_day,
line_item_id, kind, severity — every candidate, including a one-day forecast
dip) and a snapshot of each line's GAM setup (`direct_digest_snapshots`:
status, start/end, goal, priority, delivery setting, active creatives and
sizes, a targeting fingerprint, last-modified). The next run uses them to:

- tag each row **New** or **Day N** (runs in a row, weekends skipped);
- list **Fixed since last run** — lines flagged last time, still running, and
  clean now — with what changed in GAM;
- show what was **edited in GAM** since the last email on every row, helpful
  or not, in plain English ("Gloria Lopez edited this line in GAM on Wed at
  2:10 PM: end date Dec 15 → Dec 31."; with no tracked field moved: "… (5 edits).
  Dates, goal, creatives and targeting are unchanged."). GAM's "Newsweek -
  AdOps - " name prefix is dropped. The change is reported and the row stays
  until the problem is actually gone.

**Subject and importance.** The subject leads with what to do —
"🚨 Action needed: 1 to fix in GAM, 3 new, 6 still open, 2 social behind ·
Direct check Wed Dec 2" when anything is to fix in GAM or critical, "⚠️ Please
review: …" otherwise, "✅ Direct check: all clear · …" when nothing is flagged.
Any flagged email is sent with **High importance**: `adops_mail.send` passes
`"importance": "High"` to the "Report mail as AdOps" flow, whose *Send an email
from a shared mailbox (V2)* step must map **Importance** to
`@{coalesce(triggerBody()?['importance'], 'Normal')}` (until it does, the flag
is ignored and mail still sends normally). The agentmail fallback sets the
`Importance: high` / `X-Priority: 1` headers.

**Who made the change** comes from GAM's change log, read through the Ad
Manager REST API v1 (beta) `networks/{code}/changeEvents`, filtered to
`resourceType = "LINE_ITEM"` since the previous email, with each `user`
resolved to its display name (`networks/{code}/users/{id}`). The SOAP API has no
user attribution (`lastModifiedByApp` only names the app). The log says who
and when but not what changed; the snapshot diff supplies that, so a row
reads "Jen K edited this line in GAM on Mon at 4:12 PM: end date Dec 15 → Dec 31."
Gotcha (probed 2026-12-01): GAM only executes a **closed** time range —
`changeTime >= "<t0>" AND changeTime <= "<t1>"`, whole seconds, quoted; one
bound or fractional seconds returns `PUBLISHER_QUERY_LANGUAGE_CONTEXT_ERROR_UNEXECUTABLE`.
Same service account and key as the SOAP reads, scope
`https://www.googleapis.com/auth/admanager`. If the call fails the email still
shows the changes, without names. Edits made by our own automation show under
the service account's name.

Owner per row: the account manager from the dashboard's seller → AM mapping
(`ae_names` / `account_managers`, the Campaigns Manager filter); sellers with
no AM show "AM unassigned". Rows rank Act today first, then dollars at risk
(shortfall × CPM), paid before no-charge.

**One a day / data late:** a run claims the day in `direct_digest_log` before
sending. If `gam_campaigns` doesn't reach yesterday (`report_end`), the 09:00
run still sends, with a warning that the data is old. If GAM can't be reached, the
email still goes, saying the GAM checks were skipped. Dry run:
`python direct_digest.py --dry-run [--html out.html]` or
`gh workflow run direct_digest.yml -f dry_run=true`; `-f to=<addr>` sends one
run to someone else without using up the day's email.

**Betting CPA digest is retired.** The IO1109 Spinfinite campaign was
paused mid-flight and no longer runs (per Roger, 2026-06-10); the digest
went dormant ~2026-06-04 and `betting_conversions` was dropped from prod,
so dispatching the workflow now would crash on the missing table. The
script, workflow, and `docs/betting_cpa.md` are kept as the reference
pattern for the next CPA-sold flight (outbound send, sub_id join
contract, segment test design). The data health check intentionally does
not cover `betting_conversions`.

**Weekly deal health email is retired** (Roger, 2026-11-16). It mailed the
sales team every Wednesday at 09:00 ET (cron-job.org → `weekly_report.yml`) a
list of PMP/PG deals that had bid requests but no bids. The workflow is
**deleted**, not just disabled, so a stray cron-job.org dispatch gets a 404
and can't send anything. The `deal_health/` package and its tests are kept as
the pattern for an Outlook-safe HTML email. **If it is ever revived, fix the
window first**: its SQL (`deal_health/data.py`) has **no date filter**, and
`magnite_deal_daily` / `pubmatic_deals` hold scattered days back to May (plus
Magnite now accumulates one day per pull, so it never stops growing). So "no
bids in the last 7 days" really meant "no bids on any day still in the
cache", which inflated request counts and missed deals that bid long ago but
have since gone dark. The `*_deal_metadata` refreshes it used to run weekly
are still part of the daily sweep (they feed nothing else today).

**Since 2026-11-28 the health check and sweep alerts send as adops@newsweek.com** through the AdOps Power Automate flow (`adops_mail.py`, secret `MAIL_WEBHOOK_URL`), falling back to agentmail on any error. Temporary: the flow runs on Roger's Outlook connection; the durable path is the reporting@ Graph app (PR #430) once IT consents. Digest scripts share the outbound `POST /v0/inboxes/<inbox_id>/messages/send` pattern from `apple-news/daily_report.py`, triggered externally via `workflow_dispatch` by the Azure Logic Apps scheduler (`docs/azure_scheduler.md`; was cron-job.org until 2026-11-27) (GitHub-native `schedule:` drifts hours late), and support a local dry-run — `python <script> --dry-run` (needs `DATABASE_URL` in env; the flag skips the send only).

### Paid social campaigns (Meta + LinkedIn)

A **Social campaigns** section lists paid social campaigns pacing behind their
platform budget (added 2026-12-02 at Roger's request; GAM lines were the only
thing graded before). Rules: `dl.social_campaign_issues` (tests in
`tests/test_direct_digest.py`), loaded by `direct_digest.load_social`.

- **Source.** Tables `social_campaigns`, `social_campaign_daily` and
  `social_feed_status` in the shared DB, written each morning (~8 AM ET, before
  the 9 AM check) by seller-comms `campaign_feed.yml` (campaign
  `social_pacing`, `campaign_feeds/social_pacing.py`). A Claude routine pulls
  them from **Supermetrics** (Meta "Newsweek Social Boost"
  act_254268801930116, LinkedIn "Newsweek" 514442397) and dispatches that
  workflow, the same bridge as the PepsiCo/IO1170 feeds. **This is a bridge:
  the Supermetrics licence ends 2026-12-15 and the routine lives on Roger's
  claude.ai account.** The replacement is a direct Meta Marketing API + LinkedIn
  Marketing API pull (Newsweek-owned logins) that fills the same three tables;
  the Direct check doesn't change. See `docs/handover.md`.
- **Pace** = spend to date ÷ (budget × days elapsed ÷ flight days). Budget is
  the platform's lifetime budget (Meta: summed over ad sets; LinkedIn: campaign
  total budget), or daily budget × flight days. Under 90% → Watch, under 75% →
  Act today unless the last 3 days' average spend already beats the daily need.
  Platforms pace a lifetime budget themselves, so falling behind is a delivery
  problem (audience, bid, creative, approval), not a setting.
- **Not spending**: ACTIVE, past day one, $0 on the data day → Act today.
  **Not running**: PAUSED (or anything not ACTIVE) while the flight still runs
  → Watch, with the unspent budget; a LinkedIn COMPLETED campaign that spent
  its budget is fine.
- **Scope**: names containing `_Direct_` (sold Direct campaigns; webinar and
  rankings boosts are skipped), in flight past the data day.
- **Never stale.** A platform whose `social_feed_status.report_date` is before
  the data day isn't graded; the section says "LinkedIn data only reaches …".
  No social tables at all → no section (the email is as before).
- No day-to-day memory yet (no New / Day N tags) — each run stands alone.
- Limitation: Supermetrics returns LinkedIn campaigns only once they have
  delivered, so a LinkedIn campaign that never started isn't seen.

## Weekly user-ID audit (`uid_audit.yml`)

Mondays 11:17 UTC on GitHub's own scheduler (not a Logic App: it's
non-critical, and this way it doesn't depend on the dispatch token).
`scripts/uid_audit.py` loads 3 fresh newsweek.com articles × mobile/desktop in
headless Chromium as a signed-out visitor and records, per Prebid user-ID
module, whether any Prebid build on the page is configured with it
(`userSync.userIds`, both `pbjs` and TTD's OpenAds `oajs`) and whether its ID
reached bid requests (EIDs on `bidRequested`, mapped to modules by
`dl.EID_SOURCE_MODULE`). Rows go to `newsweek_uid_audit` (one per module per
run, ~a year kept). OpenSincera › User IDs reads the latest run for its
"Our Prebid" column (`dl.uid_setup_from_audit`), falls back to the dated
snapshot `dl.NEWSWEEK_UID_SETUP` when the table is empty, and shows an amber
banner when the latest audit is over 14 days old.

- *Configured but not sent* is normal for email-based IDs (UID2, LiveRamp
  RampID, Google PAIR): they only resolve for signed-in / known readers.
- If no load sees Prebid (site blocked the runner, page change), the run
  fails and writes nothing, so the last good audit stays.
- Manual run: Actions → *Weekly user-ID audit* → `dry_run` to print only.

