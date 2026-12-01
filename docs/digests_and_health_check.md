# Outbound digests and the data health check

> Moved verbatim from CLAUDE.md on 2026-11-28 (CLAUDE.md is now a short index). Code: `health_check.py`, `adops_mail.py`; schedules in `docs/azure_scheduler.md`.

## Outbound daily digests

| Digest | Script | Workflow | Recipients (var) | Subject |
|---|---|---|---|---|
| ~~Betting CPA (Spinfinite, IO1109)~~ **RETIRED** | `betting_daily_update.py` | `.github/workflows/betting_daily_digest.yml` | `BETTING_DIGEST_TO` (var) / `BETTING_DIGEST_CC` (var, optional) | `Newsweek Betting CPA digest — <yesterday>` |
| ~~Weekly deal health (zero-bid PMP/PG deals)~~ **RETIRED** | `python -m deal_health` | ~~`.github/workflows/weekly_report.yml`~~ (deleted) | was hard-coded in the workflow (am@, adops@, revops@ + 3 sellers) | `Weekly Deal Health — <date>` |
| Direct campaign digest | `direct_digest.py` | `.github/workflows/direct_digest.yml` | `DIRECT_DIGEST_TO` (var; code default roger.hirano@newsweek.com) | `Direct campaigns — N lines to look at, M to act on today (<day>)` / `— ✅ nothing to flag` |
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

## Direct campaign digest

`direct_digest.py` mails one list a day of the Direct line items (orders
matching `included_order_patterns`, i.e. `Newsweek_Direct%`) that need a look.
It loads `gam_campaigns`, `dv_attention`, `dv_ivt` and `dashboard_settings`
and runs `next/api/campaigns._build` on them, so every line carries exactly the
pace / viewability / CTR / VCR / SIVT bands the dashboard shows. What counts as
an issue is `dashboard_logic.direct_line_issues` (thresholds in
`DIGEST_DEFAULTS`, overridable per key through a `direct_digest` entry in the
dashboard settings):

| Section | Flagged when | Severity |
|---|---|---|
| No delivery | in flight, not paused/completed, goal not met, 0 impressions on the latest day(s) | Act today if 2+ days or never delivered; Watch for one day |
| Not set to deliver | starting by tomorrow, or mid-flight, with GAM status Needs creatives / Inactive / Draft / Pending approval / Disapproved / Paused. A line paused mid-flight that served nothing for 7 days is treated as parked and left out | Act today (Paused: Watch) |
| Missing creatives | live GAM read: no active creative on a line that is running or starts within 7 days (Act today if running or starting by tomorrow), or an expected size with no active creative (Watch). Video lines and native / 1x1 sizes only need some active creative. Not repeated when GAM status is already "Needs creatives" | see left |
| Overbooked (GAM forecast) | live GAM delivery forecast (delivered + predicted) under 95% of goal, for lines running or starting within 7 days; sponsorships and skip-inventory-check lines excluded | Act today under 80% |
| Behind pace / won't hit goal | pace band red (< 75% of target) or amber (< 90%), from day 2 of the flight; or ending within 7 days and projected under 95% of goal. Shows the daily delivery needed vs yesterday's | red: Act today, unless yesterday already beat the daily need ("catching up") |
| Viewability | dropped 10+ pts yesterday vs the line's earlier lifetime (1k+ measurable), or lifetime under half the benchmark (10k+ measurable). Interstitial and Apple News lines are never graded: Active View reads ~0% for creatives outside the slot | Watch |
| CTR / Video completion | yesterday's CTR halved (10k+ impressions), or completion down 10+ pts (1k+ starts). Lifetime below-benchmark is left to the dashboard | Watch |
| Invalid traffic | DV SIVT ≥ 3% with at least 1,000 monitored ads on the latest DV day | Act today |
| Ahead of pace | pacing over 125% | Watch |

Only lines still running after the data day are listed: the email arrives the next morning, so a line whose last day was the data day is over and has nothing left to act on. Sponsorships and lines without an impression goal are never graded on pace.
The email lists each line once, under **Act today** (any critical issue) or **Watch**, with an **Open in GAM** button to the line item (network id from secret `GAM_NETWORK_ID`, else the dashboard setting, else 22541732127 — the same link as the dashboard drawer). Within a group, lines sort by their worst issue, then by undelivered dollars.

**Schedule and one-a-day:** Logic App `la-sched-yield-direct-digest` at 07:15
and 10:15 ET. A run claims the day in `direct_digest_log` (day PK) before
sending, so at most one email per ET day. The two GAM checks are read-only API calls made at send time (secret `GAM_SERVICE_ACCOUNT_JSON`); if GAM can't be reached the email still goes, with a note saying they were skipped. If `gam_campaigns` doesn't reach
yesterday yet (`report_end`), the 07:15 run stays quiet and the 10:15 run sends
with a warning that the data is old. Dry run: `python direct_digest.py
--dry-run [--html out.html]` or `gh workflow run direct_digest.yml -f
dry_run=true`; `-f to=<addr>` sends one run to someone else.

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
