# CLAUDE.md as of 2026-11-28 (archive)

> The full file before it was cut down to an index. The design-system, Streamlit-deploy and
> `st.cache_data` sections describe the **removed Streamlit dashboard** (`dashboard.py`, last version at
> tag `streamlit-final`); everything else was moved to the topic docs listed in CLAUDE.md.

# Claude Code notes for yield-dashboard

See `README.md` for project overview, files, and quickstart.
**See `docs/handover.md` first** — one page: what runs where, what is still tied to Roger's accounts, and what to do when something is red.
See `docs/changelog.md` for the dated "what changed when, and why" index (keyed by PR).
See `docs/gam_handover_packet.md` for a one-file GAM digest (for onboarding a new Claude account or person), with sibling packets `docs/ccr_handover_packet.md` and `docs/screenshots_handover_packet.md`.
See `docs/seller_comms.md` for seller/AM email templates (Chumba delivery-issue outreach, how to pull LI goals + deal IDs from GAM).

## Conventions
- Python (Streamlit dashboard + per-source clients). Cache layer is SQLite locally, Postgres in prod (`DATABASE_URL` Supabase).
- One client module per data source (`*_client.py`), one `refresh_<source>` function in `refresh_cache.py`, called from `main()`.
- Pull yesterday's data, not today's — same-day data has latency.
- **Hot per-row helpers return dicts, not `pd.Series`, and memoize.**
  `_parse_deal` (dashboard.py) runs per row across ~14 `.apply` sites in the
  PMP path. A `pd.Series` return cost ~280µs/call vs ~1µs for a dict (377×);
  it's now a **dict** + **`@lru_cache`** (the same deal name repeats across its
  ~14 daily rows — parse once). **Don't revert it to a Series.** The 14-day
  source widening (#229) doubled the row counts and made this the PMP table's
  dominant load cost (6.2s → 8ms for the parse pass; #236).
- **Never push directly to `main`.** Branch protection enforces PRs for everyone including admins. Always work on a branch and open a PR — even for docs-only changes. README/CLAUDE.md updates go in the same PR as the code they describe.
- **Dashboard testability rule: dashboard.py renders, `dashboard_logic.py`
  decides.** Decision logic — format classification, benchmark thresholds
  and banding, DV/IVT aggregation and join-column choice, delta/ratio
  math — lives in `dashboard_logic.py` with tests in
  `tests/test_dashboard_logic.py`. When you touch an inline decision in
  dashboard.py, extract it; don't grow it in place. The 2026-06 bug pair
  (#151 ".0" join keys, #156 format bump ordering) lived precisely in
  inline decision code where no test could see it. When extracting,
  prove behavior-identical against prod data (see PRs #185/#187 for the
  pattern: run old and new side by side, assert equality).

## Data sources currently wired
When auditing or adding data, the production sources are:

| Source | Client module | Cache tables (prefix) | Provenance |
|---|---|---|---|
| **Magnite DV+** | `client.py` (`MagniteClient`) | `magnite_*` | SSP delivery + deals |
| **Google Ad Manager** | `gam_client.py` (`GAMClient`) | `gam_*` (campaigns, pmp_deals, creatives, lica, …) | Direct delivery + PMP/PA/PD/PG |
| **Pubmatic** | `pubmatic_client.py` (`PubmaticClient`) | `pubmatic_*` | PMP deal report |
| **OpenSincera** | `opensincera_client.py` (`OpenSinceraClient`) | `opensincera_*` (ecosystem, publishers, adsystems, mapping_modules) | TTD's sell-side transparency / inventory metadata. Added 2026-05-22 (PR #44 + #46). Powers the OpenSincera dashboard tab with a Newsweek-vs-peers scorecard. |
| **DoubleVerify Attention** | `dv_attention_client.py` (`pull_dv_attention`) | `dv_attention` | DV Pinnacle "Authentic Attention" metrics per line item — 100-baseline indices (Attention / Engagement / Exposure / Intensity / Prominence / User Presence / Ad Interaction / View Presence) plus DV's view of viewability. Ingested via email: DV team mails the daily report to `newsweek@agentmail.to`, we poll the inbox via agentmail's v0 API and parse the attachment — **CSV until ~2026-06-29, XLSX since** (DV changed the export format; the `.csv`-only filter then silently skipped every mail for a month — the 2026-07-27 staleness — and `parse_dv_xlsx` now handles both; IVT stayed CSV). Surfaces as the "Attention" column on Direct + PMP tables. Subject filter: `Unified Analytics Report: Attention Metrics`. Added 2026-05-24. Both DV parsers normalize `line_item_id` to integer strings at parse — blank open-exchange cells make pandas read the CSV column as float64, and an unstripped `astype(str)` yields `"…​.0"` keys that never join `gam_campaigns` (#151); the daily health check canaries this. |
| **DoubleVerify IVT** | `dv_ivt_client.py` (`pull_dv_ivt`) | `dv_ivt` | DV Pinnacle invalid-traffic classification rows (Valid Traffic / Fraud/SIVT / Fraud/GIVT) per line per day, with `Monitored Ads` impression counts. Same email pipeline as DV Attention; subject filter: `Unified Analytics Report: IVT`. The dashboard computes **impression-weighted IVT%** per MRC standard: `Σ Monitored Ads (Fraud rows) / Σ Monitored Ads (all rows)`. Surfaces as **separate "SIVT" and "GIVT" columns** on Direct + PMP tables (MRC distinction: SIVT = data center / bot fraud / hijacked devices / emulators / app + site fraud, hard to detect; GIVT = self-identifying bots / declared crawlers, standard detection). Color bands tuned to industry IVT thresholds: green <1%, amber 1-3%, red ≥3%. Added 2026-05-24. |
| **TTD Luckyland Casino** | `ttd_client.py` (`pull_ttd`) | `ttd_luckyland` | The Trade Desk scheduled report for the Luckyland Casino advertiser — daily delivery/spend/conversion data (display + video) by date, ad group, supply vendor. TTD emails a notification (`noreply@thetradedesk.com`, subject `Report Available: Luckyland Casino TTD …`) with a signed 30-day download URL; we poll `newsweek@agentmail.to` via agentmail's v0 API, extract the URL (handles Outlook safelinks wrapping), and download the XLSX. Added 2026-06 (PRs #287/#291). **RETIRED 2026-07-27** — campaign ended; the scheduled report had already stopped after ~7/1 (only forwarded "MonthtoDate v3" mails remained, whose schema change triggered the daily `ttd_luckyland` recreate behind the RLS-drift loop). `refresh_ttd` / `--mode=ttd`, the health-check freshness row, and the dashboard card were removed; `ttd_luckyland` dropped from prod (`DROP TABLE IF EXISTS public.ttd_luckyland;` — nothing recreates it). `_refresh_ttd_campaign` + `ttd_client` stay as the shared pipeline (Chumba) and the pattern for the next TTD-reported flight. |
| **TTD Chumba Casino (VGW)** | `ttd_client.py` (`pull_ttd` with `CHUMBA_SUBJECT_NEEDLE`) | `ttd_chumba` | Same pipeline as Luckyland — TTD scheduled report for VGW Chumba Casino. `refresh_ttd_chumba` / `--mode=ttd-chumba`, run in the `ttd` job of `refresh.yml` (added PR #291 — **was missing before that, leaving the TTD tables un-refreshed by the daily sweep**; the job's Luckyland step was retired 2026-07-27). **The scheduled report was REPLACED ~2026-09-06** — "Newsweek Automated report VGW Chumba Casino" → "Newsweek Chumba Casino Performance report", with a different schema (`Advertiser/Media Cost (USD)` not `(Adv Currency)`; `Ad Format` carries the size; `Inventory Contract` is the deal name; no `Ad Group`/`Supply Vendor`, so **no `media_type`** and the scorecard's by-format table is empty; pixels renamed to `usergenChumba Registered …` / `… First Purchase …`). The old full-name needle stopped matching, so `CHUMBA_SUBJECT_NEEDLE` is now just **`Chumba`** — match the campaign, not the report name, since a schedule rename is the recurring failure mode (Luckyland drifted to "MonthtoDate v3" the same way). See the TTD staleness debrief below. |
| **Improvado betting CPA** | `improvado_client.py` (`pull_improvado`) | `betting_conversions` | Spinfinite/Improvado daily CPA report for the betting/gambling Direct campaign (order 4068491190). Improvado's AI Agent mails a tab-separated text report (subject contains `Newsweek - Daily report`) covering ~14 days of clicks, registrations, FTPs (first-time purchases), and Net Cash, bucketed by `Sub ID 1` (creative size) and optionally `Sub ID 2` (`li<line_item_id>` once test LIs are live). Same agentmail inbox as DV — reports are typically **forwarded** by the AE, so the sender filter is dropped and provenance is verified by requiring the `Generated by Improvado AI Agent` footer in the body. Joins to GAM delivery via `sub_id_2`'s `li<id>` parsing → `gam_campaigns.line_item_id`. Powered the segment-level CPA optimization loop for the IO1109 flight. Added 2026-05-25. **RETIRED 2026-06** — campaign paused mid-flight; `betting_conversions` dropped from prod. Client kept as the pattern for the next CPA-sold flight. |

**The replacement report does NOT reach `newsweek@agentmail.to`** (proven
2026-09-17 by dispatching `refresh_ttd.yml` and reading the candidate log). The
newest Chumba mail in the inbox is **2026-09-06**, and *every* recent candidate
is the same thing: a daily **`FW:` forward of a July 8 single-run** report
("Report Available: Newsweek Automated report VGW Chumba Casino (Single Run)
7_8_2026 …"). Those forwards stopped on 09-06 too, which is why the feed froze
at 09-05 rather than erroring. So the code path below is correct and ready, but
**it cannot produce fresh data until someone adds `newsweek@agentmail.to` as a
recipient of the "Newsweek Chumba Casino Performance report" schedule in TTD**
(or re-points the forwarding automation at the new report). That is a TTD-side
action, not a code change. Until then the health check's `ttd_chumba fresh` row
will keep failing, correctly.

**TTD feed staleness — how a live campaign's report silently freezes**
(2026-09 Chumba; the same shape as the 2026-07 Luckyland drift). TTD replaced
the Chumba schedule on ~09-06. The retired notification mails stayed in the
inbox, so the daily pull kept finding one, kept downloading it, and kept
logging `1222 rows written` + exit 0 — **for 12 days, while the campaign was
still delivering** (4 September PG line items delivered 9/14–9/16). Nothing in
the sweep distinguished it from a healthy run; only the separate health check's
`ttd_chumba fresh` row caught it, two days later. Three fixes, each aimed at a
different link:
- **The needle matches the campaign, not the report name** (`CHUMBA_SUBJECT_NEEDLE`
  = `Chumba`). The download-URL regex already requires a real
  `desk.thetradedesk.com/reports/view/<id>` link, so a loose needle can't pull a
  non-TTD payload.
- **`list_ttd_messages` asks agentmail to filter by subject server-side**, the
  same `subject=` param both DV clients already use, so the window is N
  *matching* messages instead of the last N of the whole inbox. That was the
  quiet killer: the inbox takes two DV reports a day, so the still-matching
  Chumba mails simply aged out — matches decayed **7 → 6 → 4 → 2 → 0** with no
  error anywhere. It falls back to unfiltered, then to the unauthenticated
  folder (where *forwarded* reports land), and re-checks the needle client-side
  either way, so the filter is an optimization and never a hard dependency.
- **A renamed schedule is now loud, and a frozen report is visible in the sweep
  that causes it**: unmatched mail *from TTD's own sender domain* is logged with
  its subject (never any other sender — the Actions logs are public), and
  `_warn_if_report_stale` warns when a pulled report's `max(date)` doesn't
  advance past the cache.
- `primary_conv_col` takes **several candidates**, tried in order, so one
  campaign spans a report changeover that renames its pixel columns.

**Conversion-pixel rule.** In the replacement report the **Registered pixel
reads 0 across every row**; the conversions present are First Purchase, under
*two attribution models* — `IdentityAlliance` and `IdentityAllianceWithHousehold`
— which are the **same pixel counted two ways**, so anything that sums them
double-counts FTPs. All three are mapped explicitly (`conversions_registered`,
`conversions_first_purchase`, `conversions_first_purchase_household`) so the
`"conversion"` auto-sum can't silently add them together, and exactly **one** is
designated the KPI via `primary_conv_col`. **The Chumba KPI is First Purchase ·
`IdentityAllianceWithHousehold`** (Roger, 2026-09-17) — 95 conversions over
09-06..09-16 (CPA ≈ $344 against the $150 goal) vs 5 for the device-only
`IdentityAlliance` column. Picking the other model, or summing the two, moves CPA
by ~19×, so **never let this fall through to the auto-sum** — if a future report
renames the pixel again, add the new name as a `primary_conv_col` candidate
rather than letting the fallback pick it up.

**The KPI changes definition at the 09-06 seam.** The retired report's KPI was
*registrations* (pixel 01); the replacement's is *first purchases*. Both land in
`attributed_conversions`, so a CPA series spanning 09-05/09-06 compares two
different events either side of that date — registrations are far cheaper and
more numerous than FTPs, so the seam reads as a CPA step-up that is **not** a
performance change. The per-era raw columns are preserved (`conversions_pixel_01`
on the old rows, `conversions_first_purchase_household` on the new), so the
series can be rebuilt on a single definition if the comparison ever matters.

**A replaced report widens the table; it no longer drops it.**
`_refresh_ttd_campaign` used to DROP and recreate on any column-set change,
which silently discarded every row the new export doesn't cover — and a
replacement report only reaches back to its own start date (the new Chumba
export starts 09-06, so a drop would have taken all of August with it).
`_widen_table_to` now ALTERs the table to the **union** of both schemas: a
column only the retired report had reads NULL on new rows and vice versa, and
columns are only ever ADDed, never dropped or retyped. Keeping the table also
keeps its RLS grants — the daily DROP+recreate is what re-opened RLS on
`ttd_luckyland` and drove the 2026-07-27 health-check loop. Verified on a
SQLite sim seeded with the old schema: 2 old rows + 499 new = 501 rows over
20 union columns, August values intact.

**When the report can't reach the inbox** (2026-11-12: three hand-sent
Chumba reports never arrived at agentmail; nothing landed after 15:20 UTC),
load the downloaded export directly: `python refresh_cache.py
--mode=ttd-chumba --file=<path.xlsx>` from a machine whose `.env` has
`DATABASE_URL`. Same parser and same date-merge as the inbox pull, so re-runs
are idempotent. The inbox scan itself now pages through every match (it used to
stop at 100), always checks the unauthenticated folder (hand-forwards land
there), matches the needle case-insensitively, reads an attached `.xlsx`/`.csv`
when the body has no TTD link, and logs the newest inbox arrivals as
(time, sender domain, has-needle) — never subjects, the logs are public.

`refresh_cache.py main()` accepts `--mode={all,direct,opensincera}`. Default is `all` (full sweep). Each source has a corresponding `refresh_<source>` function callable individually for ad-hoc work. DV Attention is folded into the full sweep — no `--mode=dv_attention` flag because the agentmail poll is cheap (~3s + however long DV's CSV is to parse).

**How DV metrics join to the dashboard** (Attention / SIVT / GIVT). Two
paths, both in `dashboard_logic`:
- **Direct tab** → by `line_item_id` (immune to renames; the #151 `.0`
  normalization is what makes it work). A new line shows "—" until DV's
  export catches up — DV lags ~2 days, so a line that started yesterday
  has no DV row yet; that's timing, not a bug.
- **PMP tab** → by deal name. The lookup is keyed on DV's **Order**
  column but the table's "Deal" key is GAM `programmatic_deal_name`, and
  those can disagree when a deal is trafficked with two spellings of one
  word (seen 2026-06-15: `order_name` "…_Technology_…" vs
  `programmatic_deal_name` "…_Tech_…"). The per-order lookups therefore
  **merge a `line_item_name`-keyed fallback** (`dl.merge_lookups`,
  order_name canonical) since DV's Line Item column mirrors the
  `programmatic_deal_name` spelling. Root cause is a GAM trafficking
  inconsistency — reconcile the deal's two name fields to fix at source.

**Per-report retention (the no-duplicate invariant).** The three PMP daily
tables — `gam_pmp_deals`, `magnite_deal_daily`, `pubmatic_deals` — pull a
**14-day** window so the dashboard can grade **week-vs-week spend momentum**
(`dl.spend_momentum`, adaptive last-7-vs-prior-7; degrades to 3-vs-3 on a
shorter cache). Everything else still reads 7 days: the PMP summary windows
itself back via `dl.window_last_n_days(…, n=7)` so its Revenue/Impr/eCPM
totals don't move, and `revenue_daily_series_by_deal` already takes the last
7. The retention rule for any append-with-DELETE table (`refresh_one_report`,
`refresh_pubmatic`) is **`retention_days == pull_window + 1`** — the
`DELETE WHERE date >= cutoff` must clear *yesterday's oldest row* so the fresh
pull replaces the window cleanly; mismatch duplicates the non-deleted tail
(a 14-day pull on the old shared 8-day cutoff accumulated 33 days / 276 dup
rows in a Supabase sim). **Magnite is exempt from this rule since 2026-11-02**
— see *Magnite: one day per API call* below; its tables are built up from
one-day pulls rather than re-pulled windows. `gam_pmp_deals` is
`_safe_replace` (full TRUNCATE+append), so widening its window can't
duplicate. The two raw SSP tabs (Magnite/Pubmatic) are date-picker windowed
(default "Last 7 days"), so they just gain range. Verify any retention change
with a temp-table sim of N consecutive daily runs before it touches the sweep.

`pmp_last_bid_date` is a **cumulative** tracking table (not a 7-day rolling window). Upserted at the end of every full sweep by `refresh_pmp_last_bid_date()`. Schema: `(ssp, deal_key, last_bid_date, last_seen_date, first_seen_date, updated_at)`. `deal_key` is `deal_meta_id` (Pubmatic), `deal_id` (Magnite), or `programmatic_deal_name` (GAM). Powers the "Stale deals" expander on the PMP tab. **`last_seen_date`** (added 2026-06) is the last day the deal appeared in ANY source row (`MAX(date)`, bid or not) — distinct from `last_bid_date` (`MAX(date WHERE bids>0)`). Both move forward monotonically via `GREATEST` in the upsert. The expander shows deals stale by `dl.stale_deal_mask` (no bids 90+ days) **and** `dl.recently_seen_mask` (still seen within `stale_seen_window_days`, default **7** — Roger 2026-06-17): a deal that stopped being reported (paused/removed) drops off, while a deal still in the source but not winning bids stays (actionable). This is why **paused deals used to linger forever** — the table never prunes and the old logic only knew bid recency; `last_seen_date` plus a short seen-window is the fix. **The seen-window is short on purpose** (7 days, a separate cutoff from the 90-day no-bid test): `gam_deal_bid_daily` retains ~7 days, so "seen in the last 7 days" ≈ "currently live in GAM," and a paused deal clears within ~a week. It was briefly the *same* 90-day cutoff — which let paused deals linger up to 3 months (the deal still showed because its frozen `last_seen_date` was <90 days old). Widen `stale_seen_window_days` if low-traffic live deals that skip days of requests drop off too eagerly. The source tables only retain ~7–30 days, so a true 90-day "not seen" window can't be computed from them directly — it has to be *tracked* over time (hence the column). `recently_seen_mask` no-ops while the column is NA/absent (old cached frames), so behaviour is unchanged until the refresh populates it. (Migration: existing rows seeded `last_seen_date = COALESCE(last_bid_date, first_seen_date)`, then bumped from current source — done in `refresh_pmp_last_bid_date`'s startup and run once against prod 2026-06-14.) GAM PD/PG deals can be archived directly via `GAMClient.archive_proposal_line_item(pli_id)` (SOAP `ProposalLineItemService`). Pubmatic and Magnite require manual action in their SSP UIs (no publisher-side archive API).

**Magnite: one day per API call** (2026-11-02). Magnite DV+ (Terence Roney)
flagged our reporting calls as querying 30+ days and gave a week to cut them to
**one day per call**, or API access gets revoked. The call they logged
(14:58:09 UTC that day) was `refresh_magnite_deal_metadata`'s **180-day**
`deal,deal_id,date × bid_requests` pull for the deal-age proxy; the other
reports were 7 / 14 / 30 days. Every Magnite report now sends
`date_range="yesterday"` (`MAGNITE_DATE_RANGE`) and **merges** into its table:
- `magnite_site_daily` / `magnite_dsp_daily` / `magnite_deal_daily` →
  `_magnite_append_days`: delete the pulled date, append. The 7/14-day views
  (incl. `dl.spend_momentum`'s week-vs-week) read the accumulated days — the
  tables always kept history, they just no longer re-pull it. A same-day
  re-run (the health check's sweep retry) replaces the day, no duplicates.
  Schema drift **widens** (`_widen_table_to`) instead of DROPping, since a
  drop would leave one day.
- `magnite_deal_demand` (deal_id → demand type / revenue source lookup) →
  `merge_lookup_rows`: re-seen deal_ids replace, others are kept until unseen
  for 30 days — the old `last_30` coverage.
- `magnite_deal_metadata` → `merge_deal_age`: cumulative first/last seen;
  `days_seen` grows only when the day is new. Ages are no longer capped by the
  pull window. **The old "180-day" pull only ever returned ~1 month** —
  Magnite answered 05-06 → 11-01 with data from 10-01 on, silently — so the
  table started out with every `first_seen` = 10-01 and no Magnite deal could
  pass deal_health's 90-day age cutoff. Backfilled 2026-11-13 from
  `pmp_last_bid_date.first_seen_date` (one-off SQL in `docs/changelog.md`;
  `merge_deal_age` only moves first_seen back, so the daily merge keeps it).
  **Don't trust a Magnite date range you didn't check against the returned
  `MIN(date)`** — and with one-day pulls, a lost first_seen can't be re-pulled;
  `pmp_last_bid_date` is the backup.

**The cost: a day missed by every run that day is not re-pulled** —
`_magnite_append_days` logs a WARNING naming the gap so the sweep alert email
carries it. **Never re-widen a Magnite pull** (no `last_N` preset, no
multi-day start/end); `refresh_one_report` raises if a config sets one, and
`tests/test_magnite_one_day.py` pins every call to one day.
`scripts/seed_pmp_last_bid_date.py` refuses Magnite unless `--days=1`.

For one-off DV backfills (manually downloaded Pinnacle CSV), use `scripts/seed_dv_attention.py /path/to/file.csv`.

For first-deploy seeding of `pmp_last_bid_date` with 90 days of history, use `scripts/seed_pmp_last_bid_date.py` (default `--days=90`, `--sources=pubmatic,gam` — Magnite only with `--days=1`, see above). Safe to re-run — upsert never regresses `last_bid_date`. Supports `--dry-run` to preview without writing.

## Outbound daily digests

| Digest | Script | Workflow | Recipients (var) | Subject |
|---|---|---|---|---|
| ~~Betting CPA (Spinfinite, IO1109)~~ **RETIRED** | `betting_daily_update.py` | `.github/workflows/betting_daily_digest.yml` | `BETTING_DIGEST_TO` (var) / `BETTING_DIGEST_CC` (var, optional) | `Newsweek Betting CPA digest — <yesterday>` |
| ~~Weekly deal health (zero-bid PMP/PG deals)~~ **RETIRED** | `python -m deal_health` | ~~`.github/workflows/weekly_report.yml`~~ (deleted) | was hard-coded in the workflow (am@, adops@, revops@ + 3 sellers) | `Weekly Deal Health — <date>` |
| Data health check | `health_check.py` | `.github/workflows/health_check.yml` | `HEALTH_DIGEST_TO` (var, **adops@newsweek.com** since 2026-11-27; code default roger.hirano@newsweek.com) | `Yield health — ✅ all N checks passed (<day>)` / `❌ N of M need attention (<day>)` |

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
13:45 UTC follow-up check retries once more ~4h later. The first green
run of the day emails the ✅; later green runs are quiet — keyed on the
workflow's own run history, NOT the clock, because GitHub cron drifts
6-8h and an hour-based gate silenced entire green days (2026-06-11).
Failures and remediation outcomes always email. Max two
sweep re-runs/day — anything still failing after that needs a human, and
the ❌ email + red Actions run says so. The
subject carries the verdict, so a ✅ day needs no opening; set repo
var `HEALTH_DIGEST_ONLY_FAILURES=1` to silence every green email. It is
triggered by **Azure Logic App `la-sched-yield-health-check`** at
05:45 + 09:45 ET (since 2026-11-27; see `docs/azure_scheduler.md` — it
replaced the launchd job on Roger's Mac, `com.newsweek.yield-health-check`;
redundant fires are free thanks to the run-history gate). GitHub-native cron
drifts hours late and auto-disables after 60 days of repo inactivity, so it
is not the trigger of record. One `schedule:` cron remains (18:00 UTC) as a **dead-man
fallback**: quiet when an earlier run already sent today's verdict, but
if the Mac is off all day or gh auth breaks it becomes the first run of
the day and the verdict still goes out — late, which is the tell. The
script exits non-zero on any failing check, so the Actions run goes red
and GitHub's failure email fires as a second signal.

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

## Dashboard ad-format taxonomy
**Seven canonical formats** (owner-defined by Roger, 2026-06-12; PRs
#189–#193): **Display, Video, Interstitial, Interscroller, FITO,
Centerstage, Apple News**. The source of truth is
`dashboard_logic.CANONICAL_FORMATS` + `derive_format()` /
`canonicalize_format()`, all pinned by table-driven tests in
`tests/test_dashboard_logic.py` that assert every format value observed
in prod into its bucket.

How a line item gets its format (`derive_format`, in order):
1. **Name keywords beat the API** — GAM's `INVENTORY_FORMAT_NAME` has no
   vocabulary for the house formats and flattens interstitials / FITO /
   Centerstage / Apple News / Interscroller into "Banner" (FITO video
   into "In-stream video"). Keywords match anywhere in the line-item
   name (precedence: fito → apple-news → centerstage →
   interscroller/uniscroller → interstitial), which also survives
   token-position drift (the AppleTv Cape Fear names carry their format
   word at position 11, not the convention's 10).
2. The API value, canonicalized — authoritative for the display/video
   families ("Banner"→Display, "In-stream video"→Video).
3. The position-10 name token, canonicalized.

Canonicalization facts: **Uniscroller folds into Interscroller** (same
product, two names). There are **no Native or Multi buckets** — both
fold into Display, as do branded-article promos, size-named placements
(Backfill-970x250…), and Homepage-Insight. Junk tokens from
non-convention names (initials, prices, geos, "cpm") resolve to **None**
— table-visible, absent from the Format filter, default benchmark
fallbacks. `format_aliases` in Settings re-routes any outcome and wins
over the rules; new legitimate formats surface in the Settings
unmapped-formats panel until given a rule or alias.

**"Video Preroll >30s" is a benchmark band, NOT a format** ("it's just
one video"). The Format filter shows plain Video; a separate
`_bench_format` column carries the band (duration bump >30s + manual
`long_preroll_lines` rules) and only threshold lookups read it — so
long-form video grades against its own VCR line (35% red, per the
benchmarks settings; the #156 fix) while filtering as Video. Its
thresholds live under the "Video Preroll >30s" row of the Benchmarks
editor, which is the band's only user-facing surface.

**Direct row display name = `<Advertiser> — <Campaign>`**
(`dl.line_item_display_name`, advertiser = name token 7, campaign = token
8). The **campaign** carries the placement/product
(Newsmakers-Centerstage, Qx65-Homepage-Takeover, Apple-News,
Custom-Audience-Pre-roll, MANV-Sponsorship, …), so it's what tells sibling
LIs apart — the old name used **token 10 (format)** and collapsed a whole
advertiser's book into one string (34 real Infiniti LIs → one
"Infiniti - Display"). Format is intentionally **dropped from the name**:
it's redundant with the canonical chip and the raw token-10 is often wrong
(Apple-News and Centerstage lines both carry "Display" at token 10), so the
chip (`derive_format`) is the single source of truth for format and the name
is identity-only. Cleaning: strip the leading `#N` badge, drop the advertiser
prefix the campaign token repeats (`Infiniti-Newsmakers-…` → `Newsmakers …`),
dashes→spaces, and **preserve a trailing `(Article)`/`(copy N)` marker** — on
the real Infiniti set that marker is the only thing separating a
same-campaign/same-format pair (34 LIs → 31 distinct names; the 3 remaining
repeats are one campaign run in two formats, which the chip separates). This
is also the Direct table's A–Z **sort key**, so it must equal what the row
renders; changing it regroups the table by advertiser→campaign. Pinned by
`test_line_item_display_name` + `test_line_item_display_name_real_prod_names`.
The leading **`#N` badge** numbers LIs **#1, #2, … per GAM order, assigned in
the displayed (A–Z) order** — so every line of a multi-line order is badged and
they read low→high down the order's block (a single-line order shows none). The
table sorts A–Z by the display name (`line_item_id` tiebreak), and the per-order
`cumcount` runs **after** that sort, so it follows campaign-alphabetical order,
**not** `line_item_id` — which is what kills the old scatter (per-order-by-id
put `#6` above `#3/#4/#5`). An order is one advertiser, so its lines sit
together in the A–Z view and the badges are contiguous. (History: 2026-06-15
first tried per-displayed-campaign-group, but that dropped badges from unique
campaigns — most Infiniti/Jeep lines went bare — so reverted to per-order on
Roger's call, just numbered in display order instead of by id.)
**Two internal test/QA orders are hidden from the Direct view** —
`_EXCLUDED_ORDER_IDS` (`3648897741` = GMC "Terrain Diverse Owned TEST PAGE" /
CITIQ3, and `4082002976` = "Newsweek_Test-2", ~416 LIs combined). `gam_df` is
filtered on `order_id` right after load, so nothing from them reaches the
table, the KPI rollups, or the DV joins. Add an order id here to hide it.

**PMP deal display name = `<Advertiser> — <Campaign>` + agency subline**
(`dl.pmp_deal_display_name` → `(primary, sub)`). The Newsweek deal-name
convention (`Newsweek_<PG|PD|PA|PMP>_<vertical>_<exchange>_<dsp>_<holding>_
<agency>_<advertiser>_<campaign>_<geo>_<format>_<floor>_<team>_<ae>`) puts the
advertiser at **token 7** and campaign at **token 8** — the *same positions as
the Direct convention* — so deals read as `Advertiser — Campaign` with
**agency · holding** (tokens 6 · 5, the buyer, not shown in any column) as the
secondary line. The old `_parse_pmp_name` surfaced `vertical_exchange_dsp`
(e.g. "Automotive_Adx_DV360") as the primary and buried the advertiser,
collapsing distinct deals (two MD-Anderson intent tiers both read
"Health_Magnite_AdTheorent"). DSP/SSP/Format/eCPM/Deal Type/Seller are already
columns, so the name is identity-only. **SSP-native / non-convention names**
(Pubmatic `3PS_Pubmatic_DE_Display_High CTR`, DSP-minted `Google_US_Always-On_…`)
have no token-7 structure, so they're returned **whole, lightly cleaned**
(underscores→spaces) — the buyer's string *is* the identity. `''`/`NA`/`N/A` →
`("—", "")`. Used by both the desktop name cell and the mobile card primary
(and the floor-breach banner's `[0]`). Pinned by `test_pmp_deal_display_name`.

**PMP deal floor = the `$<floor>` token from the deal name**
(`dl.pmp_deal_floor`, token 11 of the convention above → `$14` → `14.0`). The
SSP delivery feeds **don't carry a per-deal floor** — Pubmatic/Magnite report
none, and GAM exposes `floor_price` only for **PA** deals (`gam_pa_metadata`)
and not joinable to the revenue rows — but Newsweek embeds the configured floor
in the deal name, the same way DSP/advertiser/campaign/format are derived from
it. So the drawer's **Configured floor**, the eCPM-vs-floor **status banner**,
the **floor-breach** exception banner, and the mobile card's **eCPM-vs-floor
bar** all resolve the floor via `_deal_floor(row)` = **name floor first,
`pmp_floors_by_deal_type[deal_type]` (settings) as fallback** when a deal isn't
convention-named. This replaced a per-deal-**type**-only floor that read "—"
whenever the type had no settings entry. On prod, **229 of 271** distinct PMP
deals (~85%) carry a parseable `$`-floor at token 11; the rest fall back.
Pinned by `test_pmp_deal_floor` (real prod-shaped names).

**eCPM-vs-floor banding is 3-step** (`dl.ecpm_floor_band(ecpm, floor)`, 2026-06-23
handoff; the programmatic equivalent of CPA-vs-goal): **`below`** (eCPM < floor —
money leaking, critical tint) / **`near`** (floor ≤ eCPM < floor×1.1 — precarious,
warning tint) / **`above`** (≥ floor×1.1 — healthy, plain) / `None` when no floor.
Replaced the prior 2-step `_ecpm_cell` (under-floor amber / ≥2×-floor green). The
PMP custom-HTML table's `_ecpm_cell(ecpm, floor, gap=True)` adds a **"$X below
floor"** annotation on `below` and "near floor" on `near` (gap=False on the mobile
card, which already shows the eCPM-vs-floor bar). Pinned by `test_ecpm_floor_band`.

**PMP deals section redesign** (2026-06-23 handoff — `docs/design_handoff/PMP
Deals Redesign.html`):
- **Avg eCPM is the LEAD KPI tile** (`_pmp_tile(..., lead=True)` → `.nw-tile--lead`,
  reused from the Direct strip) — yield is the programmatic headline. Its subtitle
  carries the floor signal: `vs $X direct · N below floor`.
- **Floor-breach banner** names the **worst** offender (furthest below floor) and
  the **dollars left on the table** = Σ (floor − eCPM) × paid-impr / 1000 over the
  breaching deals, across the displayed window.
- Deal-type pills (`_dt_pill` → `pill-dt-*`) in the TYPE column already existed.
- **No-delivery signal**: 3-step inactivity-age band (`dl.inactivity_band` —
  `crit` >180d / `warn` 30-180d / `muted` <30d; **distinct from `idle_band`'s
  90/180** used by stale-deals) drives the text color + a left-edge severity rail.
  **Copy fix**: "ACTIVE · 503d inactive" → **"Enabled · 503d no spend"** (the deal
  is enabled, just not delivering). Pinned by `test_inactivity_band_boundaries`.

**eCPM-vs-floor banding rolled out to the SSP deal tables** (Magnite + Pubmatic,
2026-06-23). Those are native `st.dataframe`s, so banding goes through a pandas
**`_ecpm_floor_styler(df, deal_col, ecpm_col, fmt)`** (module-level): per-row floor
from `dl.pmp_deal_floor(deal_name)` → `dl.ecpm_floor_band` → literal-hex cell CSS
(the canvas can't resolve CSS vars). **Gotcha:** once a Styler is passed to
`st.dataframe`, Streamlit **ignores `column_config`'s `format=`** (only labels +
hiding still apply) — so the styler must re-apply the number formats via `.format()`
(the `fmt` dict mirrors each table's column_config). **By DSP is intentionally NOT
rolled out** — it aggregates by DSP partner, which has no per-deal floor to band
against.

**Direct table distance-to-target subtext** (`_gap_html`, 2026-06-23): breaching
**Pace** and **Viewable** cells carry a small "Npp below tgt" (red/amber) /
"Npp over tgt" (overpacing) line under the value; healthy (green) cells stay clean.
The same idea as PMP's "$X below floor".

## Dashboard design system (Newsweek "Paper", 2026-06)
The dashboard is skinned to the Newsweek design system: **light warm-paper
canvas** (`--surface-0 #fefcf6`, ink text `#1f1e19`), Benton Modern
Display serif on H1/section titles/KPI figures, Franklin Gothic for UI,
tracked-uppercase eyebrows, tabular numerals everywhere. Source spec:
`docs/design_handoff/` (Claude Design handoff: token CSS + before/after
audit doc). A dark warm-ink variant shipped briefly on 2026-06-12 (PRs
#199/#200) and was superseded by this light version the same day (#201);
its ramp survives, commented, at the bottom of the handoff CSS.
Two places define tokens and **must stay in sync**:
1. The `:root` token tier at the top of dashboard.py's style block —
   every component rule reads only tokens.
2. `.streamlit/config.toml` `[theme]` — same values for Streamlit
   natives (widgets, canvas dataframes, fonts via `[[theme.fontFaces]]`,
   built-in/Altair chart palette via `chartCategoricalColors`).
Colors emitted as **literals** in dashboard.py (pandas-Styler cell
styles, Vega/Altair series, settings defaults) mirror the tokens with a
`--token-name` comment at each site — the data-grid canvas and Vega
can't resolve CSS vars.

Rules that survive any future restyle:
- **Two reds, never mixed.** `--brand-red #e91d0c` is chrome only: the
  eyebrow tick and the active-tab underline. `--state-critical #c41608`
  owns data severity. Acceptance rule: *if a red pixel is not the mark,
  a tab, or a breach, it's a bug.* (`primaryColor` is ink for the same
  reason — Streamlit paints buttons/focus/checkboxes with it.)
- **Severity is tint, not shout**: banded cells/pills = `--state-*-surface`
  background + saturated `--state-*` text; in-range values stay plain
  colored text. Thresholds/banding logic untouched — lives in
  `dashboard_logic.py`. **Exception — the Direct pace cell** (`_pace_html`,
  2026-06-14): on owner request it boxes *every* state for cell
  consistency, but on-pace uses a **quiet** green pill (`.pill-green` =
  `--state-positive-surface-quiet` + `--state-positive-muted`), one tier
  below the loud amber/red exception pills, so healthy still recedes and
  the exceptions keep the page (the green-overwhelm rule survives). The
  other in-range cells (viewability, CTR/VCR) keep plain `.txt-green`.
  The pace cell's **"new line item"** sub-label is **existence-based**
  (`dl.is_new_line_item`, 2026-06-14): it shows when a line didn't exist
  the prior day — its first delivery is the latest day
  (`lifetime_impressions_delivered == impressions_1d`, latest-day > 0) —
  not from a large pace swing. So a brand-new line (no real pace trend to
  compare) reads "new line item", while an established line with a genuine
  >100pp jump now shows the actual Δ (the pace delta passes
  `new_line_threshold=None`). Rate metrics never triggered the old swing
  flag anyway (bounded ≤100).
- **Green is asymmetric** (the green-overwhelm rule, 2026-05-25; muted
  tier added 2026-06-12 after the first themed deploy glowed green):
  high-frequency "fine/improving" signals — per-cell ▲ deltas, in-range
  pace/eCPM text, the drawer delivery progress bar, all-clear banners,
  on-track chart lines, gaining momentum rows — use `--state-positive-muted`
  (`#6f8f56` on paper); the all-clear banner tint runs quieter than
  red/amber. Saturated `--state-positive #3c6b14` is reserved for
  green-as-a-signal: status chips/pills, enabled badges. Amber/red are
  always loud — healthy recedes, exceptions own the page.
  **Exception — the Direct table PROGRESS bar follows the row's pace band**
  (`_progress_html(p, pace)` → `dl.pace_band`): green on-pace / amber
  off-target or overpacing / red under, so the bar's color matches the Pace
  pill and the under/off-target/healthy legend. The bar **width** is delivery
  completion; the **color** is pacing health. It was previously always
  muted-green, which read as "healthy" even on off-target lines (Roger flagged
  a 34%-pace line with a green bar, 2026-06-23). No pace data → neutral green.
- **Sparklines are neutral** (`--text-secondary`) — trend shape only;
  severity belongs to bands/banners. The drawer 7-day delivery chart is
  the one state-colored line (it *is* a pace-health signal) and carries a
  faint same-color area wash (`fill-opacity .10`) + a `--border` baseline.
  Chart series read the `--viz-*` palette; the OpenSincera peer charts render
  Newsweek = ink vs peers = warm gray — never brand red on a series.
- **Inline-SVG geometry — width-fill vs uniform (the 2026-06-13 "distorted
  graph" bug, fixed in three parts):** the rule is **the wider the box a chart
  occupies, the less it may stretch.** Pixel-fixed-height SVGs that fill width
  under `layout="wide"` get crushed flat — so anything wider than a KPI tile
  scales uniformly.
  - `_sparkline_svg` **default** (`uniform=False`, the KPI tiles **and** the
    Direct mobile graph-card delivery sparkline) are **compact fixed-height
    sparklines** that *do* stretch to fill width (`preserveAspectRatio="none"`).
    The tile is only ~130px, so the stretch is mild; every stroke is still
    pinned with `vector-effect="non-scaling-stroke"` and end-dots are drawn as a
    **zero-length round-capped `<path>`** (`d="M{x} {y}h0"`,
    `stroke-linecap="round"`), never a `<circle>` — a circle smears into an
    ellipse at the rendered width. The stretch regime keeps the line **flush**
    (`XPAD=0`, end dot at `x=W`), so the dot's 4px round cap pokes ~2px past the
    viewBox edge; the svg carries **`style="overflow:visible"`** (stretch regime
    only) so that cap renders into the adjacent margin instead of the viewport
    clipping it to a half-dot (the 2026-06-13 "cut-off dot" on the mobile card).
    Uniform mode insets with `XPAD` instead, so it needs no overflow.
  - `_sparkline_svg(uniform=True)` (the **drawer small multiples** —
    Viewability + (VCR, video only) + CTR + Attention + SIVT + GIVT, the DV
    three added 2026-06-13; Attention targets 100, SIVT/GIVT target 1%, and
    their per-LI
    daily series come from the precomputed `dl.attention_daily_series_by_li` /
    `dl.ivt_daily_series_by_li` dicts — one groupby pass, not a per-row scan of
    the 290k-row IVT table; a panel is skipped when the line has <2 days of DV
    coverage) scales **uniformly**: wide viewBox (`300×34`), *no*
    `preserveAspectRatio="none"`, CSS `width:100%; height:auto`. Their `.nw-sm-grid`
    panels run ~370px on the wide layout, so the old stretch crushed the trend
    flat exactly like the delivery chart did (the "viewability/CTR still
    distorted" follow-up). The wide viewBox keeps the rendered height compact
    while scaling proportionally; an `XPAD` x-inset keeps the end dot off the
    panel edge. **Don't pass these through the default stretch path.**
    **CTR is always shown; VCR is added only for video lines** (`is_video`),
    so a **video line shows 6 cards** (Viewability · VCR · CTR · Attention ·
    SIVT · GIVT) and non-video shows 5 (Roger 2026-06-15 — video used to show
    VCR *instead of* CTR, so the CTR card was "missing"; now it shows both).
    The 6-card grid carries a **`.nw-sm-grid--6`** modifier that widens the
    desktop row from `repeat(5,1fr)` to `repeat(6,1fr)` so the cards stay in
    one aligned row; ≤1024px / mobile is the 2-col default (3 rows of 2).
    VCR/Viewability format 1dp, CTR 2dp; each panel still skips when its
    series is `None` (e.g. a video line with no daily completion data shows
    no VCR card).
  - `_drawer_delivery_chart` is a **real chart**, so it scales **uniformly**
    (plain `viewBox` `600×112` + CSS `width:100%; height:auto`, *no*
    `preserveAspectRatio="none"`) — geometry is never warped. Its panel
    (`.nw-drawer-chart`, and the sibling `.nw-sm-grid`) is capped at
    `max-width:760px` so on the wide layout it stays a proportioned card
    instead of a stretched-flat band; the date row sits inside the panel
    and caps with it, staying aligned under the 7 points. Don't reintroduce
    `preserveAspectRatio="none"` here. **On desktop (≥1025px) the delivery
    chart spans the full drawer width and the `.nw-sm-grid` small-multiples sit
    in ONE aligned row of 5 directly below it** (`.nw-drawer-charts` wrapper;
    both children's `max-width:760px` cap is overridden to `none` and the grid's
    `grid-template-columns` becomes `repeat(5,1fr)` — Roger 2026-06-15). So the
    chart's left edge and the row of 5 line up, full-bleed. A first cut tried a
    **flex side-by-side** (chart ~760 left, grid lifted to the right) but the
    short chart sat next to a 3-row 2-col grid and read ragged / unaligned — the
    full-width-on-top layout is the fix. ≤1024px / mobile the wrapper is a plain
    block (no media-query override), so the chart keeps its 760 cap and the grid
    stays 2-col, stacked exactly as before.
  - `_pmp_drawer_trend_chart` (the PMP deal drawer's neutral 7-day trend
    charts — **revenue · total requests · bid responses**; revenue-only until
    the bid-funnel pair was added 2026-06-14) is the delivery chart's twin —
    same `600×112` uniform scaling + area-wash + baseline + end-dot — but
    **NEUTRAL** (`--text-secondary`): a trend is shape, not a pace-health
    signal, so the eCPM-vs-floor banding keeps severity and the line stays
    neutral (the delivery chart is the *only* state-colored line). `money=False`
    drops the `$` for the count charts (K/M formatting), and **each chart skips
    when its metric sums to ≤0** — so Pubmatic (its `total_requests` is
    unpopulated upstream) shows revenue + bid responses, and any deal without
    funnel rows shows revenue only. **On desktop (≥1025px) the three charts wrap
    in a `.nw-pmp-charts` flex row**: revenue spans the **full** drawer width on
    top (`:first-child { flex-basis:100% }`) and total requests + bid responses
    sit **paired in a row below** (`flex:1 1 240px`) — the same "headline +
    funnel row" rhythm as the Direct drawer's full-width delivery chart over its
    small-multiples row, which kills the tall 3-high full-width stack that left
    the drawer's right half empty (Roger 2026-06-15). The variable count rides
    the flex for free: a 2-chart deal (revenue + responses) shows revenue full +
    responses full below; a revenue-only deal shows one full-width chart.
    ≤1024px / mobile the wrapper is a plain block, so every chart stacks
    full-width as before. **All three SSPs report the bid funnel** —
    the earlier "GAM has no funnel" assumption was wrong: GAM's per-deal funnel
    lives in a *separate* table, `gam_deal_bid_daily` (`deals_bid_requests` =
    ad requests, `deals_bids` = bid responses), keyed by `programmatic_deal_name`
    — the same Deal key, so it merges with the GAM revenue rows on
    `(ssp, deal, date)` in the per-column groupby-sum (45 delivering GAM deals
    carry it). The per-deal series come from
    `dl.daily_series_by_deal(_pmp_daily, <col>)` (revenue via the
    `revenue_daily_series_by_deal` wrapper, which the test still pins) —
    total_requests from GAM `deals_bid_requests` / Magnite `bid_requests` /
    Pubmatic `total_requests`, bid_responses from GAM `deals_bids` / Magnite
    `bid_responses` / Pubmatic `non_zero_bid_responses`. `_pmp_daily` rebuilds a
    daily frame from `gam_pmp_deals` (revenue) + `gam_deal_bid_daily` (funnel) /
    `magnite_deal_daily` / `pubmatic_deals` (the daily rows the PMP summary
    aggregates away) keyed by **(SSP, Deal)** — match each source's row key
    exactly (GAM `programmatic_deal_name`, Magnite `deal`, Pubmatic `deal_label`
    = deal→publisher_deal_id→deal_meta_id) or the lookup misses. The window is a contiguous last-7-days ending at the latest date
    present (PMP lags ~2 days), 0-filled. The chart + the card sparkline
    (`_pmp_spark_svg`) are **self-contained in the PMP scope** — the Direct
    `_sparkline_svg` lives behind `if gam_df.empty: … else:` and is *not*
    reachable from the PMP block, which always runs. Pinned by
    `test_revenue_daily_series_by_deal`.
  - `_pmp_spark_svg` (the PMP card revenue sparkline) **scales UNIFORMLY**
    (wide `300×34` viewBox, *no* `preserveAspectRatio="none"`, `XPAD` inset,
    CSS `height:auto`) — **NOT** the Direct card's stretch regime. The PMP
    card's spark box is ~9:1, far from a `56×20` viewBox, and under that
    anisotropic `preserveAspectRatio="none"` stretch iOS Safari distorts the
    non-scaling round end-cap into a smeared horizontal blob and thickens the
    line unevenly (the 2026-06-14 "graphs look off" bug). The Direct card
    survives the stretch only because its box is near-square (~3:1, close to
    the viewBox). Rule: a stretch-regime sparkline is only safe when its
    rendered box stays near the viewBox aspect; for a wide-and-short box, go
    uniform.
- **Direct drawer identity = one consolidated spec card *after* the charts**
  (`_drawer_html` → `.nw-li-card`, 2026-06-15). The drawer used to open with the
  raw LI name in a monospace box at the **top**, then dump a flat 9-cell
  `.nw-meta-grid` at the **bottom** whose **`Order` field repeated that same raw
  name** — the name appeared twice and the metadata read as an afterthought
  ("thrown in after all the graphs", Roger). Now the name + info are
  consolidated into one card below the status banner + charts: a `.nw-li-head`
  leads with the **full GAM line-item name** as the title (`.nw-li-name`,
  **mono** — it's a structured technical identifier, not an editorial headline;
  Roger's call, NOT the friendly `<Advertiser> — <Campaign>` derivation — the
  detail view shows the real complete GAM name, while the **table ROWS keep the
  friendly `dl.line_item_display_name`** since it's scannable + the A–Z sort
  key). **The title is a `<div>`, NOT an `<h…>`** — Streamlit's framework CSS
  styles markdown headings via container-scoped selectors that outrank a bare
  class, so an `<h3 class="nw-li-name">` rendered at Streamlit's heading size
  (~24px), not the 13px set here; the long name then wrapped to ~8 lines on
  mobile (Roger 2026-06-15). A `<div>` dodges the heading selectors so
  `.nw-li-name` wins. Don't make it a heading tag again. + a **GAM-ID chip**
  (pill, deep-links to GAM), then **3 hero pacing
  tiles** (`.nw-li-hero`: Goal / Delivered + a `progress_pct` bar / Remaining,
  compact `_kmb` K/M figures in serif) over a **tinted detail grid**
  (`.nw-li-grid` auto-fit: Flight · Format · CPM · Revenue · Clicks · Seller,
  **+ Creative duration on video lines only** — `_is_video`, since a duration is
  only meaningful for video; non-video lines show 6 cells, Roger 2026-06-15). It
  **adds Delivered + Revenue** (weren't in the old grid)
  so the card is self-contained. Only **one name** is shown (no friendly-name title + raw-string
  caption stacked — that read as "two names", redundant; Roger 2026-06-15) — the
  full GAM name is it, and the friendly name's useful parts (Format / CPM /
  Seller) are decoded into the grid.
  The **`Status` grid cell was also dropped** (Roger 2026-06-15) — it was
  redundant with the top pacing banner (`_drawer_status_banner`, the
  `✓ On track` / `⚠ Underpacing` / … verdict the drawer still leads with),
  which conveys delivery state at a glance.
  This is the Direct drawer only — the **PMP** drawer keeps `.nw-drawer-head` +
  `.nw-meta-grid` (still used there and by the bid-metrics strip). Chosen from a
  3-option visual mock (sectioned spec sheet / definition list / **hero tiles**,
  Roger picked hero tiles).
- **Categorical chips read from `--viz-1…6`** (deal-type pills, seller
  hash colors), never the state scale.
- Fonts: licensed binaries go in `static/fonts/` (drop-in, gitignored;
  see its README; served via `enableStaticServing`); fallbacks Georgia /
  Helvetica apply while it's empty.
- **Responsive: desktop-first + a mobile override block** at the bottom of
  the style block (behind `@media` queries, source-ordered last so they
  win). Desktop layout is untouched. ≤1024px: the 9-up KPI strip becomes
  a fluid `auto-fit minmax(96px,1fr)` grid. That auto-fit packed 4 tiles
  across on a phone and crushed them (labels wrapping mid-word), so ≤640px
  the strip is **pinned** explicitly: the main 9-tile `.nw-kpi-row` to
  3-up (clean 3×3), the PMP 4-tile `.nw-kpi-row.nw-kpi-row--pmp` to 2-up
  (2×2). That PMP modifier is a **two-class selector** (not an inline
  style) precisely so it outranks the ≤1024 single-class auto-fit rule and
  holds 4-up on desktop/tablet while the ≤640 rule can still take it to
  2-up.
  ≤640px: banners stack 1-up, the tab row stays horizontally swipeable
  (`overflow-x:auto`). Both the **Direct** and **PMP** 12-column tables
  **collapse to graph cards** (see the next bullet). Drawer meta-grid 4→2.
  Most tab filters reflow for free (Streamlit stacks `st.columns`). When
  adding a fixed multi-column grid, add its mobile rule here too.
- **Stale deals = a read-only row in the PMP signals accordion** (no bid
  responses for 90+ days, still seen in the source — `dl.stale_deal_mask`
  **AND** `dl.recently_seen_mask` over `pmp_last_bid_date`, so paused/removed
  deals already drop off). Each sub-row is the `Advertiser — Campaign` name
  (`dl.pmp_deal_display_name`) + a meta line (SSP · last bid · **days-idle**
  colored by `dl.idle_band`, amber 90+ / red 180+, via `.nd-idle`), sorted
  most-idle first. Folded up from a standalone `st.expander` 2026-06-14;
  the **Archive action was removed** ("no longer needed", per Roger) along
  with its creds-gating helpers (`_gam_creds_ready` / `_gh_dispatch_ready` /
  `_dispatch_archive_workflow`), the secret-capability diagnostic, and the
  `.nw-stale-*` CSS — so the row is plain static HTML and lives inside the
  accordion (which can't host Streamlit buttons). The backend archive path
  is untouched if ever wanted again: `GAMClient.archive_proposal_line_item`
  (SOAP), `scripts/archive_pli.py`, `.github/workflows/archive_pli.yml`.
- **Direct + PMP tables → "graph card" rows on mobile (Solution 3).** Each
  row is a `<details>` whose summary is the 12-column grid on desktop; the
  builder also emits a hidden mobile card. ≤640px a marker class on the
  table wrap swaps them — `summary`/`.nw-*-row` drops `display:grid`,
  `> *:not(.nw-*-m)` is hidden, and the card shows — so the row reads as a
  compact card with no horizontal scroll, and tapping it still opens the
  same drawer. Desktop is untouched.
  - **Direct** (`.nw-tbl-direct` → `.nw-row-m`): name + pace bar + 7-day
    delivery sparkline + revenue/pace. Pace bar reuses the row's pace
    banding (`_pacing_critical`/`_warn_low`/`_warn_high`); sparkline is
    `_sparkline_svg(_row_daily_imp_series(row), klass="")` (compact stretch
    regime). Both visuals carry a tiny muted uppercase eyebrow
    (`.m-pbar-l` "pace" / `.m-spark-l` "delivery 7d") so the bare bar
    isn't ambiguous — the bar shipped unlabeled and read as a mystery on
    the live card (2026-06-13).
  - **PMP** (`.nw-tbl-pmp` → `.nw-pmp-m`): deal name (left) + an
    **eCPM-vs-floor bar** + a **7-day revenue sparkline**; the right column is
    the **deal-type pill** (`.m-dt`, top, fixed spot) over revenue / eCPM /
    impressions. The bar scales eCPM against `2 × floor` so the floor sits
    at the **50% tick** (the bar's own banding is unchanged; the eCPM *cell*
    now uses the 3-step `dl.ecpm_floor_band` — see the eCPM-vs-floor convention
    above). The sparkline (`_pmp_spark_svg`,
    "revenue 7d" eyebrow) sits under the bar — both are kept (the bar is the
    yield-health signal, the sparkline is the trend). The type pill is pinned
    **top-right** rather than inline after the name: deal names vary in length
    (and wrap), which scattered the pill across the column (2026-06-14).
- **Both big tables paginate at 25 rows/page** (`_DIRECT_PAGE_SIZE` / PMP
  `_PAGE_SIZE`). The Direct (`direct_page`) and PMP (`pmp_page`) tables each
  render only the current page's slice into the custom HTML grid, with the same
  pager **above and below** (hidden when there's a single page). Slicing is
  positional (`.iloc`) so it **preserves the index labels** — the Direct per-row
  `_vw_rate`/`_ctr_rate` lookups (`view_gam.index.get_loc(row.name)`) still
  resolve on a sliced page. **Page resets to 0 on any filter change** (a
  filter-signature guard, `_direct_filter_sig` / `_pmp_filter_sig`) so a narrower
  filter can't strand you on an out-of-range page; the index is also clamped to
  `[0, N-1]` each run as a backstop. The Direct table was **un-paginated until
  2026-06-14** — it built every filtered LI (thousands in cache) into one DOM per
  rerun; the PMP table paginated earlier.
  - **The pager is a compact one-row bar** (`_compact_pager`, 2026-06-14) —
    `‹` · centered **Page X of N** (+ a muted "N of M shown" subline) · `›`. It
    replaced a `st.columns([1,4,1])` + full-width `st.button` layout that
    **stacked into three full-width blocks on mobile** (Roger flagged it as
    bulky). The shared helper wraps the two arrow buttons + an HTML caption in a
    keyed **`st.container(horizontal=True)`** (the same inline-on-mobile trick
    the filter bars use); CSS hooks `.st-key-nwpgrwrap_*` — `space-between` pins
    the arrows to the edges of a `max-width:430px` centered bar (so desktop
    doesn't sprawl), arrows are 46px squares, disabled at `opacity:.4`. The
    button keys are `nwpgrbtn_<name>_{prev,next}`, container key
    `nwpgrwrap_<name>` (`name` ∈ direct_top/bot, pmp_top/bot) — kept on distinct
    prefixes so the container CSS selector doesn't also catch the button
    wrappers. Page-state vars/callbacks (`_direct_cur_page`, `_pmp_go_next`, …)
    are unchanged — only the rendering moved into the helper.
- **Campaigns filters are a popover + active chips, not a dropdown row.**
  The six Campaigns filters (Seller / Advertiser / Format / Status /
  Team / Account Manager) live inside one `st.popover` whose trigger
  reads "Filters · N"; whatever is applied renders as removable chips
  beside the trigger, both inside a keyed horizontal container
  (`st.container(horizontal=True, key="nw_filter_bar")` →
  `.st-key-nw_filter_bar`, which the pill CSS hooks). Chips clear via
  `on_click` callbacks that reset the widget's `st.session_state` key;
  the six widget **keys are unchanged**, so the filtering logic below is
  untouched. The active list/count is read from `st.session_state` at the
  top of the run (Status seeds its default through the `_status_ver`
  guard) so it reflects the latest selections. This replaced a
  `st.columns(6)` row that stacked into six full-width dropdowns on
  mobile and buried the data below the fold. The **PMP deals** section
  lower on the same page got the identical treatment — a second keyed
  container (`nw_pmp_filter_bar`) for its six multiselects (Deal Type / SSP /
  DSP / Format / Deal Source / Team) plus one **option toggle** in the same
  popover: **Show deals under $100/day** (`pmp_show_low_rev`, default off —
  was a standalone checkbox above the table, moved into the popover; filters
  only the table view `_pmp_display`; when it hides deals the table subtitle
  spells out the gap — `N of M shown · K under $100/day hidden` — so the
  difference doesn't read as missing data). The **Deal Type** multiselect
  **defaults to `Private Auction` / `Preferred Deal` / `Private Marketplace`**
  (Programmatic Guaranteed excluded on load) — seeded once into
  `st.session_state["campaigns_pmp_deal_type_filter"]` (intersected with the
  configured types) so the multiselect picks it up with no `default=` arg, and
  it shows/clears through the existing Deal-type chip (clearing it restores
  All, PG included). This replaced a brief standalone "Exclude PG" checkbox
  (reverted — the Deal Type filter already covers it). The PMP-signals
  accordion is `<details … open>` (default-open even on mobile; the separate
  Needs-attention card keeps its collapsed-on-mobile default since `open` is
  per-element). The other tabs (By site / size, By DSP, Pubmatic, Magnite)
  still use plain `st.columns` filter rows.
- **Campaigns landing = triage filter strip → single Revenue lead → slim flight
  monitor.** (2026-06-23 handoff redesign — `docs/design_handoff/`; the refreshed
  mockups are `Campaigns Full Redesign (compact).html` + `Campaigns Mobile.html`.
  Supersedes the 2026-06-21 "Editorial" layout's briefing-lede accordion +
  two-hero KPI band + side-by-side scorecards. Still all normal flow, no
  `position:fixed`.) Reading order, top to bottom:
  1. **Triage filter strip** (`.nw-triage` / `.nw-fpill`): the **"Needs you
     today"** row is now **single-select filter pills that scope the Direct table
     below**, not an expand-in-place accordion. Pills: **All flagged · Ending
     soon · Underpacing · Overpacing · Viewability**, each a count + severity dot.
     They're **query-param `<a>` links** (same nav as the tab row): a category
     sets `?view=campaigns&triage=<key>`; **"All flagged" (no param, default)
     shows the full book** — its count is the **distinct union** of all flagged
     LIs, *not* a filter target. Clicking a category narrows **only the table** —
     KPIs and pill counts stay on the full (popover-)filtered `view_gam`. Counts
     are the **TRUE uncapped offender counts** (`_under_idx`/`_over_idx`/`_vw_idx`
     from the same pacing-band + viewability-benchmark thresholds; `_ending_idx`
     from `dl.landing_at_risk`); `_triage_sets` maps key→index set. A **0-count
     category pill renders disabled** (can't filter to empty); the active pill
     stays clickable. The active key is read from `?triage=` and folded into
     `_direct_filter_sig` (so switching pills resets the page to 0); the table is
     sliced from **`_direct_view`** = `view_gam` narrowed to the active index set
     — the per-row `_vw_rate`/`_ctr_rate` `index.get_loc` lookups stay keyed on
     the **full** `view_gam`, so they still resolve — and the table subtitle names
     the category (`<Category> · N of M line items`). The **"All flagged" dot is
     the brand-red accent** (per the design mockup `.fpill.all { --c: var(--brand) }`
     — it marks the primary "show everything" pill and reads as chrome like the
     eyebrow tick, not a data severity); Ending/Underpacing are severity red, and
     triage dots **keep their color when the pill is active** (no surface-0
     override — matches the mockup). The dead briefing builders (`_na_row` / `_na_subrows` /
     `_lr_rows_html` / `_*_detail` + the `.nw-brief*` / `.nw-na-srow` / `.nw-lr-*`
     CSS) were removed; the **`.nw-na-*` shell is kept** — the PMP-signals
     accordion still uses it.
  2. **KPI band — 9-up grid with ONE lead metric** (2026-06-23 handoff):
     **Revenue is the lead tile** (`.nw-tile--lead` — brand-red 3px top rule +
     30px serif number) so the page totals out-rank the Priority-Flight CPA; the
     other **eight** (Avg pacing now among them) are standard 23px tiles
     (`_kpi_tile(..., lead=…)`). This **replaced the two double-width
     `.nw-hero-tile` heroes** (Revenue + Avg pacing at 40px) from the 2026-06-21
     cut. Layout: base is a wrapping `auto-fit minmax(120px,1fr)` grid (so 9 tiles
     never crush on tablet), **desktop (≥1025px) pins `repeat(9,1fr)`** (one row),
     **≤640px is 2-up with the Revenue lead spanning full width**. All nine still
     use the shared `.kpi-spark` **UNIFORM-regime** sparkline (round end-dots; the
     stretch regime distorted the dot on iOS Safari — Roger 2026-06-22).
     The strip carries a **"Today's totals"** `.nw-section-eyebrow` header, and
     **every tile shows a trend chip** between the value and the sparkline
     (`_kpi_delta_sub` → **`dl.trend_delta`**, tested): latest-vs-prior-avg as
     `▲ 14.3%` (muted green, the design's improving tier) / `▼ …` (amber<5 / red≥5
     when worsening) / `flat`, with the subtitle below the spark = **"vs 7-day
     avg"** for the pct metrics (Revenue, Impressions) and **"target X"** for the
     pp metrics. SIVT/GIVT pass `invert=True` so a *rise* reads as worsening, not
     green. This is the image-2 tile anatomy (label / value / delta / spark / sub);
     it replaced the single combined subtitle line. (2026-06-23 full-redesign pass.)
  3. **Priority flights = slim MONITOR rows** (`.nw-flight`, 2026-06-23 handoff)
     under a **"Priority flights · daily monitor"** `.nw-section-eyebrow` whose
     trailing `.nw-section-sub` reads **"2 betting flights · CPA goal $<ttd_cpa_goal>"**:
     each flight is **one slim full-width row** that *is* the `<summary>` of the
     collapsible `.nw-na` card — name · date · **CPA + goal pill** (✓ under / ✗
     over) · 4 stats (Conv · Spend · CVR · % of goal) · a **breach-shaded
     daily-CPA sparkline** (`_ttd_cpa_spark` — state-colored line + dashed goal
     line + red tint over the above-goal breach zone; uniform regime) · **"View
     detail →"**. The **full editorial scorecard stays one tap away** in the
     `<details>` body, **collapsed by default** (the cards now **stack** full-width
     — no longer `st.columns(2)` side-by-side — and no longer render `open`). The
     left border / line / pill read **crit when over goal / pos when under**
     (`dl.cpa_goal_delta`, two-reds rule). Expanded, the body is the 2026-06-22
     **"Editorial scorecard"** (`_render_ttd_cpa`): a **CPA hero** figure + a quiet
     4-stat grid, two **SVG trend charts** (`_ttd_trend_svg` — area = daily
     conversions, line = daily CPA, uniform regime), then **two breakdown tables —
     by ad size and by format** (`s["by_ad_size"]` / `s["by_media_type"]`). **Ad
     size is parsed as a `WxH` token from the `creative` name** — the TTD tables
     have no `creative_size` column; size lives in the creative string (e.g.
     `…_DisplayBanner_300x250_May_…`). Video creatives carry a duration (`RT_30s`)
     not a pixel size, so they drop out of the size table. On prod June data the
     sizes are 300x250 / 320x50 / 728x90.
     **Each card's date window follows the dashboard's Status filter**
     (Roger 2026-06-22). `ttd_cpa_summary(df, start=…, end=…)` filters rows to
     `[start, end]`; the dashboard passes **`start` = the earliest `start_date`
     among that campaign's GAM LIs that pass the active filters**, looked up from
     the already-filtered `view_gam` by an `order_name` token (`_ttd_li_start`,
     "Luckyland" / "Chumba"). So with **Status = Delivering** (the default) only
     the active LIs count — and since those started this month, last month's
     now-*Completed* flight drops out; widen Status to include Completed and the
     window extends back. (These orders are `Newsweek_PG_Gambling_…`, which reach
     `view_gam` because `included_order_patterns` is `["Newsweek_Direct%",
     "Newsweek_PG%"]`.) No matching LI in the filtered view → `start=None` →
     flight-to-date (whole frame). **The summaries are therefore computed in the
     Priority-flights render** (after `view_gam` is filtered), not at load time.
     Pinned by `test_ttd_cpa_summary_window` / `_by_ad_size` /
     `_ad_size_from_creative`.
     **The two cards STACK full-width** (2026-06-23 — was `st.columns(2)`
     side-by-side until the slim-monitor redesign; the `.nw-ttd-wrap .nw-na` rule
     still lifts the shared `.nw-na` 760px cap so each fills the width). **Each is
     graded against a CPA goal** (`ttd_cpa_goal` setting, default **$50** — matches the seller-comms CPA report to Ivy, Roger 2026-11-12; was $150 — editable
     in Settings → Direct): the slim row's goal pill + the scorecard CPA hero show
     a `✓ under` (green) / `✗ over` (red) verdict via
     `dl.cpa_goal_delta`, and `_ttd_trend_svg` draws a dashed reference line at the
     goal on the Daily CPA chart (`ref=` param, folded into the y-scale so it stays
     on-canvas; default `None` leaves the drawer's reuse of the helper untouched).
     Over/under reuses the `kpi-delta-up/down` colors, so it obeys the two-reds
     rule. Pinned by `test_cpa_goal_delta`.
     **Per-LI CPA in the Direct drawer** (2026-06-22): the Direct LI drawer shows
     a **CPA acquisition** block (CPA · conversions · daily-CPA chart) for the
     gambling LIs with TTD data. **The join is the GAM/TTD shared `deal_id`.**
     GAM's report **`DEAL_ID` dimension equals the TTD feed's `deal_id`** for our
     PG flights (verified 2026-06-22: live LI 7328197875 → deal 4211124 = TTD
     Chumba; 7315575731 → 4215587 = TTD Luckyland) — so `gam_campaigns` now
     carries a **`deal_id`** column (`GAMClient.run_li_deal_map_report`, a
     *separate* `[LINE_ITEM_ID, DEAL_ID]` report — DEAL_ID is incompatible with
     the delivery report's metric set and would multiply rows — left-merged in
     `refresh_gam`), and `dl.ttd_cpa_for_deal(ttd_df, row.deal_id,
     start=row.start_date)` aggregates the matching TTD rows from the LI's start.
     `PROGRAMMATIC_DEAL_ID` is **not** a valid v1 dimension; the SOAP
     ProposalLineItem carries no deal-id field, so the report dimension is the
     only source. The deal_id is normalized through `dl._norm_deal_id` (strips a
     `.0` float suffix — the #151 hazard). **The old name-token join
     (`dl.cpa_join_key` → `"casino|728x90-300x250"` → `dl.ttd_cpa_for_li`) is kept
     as a fallback** for any LI still missing a deal_id; it's brittle precisely
     because the GAM LI and TTD ad_group disagree on AE token (RShore↔ILee), the
     `Casino-Gamblers` hyphen, and ad-size taxonomy — which is why deal_id is now
     primary. `_ttd_trend_svg` is **hoisted** out of `_render_ttd_cpa` so the
     drawer reuses the same chart. Pinned by `test_ttd_cpa_for_deal` /
     `test_cpa_join_key` / `test_ttd_cpa_for_li`.
  - **PMP signals** moved out of the rail into the **PMP section's normal flow**
    (`_pmp_sig_slot = st.empty()`), so PMP triage sits with the PMP content.
  - Same values/subtitles/series as before — **only presentation changed**; all
    decision logic untouched. Chosen from a **5-direction mock**
    (`docs/campaigns_redesign_options.html` — Editorial / Cockpit / Status board
    / Split / Tiles 2.0; Roger picked **Editorial**, 2026-06-21).
  - **Local QA without prod:** `scripts/seed_local_demo.py` fabricates a
    throwaway SQLite DB (`DATABASE_URL=sqlite:///…`) with the Campaigns tables
    so the dashboard renders on synthetic data — DV tables fall back to empty on
    SQLite (Postgres-only date SQL), so Attention/SIVT/GIVT show "—".
- **Campaigns alerts = the triage filter strip** (landing layout point 1
  above), **not** a Needs-attention accordion anymore (2026-06-23). Until then
  the pacing/viewability/ending-soon exceptions rendered as one forced-open
  `.nw-na` card (`<details … nw-na--always open>`) with a tap-to-expand row per
  category — the `_na_row` / `_na_subrows` builders over the (head-capped)
  `_under_rows` / `_over_rows` / `_vw_anom_rows` offender sets. **That card, its
  builders, and the `.nw-na--always` modifier were all removed.** The exceptions
  are now **filter pills that scope the Direct table** (uncapped offender *index*
  sets — `_under_idx` / `_over_idx` / `_vw_idx` / `_ending_idx` — from the same
  configured benchmark thresholds). The **`.nw-na` accordion shell survives** and
  is still used by the **PMP-signals** card and the **priority-flight monitor**
  cards (both collapse to a one-line header on mobile, forced-open on desktop via
  `@media min-width:641px`). The PMP tab still uses the simpler `.nw-banner` strip.
- **PMP signals accordion** (under the PMP KPI strip, 2026-06-14). One
  `.nw-na` card (reuses the Needs-attention CSS, so it collapses to a
  one-line header on mobile and is forced-open on desktop) titled "PMP
  signals", **default-open** (`<details … open>` — per-element, so the
  separate alerts card stays collapsed). One inline-expanding row per
  signal.
  **Each deal inside a signal is tap-to-expand to the same drawer the main PMP
  table row opens** (`_render_pmp_signals` / `_sig_deal_wrap`, 2026-06-14):
  delivering deals (matched in `_combined_prefilter` by `Deal` name — momentum
  deal keys equal `combined_pmp["Deal"]` per SSP, so they hit) get the full
  `_pmp_drawer_html` (yield banner · 7-day revenue chart · bid metrics ·
  metadata grid); no-delivery / long-stale deals (no delivery data) expand to a
  **setup grid** instead (status/floor/dates, or SSP/last-bid/first-seen).
  **Render-ordering gotcha:** the card draws into an `st.empty()` slot placed
  under the KPI strip, but is *built* by `_render_pmp_signals()` called
  **after** `_pmp_drawer_html` + the revenue series are defined further down —
  the slot keeps the visual position while letting the deal rows reuse the
  table's drawer (defined later in the script). `_sp_rows_for` grew an optional
  `wrap` callback so momentum rows wrap the same way. The per-signal rows:
  - **Spend momentum** (neutral `sev-info`): the combined-PMP movers list.
    Decision logic is `dl.spend_momentum(df, name_col, rev_col)` (tested) —
    GAM + Magnite + Pubmatic PD+PA normalized to `(deal, _date, _rev)`,
    concatenated into **one** list (no per-SSP buckets, **PMP-only**, no
    Direct), split into an **adaptive** recent-vs-prior window
    (`w = min(7, D//2)` distinct dates → 7-vs-7 once the pulls carry 14
    days, behaviour-identical 3-vs-3 on a 7-day cache), filters deals to
    ≥$0.50 in a window then `|Δ| > $100`, sorts by recent revenue. Rows
    (`_sp_rows_for`, the `.sp-*` classes) are a two-tier advertiser/campaign
    label (`dl.pmp_deal_display_name`) + `prior → recent` flow + colored Δ
    (gaining `--state-positive-muted` / losing `--state-critical`). Header
    count = gaining + losing.
  - **No delivery** (`sev-red`): seller-owned PA inventory set up but not
    winning impressions, from `gam_pa_metadata`. **Excludes** deals that
    are actually delivering (present in `gam_pmp_deals` with impressions),
    **canceled** (dead by intent), and **open-auction** backstop (AE token
    `OpenAuction` — Google demand facilitation, not AE-managed). Grouped by
    **seller** — the AE parsed from the deal name (`Team-(USA|INTL)_<AE>`)
    resolved through **settings.json `ae_names`** (which carries the case
    variants, so `ILee`/`Ilee` both → "Ivy Lee"), busiest seller first.
    **Each seller is a collapsible row** (`.nd-sg` `<details>`, 2026-06-14):
    an initials avatar (`.nd-av`) + name + `count · worst-Nd` summary, deals
    nested inside, collapsed by default — so the seller overview is scannable
    and a 18-deal seller doesn't bury the rest (the prior flat list with a
    faint `.nd-ghead` header made "which deals belong to which seller" hard
    to read). Each card: readable `dl.pmp_deal_display_name`, a **PA/PD deal-type
    pill** (`_dt_pill`) pinned top-right (`.nd-top` flex), an Active/Pending
    status label (pending amber), and **days-inactive** =
    `dl.idle_days(last_bid_date, create_time[:10], today)` — last bid from
    `pmp_last_bid_date` when tracked (true inactivity), else days since
    `gam_pa_metadata.create_time` (set up but never bid) — colored by
    `dl.idle_band` (amber 90+, red 180+); most-inactive first within each
    seller. Header detail surfaces the actionable **active** count.
  - **Stale deals** (`sev-amber`): the read-only stale-deals row (full
    detail in the "Stale deals" convention above) — no bid responses 90+
    days, still seen. Same `.sp-row` layout: `Advertiser — Campaign` + a
    meta line (SSP · last bid · `.nd-idle` days-idle). Folded in here
    2026-06-14; the archive action was removed.

## Direct tab — "Ending soon" triage (landing-risk)
Surfaces Direct line items whose flight ends soon AND that are projected,
at the current daily pace, to finish under goal — the under-delivery the
Cartier line hit (ended at 99%). **As of 2026-06-23 this is the "Ending soon"
triage pill** (landing layout point 1): clicking it filters the Direct table
to the at-risk lines (`_ending_idx`), and the pill count is how many there are.
(History: briefly a separate side-by-side card, then 2026-06-17 the first,
most-severe **band inside the Needs-attention accordion** with rich
projected-vs-goal subrows — two-tier name + days-left + a faint-vs-solid
landing bar + `~Nk short`. The accordion was replaced by the triage strip, so
that per-line landing detail is gone; the pill + the table's own pace/progress
columns carry it now.)
Decision logic is `dl.landing_projection` (projected = delivered +
daily×days_left, daily from `impressions_1d`) and `dl.landing_at_risk`
(ending within window AND projected < threshold), tested in
`tests/test_dashboard_logic.py`. Two settings drive it:
`landing_window_days` (default **7**, owner's pick 2026-06-17) and
`landing_threshold_pct` (default **100**). Caveat proven on prod: at a
7-day window only ~1 line flags, while the biggest shortfall risks
(e.g. an Infiniti line pacing to 81%) are still ~14 days out where
they're most fixable — **widen `landing_window_days` to 14 to catch them
early** (flags ~10). `impressions_1d` is yesterday's delivery; a 7-day
average would be steadier if pacing is spiky.

## Dashboard deploy (Azure App Service)
**Production is Azure App Service since 2026-11-27** — https://adops.azurewebsites.net, behind Newsweek's Entra login, deployed from `main` by `.github/workflows/deploy_dashboard_azure.yml`. Runbook: `docs/azure_dashboard.md`. The old Streamlit Community Cloud app (`newsweek.streamlit.app`, Roger's personal account) was **deleted 2026-11-27**; notes below that say "Cloud" now apply to App Service (also UTC, same `st.cache_data` caching).

**Streamlit Cloud history:** production deployed from `main` (since ~2026-05-22). Previously was pinned to `mac-studio`, but that branch is no longer the deploy target. Push to main → Cloud auto-redeploys within ~60s. Don't merge main → mac-studio out of habit unless someone has explicitly re-pointed Cloud back at it.

**The Cloud runtime is UTC — the dashboard's "today" must be Eastern.**
Streamlit Cloud's container clock is UTC, so a bare `date.today()` /
`datetime.now()` rolls to the *next* calendar day after ~8pm ET (once UTC
crosses midnight), while the cached data is keyed to the GAM network tz
(`America/New_York`) and so is Roger's wall clock. That mismatch surfaced
**6/30-dated** labels on the evening of 6/29 (#339) — a date *label/axis*, not
data (no table held 6/30 rows). All display/pacing "today" reads in
`dashboard.py` therefore go through **`_today_et()`** (`datetime.now(_ET).date()`,
`_ET = ZoneInfo("America/New_York")`): the date-range presets (`_preset_range`),
landing-risk window, pacing projection, "day N of M" flight labels, the
drawer/small-multiples 7-day date rows, and the stale-deal cutoffs. **Use
`_today_et()` for any new "today" in dashboard.py.** Intentionally left UTC: the
`_pulled_at` ISO timestamp and the header clock-chip's exception fallback (its
primary path already prints ET). This mirrors the *pull* side, which already
derives dates in ET (`refresh_gam_hourly`, `gam_client._ts_to_date`) — and note
the `refresh_cache.py` "yesterday" windows stay UTC on purpose: they fire at
09:00 UTC / 05:00 ET, the *same* calendar day, so the evening rollover never
touches them.

**`st.cache_data` survives code-only deploys.** Table loads (`load()`,
`_load_li_max_duration()`) cache for `_CACHE_TTL_SECONDS` (**2h** since
2026-08-03 — was 6h → 1h on 2026-06-12 on the premise that Pro + Micro
compute made the egress cap and disk-IO budget moot; Supabase's
2026-08-03 "depleting its Disk IO Budget" warning disproved the IO half,
so the TTL went back up to 2h. (the Supabase-era disk-IO runbook was removed with Supabase), keyed on
function source — a push that doesn't change those functions
hot-reloads the script but keeps the old cached frames. So after fixing
data out-of-band (direct SQL against prod), the dashboard keeps
rendering stale frames until TTL expiry; clear via the app menu
(⋮ → Clear cache) or save Settings (which calls
`st.cache_data.clear()`). This bit us on 2026-06-10 after the DV
`line_item_id` backfill.

**`load()` column-projects the two big DV tables** (`_COL_PROJECT`, 2026-06-14).
`dv_attention` and `dv_ivt` carry many columns no view reads — 8 sibling
attention indices + 2 viewability-rate columns on Attention; the precomputed
`fraud_sivt_rate`/`givt_rate`/`ivt_rate` (the dashboard recomputes
impression-weighted from `monitored_ads`) + advertiser/eligible_impressions/
total_calls on IVT. `load()` selects only the consumed set (Attention:
`line_item_id, line_item_name, order_name, attention_index, date`; IVT: those
4 ids/date + `traffic_validity, monitored_ads`), cutting the cold-load wire
bytes **~56–60%** on the tables that dominate the Campaigns view's first paint
(measured 6.3→2.5 MB + 11→5.2 MB). **Gotcha:** if you add a consumer that
reads another DV column, add it to `_COL_PROJECT` or it won't be loaded — the
union must cover `_dv_attention_aggregates` / `_dv_ivt_aggregates` **and** the
publisher-wide drawer recompute. A projected SELECT that errors (column
renamed/dropped upstream) falls back to `SELECT *`, so the projection is a
pure optimization, never a hard dependency — but a silent always-fallback
means it stopped saving anything, so keep the names in sync.

**The campaigns view no longer loads the DV tables raw — it reads server-side
pre-aggregations** (`_load_dv_attention_agg` / `_load_dv_ivt_agg`, 2026-06-15).
The dashboard only needs per-(LI, date) / per-(order, date) / per-date Attention
means and per-(LI, date, validity) IVT `monitored_ads` sums, so those `GROUP BY`s
run **in Postgres** (like `_load_li_max_duration`) and the dashboard fetches the
reduced result (~42% fewer rows: dv_attention 24k→14k, dv_ivt 44k→25k, plus tiny
399-row / 7-row attention rollups) instead of the raw rows — and the ~7.7 MB raw
frames are no longer held. The grain is chosen so it *is* each `dl` aggregator's
first-level reduction, so feeding the pre-agg to the **unchanged**
`attention_current_and_prior` / `ivt_share_with_prior` / `*_daily_series_by_li`
is behaviour-identical to the raw rows (proven on prod: a real-order test through
the `dl` functions, 0 diffs, + 0/107 order-dates diverge). Two correctness rules:
**(1) Attention means don't compose**, so the per-order path (PMP column + KPI)
gets its **own** `GROUP BY order_name, date` query — *not* derived from the
per-LI grain, which would be a mean-of-means (exact only while creative counts
stay uniform, as they are today: 0/107). IVT `monitored_ads` **sums** compose, so
one `(LI, order, date, validity)` SUM frame serves every IVT path (per-LI,
per-order, sparkline, publisher KPI). **(2) each query's `WHERE` mirrors the
matching `dl` dropna** (e.g. `attention_index IS NOT NULL AND line_item_id IS NOT
NULL` for the per-LI grain). The `_COL_PROJECT` note above now only bites if a
raw DV `load()` is ever reintroduced — the main campaigns path doesn't call it.

## Subsystems with their own docs
- `docs/next_app.md` — **the dashboard is now FastAPI + React (`next/`)**,
  serving https://adops.azurewebsites.net since 2026-11-28 (every tab ported
  with parity checks; `adops-next` is the staging copy). `dashboard.py`
  (Streamlit) is no longer served — the Streamlit notes elsewhere in this file
  describe the retired app. In-memory tables
  refreshed from Postgres write counters, per-view data prepared once per
  refresh, ~25 ms per request. Each ported view must prove parity with the
  Streamlit one on prod data (`next/scripts/parity_*.py`). New dashboard work
  goes there, not into `dashboard.py`.
- **Automatic final reports + screenshot decks** (2026-11-28) —
  `campaign_reports.yml` → `scripts/campaign_reports_auto.py`, daily 07:30 ET
  (Logic App `la-sched-yield-campaign-reports`). **final**: every
  `Newsweek_Direct%` / `Newsweek_PG%` order (not the two test orders) whose GAM
  order `endDateTime` was yesterday gets the report + workbook. **deck**: every
  on-site line item (no Apple News / newsletter) that started in the last 3
  days gets a capture on an article picked by `capture_screenshots.py
  --article-url auto` (`find_page`: the vertical's section listing supplies
  candidates, each still gated on its own `cat`/`brandsafe` KVs) and the deck.
  Results go to Postgres **`campaign_reports`** (kind + order + line item
  unique, file as bytea, `status` ok/failed with a note); an `ok` row is never
  rebuilt unless `force`. The Tools tab lists them by end / start date with a
  date-range filter and a "build missing for these dates" button (dispatches the
  same workflow with `from`/`to`), so older campaigns can be backfilled. GAM is
  queried directly (the cache's `gam_campaigns` only holds lines ending since
  ~a month back). Human check still applies: look at a deck's shots before
  sending; the logo and the Docs report stay manual.
- **Tools tab** (`?view=tools`, `tools_tab.py`, 2026-11-28) — three jobs that
  used to live outside the dashboard, now behind the Newsweek login:
  **Name builder** (the SOP 1.3 14-field naming standard; logic is
  `dl.taxonomy_name`, tested — replaces typing names into the SharePoint
  Taxonomy Standard workbook), **Final report** (dispatches
  `final_campaign_report.yml`, returns the client `.xlsx`; see
  `docs/final_report.md`) and **Screenshots** (dispatches
  `pull_screenshots_source.yml` then `capture_screenshots.yml`, returns the
  `.pptx`; see `docs/screenshots_document.md`). Dispatch + artifact download go
  through `gh_actions.py` with app setting `GITHUB_DISPATCH_TOKEN`, a Key Vault
  reference to the scheduler's token (`docs/azure_dashboard.md`). The workflows
  are read-only against GAM; anyone who can sign in to the dashboard can start
  them. `st.tabs` renders all three tabs each rerun, so the run lists are
  cached 20s (`_recent_runs`) — keep it, or every keystroke in the name builder
  costs three GitHub calls. A fourth tab, **TAG IVT**, holds the monthly
  GA4 / DV numbers (`tag_ivt_months`, edited in a table) and serves the deck
  that `tag_ivt_monthly.yml` → `scripts/build_tag_ivt_deck.py` rebuilds on the
  4th of each month from `templates/tag_ivt_deck_template.pptx` (and emails
  adops@ about closed months still missing numbers; GA4 and DV have no API
  here). See `docs/tag_ivt_monitoring_report.md`.
- `docs/final_report.md` — **campaign final reports** (doc + client Excel
  workbook). The house format is the AppleTv Sky Program F3 report: fill
  `templates/final_report_template.xlsx` with `scripts/build_final_report_xlsx.py`
  from the `final_campaign_report.yml` artifact, and mirror the Sky doc's
  sections. Don't design a new layout. Display CTR target is 0.10% (Roger,
  2026-11-02). DV attention comes from the DV emails, because `dv_attention` only
  holds ~8 days. The client logo goes on a transparent background, top right of
  the Summary page.
- `docs/azure_scheduler.md` — **every timed job** (daily sweep, hourly GAM refresh,
  health check, seller-comms tracker/reports, apple-news reports) is started by
  an Azure Logic App per schedule (`la-sched-*`, `infra/scheduler/scheduler.json`)
  calling GitHub's workflow-dispatch API with a token from Key Vault
  `nw-adops-sched-kv`. Replaced cron-job.org 2026-11-27.
- `docs/azure_dashboard.md` — the dashboard on **Azure App Service** (URL, plan in East US 2
  because Central US has no App Service quota, Entra login, publish-profile deploys, rotation).
- `docs/azure_db_migration.md` — **moving the cache DB from Supabase to Azure
  Database for PostgreSQL** (handoff to Newsweek ownership, 2026-11). Switch is
  one `DATABASE_URL`; the one-off copy workflow was removed after the
  2026-11-27 cutover. **Supabase is gone (2026-11-28)**: its final export is
  `supabase/supabase_ltavpsikmmqmracvjtvk_2026-11-28.dump` in Azure storage
  account `nwadopsyieldarchive`, container `db-archive`.
- **Never add a plain `df.to_sql` to the sweep** — appends go through
  `refresh_cache._to_sql_append` (COPY). Multi-row INSERT batches bloated
  `pg_stat_statements` to 464 MB on the old Supabase DB (2026-10-21) and blew
  its disk-IO budget; COPY is one constant statement per table.
- `docs/confiant_blocklist.md` — **RETIRED 2026-11-27** (Roger: "Confiant jobs should be all
  canceled", ahead of his departure). The launchd jobs on Roger's laptop are unloaded and
  nothing else schedules them; the scripts stay as reference only — don't re-schedule
  them without an owner at Newsweek. Was: Confiant -> GAM Protection brand-safety
  pipeline. Two jobs that read/write the same `state.sqlite` (a third, the
  weekly email, is retired):
- `docs/tag_ivt_monitoring_report.md` — **monthly** refresh of the TAG CAF
  IVT Monitoring Report deck and its two workbooks (DV-GA pageview
  discrepancy, DV-GAM impressions + SIVT). Defines each workbook column by
  its GAM dimensions, metric and filters (not by saved report — Roger,
  2026-10-20), says where the DV / GA4 numbers come from, and fixes the
  quarter math (SIVT is impression-weighted, never averaged). The GAM columns
  have a scripted pull: `tag_ivt_gam_pull.yml` → `scripts/tag_ivt_gam_pull.py`
  queries those definitions via the API (Roger's saved `TAG:` UI reports are
  private to him, so the service account 404s on them by id). **The 2026 workbooks are the reference** (Roger, 2026-10-20): the script
  follows their conventions (video GAM total = Ad Exchange + PMP – PA + Ad
  server; Ad Exchange from the inventory-format split, **video always = In-stream
  video + In-stream video or audio**; discrepancy = `÷ pageviews`). It matches
  99 of 108 workbook cells; the 9 others are entry errors the doc lists
  (display Jan Ad Exchange, and video Ad Exchange/GAM total Jan + Jul–Sep
  missing the "or audio" format; all corrected 2026-10-21). Columns are referred to by name, never by letter.
  DV and GA4 numbers stay manual; DV's are read off the Inventory Quality UI
  tiles, no export. SIVT goal: under 1%. Reviewers: Michael (CTO) and Kelly Liu
  (SVP Yield & AdOps); it goes to Katrina Eddy at AAM; TAG's deadline is near year end, with
  AAM's review call in January (the runbook lists its evidence and questions). The `.pptx` walkthrough of this runbook is
  for people **without GitHub access**, so it covers the GAM UI path only.
    1. **Daily blocklist push** (`confiant_blocklist.py`, launchd 04:00 ET) —
       pulls Confiant API, pushes per-creative Security-flagged Google
       domains to GAM Protection 28044902 ("Everything") via Playwright.
       Post-run summary email goes to `revops@newsweek.com` via agentmail.
    2. ~~Weekly RevOps digest~~ **RETIRED** (Roger, 2026-11-24) — script and
       plist deleted. The installed launchd job on the Mac has to be removed
       by hand; commands in the doc.
    3. **HRAP seed + SSP forward**
       (`confiant_blocklist_seed_hraps.py` + `confiant_hrap_forward.py`,
       run manually when Confiant ships a periodic notice). HRAP list
       persisted at `data/confiant_hraps.json`; seeder pushes new entries
       to the same Protection in batches of 30; forwarder creates one
       Outlook draft per SSP partner via Microsoft Graph.
  The scripts auto-load `~/code/yield-dashboard/.env` via the same
  `_load_dotenv()` helper. **Plist EnvironmentVariables dict must NOT
  redeclare keys as empty `<string></string>`** — `os.environ.setdefault`
  treats them as "already set" and the script silently skips. The first
  ~10 daily blocklist runs lost their summary email to exactly that bug;
  see `docs/confiant_blocklist.md` for the full debrief.
- `docs/confiant_outreach.md` (lives next to it) — weekly per-SSP
  Confiant outreach emails. Microsoft Graph drafts via
  `confiant_outreach_drafts.py`. Subject `<SSP>//<Publisher> — N flagged
  creatives on <publisher>.com (past 7 days)`. CC always
  `revops@newsweek.com` (settings.json). Per-SSP enhancements:
  `ssp_publisher_ids` (surfaces our pub-id in the body); contacts accept
  RFC 5322 display names (`"Tristen Fabricant <tfabricant@zetaglobal.com>"`).
- `docs/article_sponsor_logo.md` — "Presented by <logo>" strip at the right
  of the article breadcrumb row, served from GAM through the out-of-page
  unit `oop1` (first paint; engineering ships the client-rendered container
  — replaced `oop2` 2026-06-11). Out-of-page CustomCreative (SafeFrame OFF
  — required for the parent-DOM injection) self-scopes to article pages,
  self-heals via a parent-document watcher, fires once-guarded agency
  pixels and an MRC viewability beacon, and keeps GAM Active View honest
  by gluing the carrier slot onto the strip (carrier-reposition). Live flight: Infiniti Newsmakers
  LI 7336465381. Setup script: `scripts/setup_article_sponsor_logo.py`
  (dry-run by default, lookup-first, `--apply` to create).
- `docs/gam_placement_injection.md` — the generalized technique behind the
  sponsor logo and the Apple FITO top banner: render any ad (incl. verbatim
  agency third-party tags) at an arbitrary article-DOM position with zero
  page changes. Carrier slot + priority-3 LI + SafeFrame-OFF wrapper
  creative that hides its slot, anchors on a DOM selector, and renders the
  payload in its own friendly iframe. Worked example:
  `scripts/setup_fito_top_banner.py` (970x250 between article title and
  video player). Covers the INACTIVE-until-order-reapproved, viewport/size
  eligibility, and ONE_OR_MORE roadblocking gotchas.
- `docs/insights_native_ad.md` — the **Insights** sponsored-content card as
  fixed-size banners (**970x250 / 728x90 / 300x250**). It is a GAM *native*
  creative (template `12412102` "Insights Premium Spotlight": TITLE / SUBTITLE
  / HASHTAG / IMAGE / LOGO / 2 tracking pixels), and its only native style
  (`989975`) is **fluid 1x1** on `homepage3` — so nothing could fill a standard
  slot. Three fixed-size styles on the same template now share **one markup +
  one stylesheet** (`docs/snippets/insights_native_style.{html,css}`); a native
  style renders in an iframe sized to the slot, so the creative's viewport *is*
  the creative size and plain **media queries** pick the layout exactly (no JS
  sizing). A native style is scoped to its creative template, so site-wide
  targeting only affects Insights creatives. Type/color/class names are lifted
  verbatim from `989975` so all four surfaces are one unit; the hero crops per
  size and the dek is 970-only, but the "Sponsored by <logo>" lockup and the
  "SPONSORED" tag run at **all three sizes** so disclosure never depends on the
  dek. Every size clamps its copy, so over-long TITLE/SUBTITLE fails as an
  ellipsis, not a broken box. **Measured spec: TITLE 100 chars / SUBTITLE 220 /
  HASHTAG 20** — 970x250 and 300x250 bind equally on the headline, the 728x90 is
  loosest (125), and the **dek renders only on the 970x250**, so the headline
  must stand alone at the other two. Every size carries a **READ MORE** CTA
  (bottom of the text column; on 728x90 it rides the meta row, absolute
  top-right, since 90px has no vertical room — which is why that size's caps are
  tighter). The card border is a firm warm rule + low shadow, because the live
  page wraps ads in its own cream ADVERTISING band that a faint hairline
  disappeared into. Limits track the type scale, so re-derive with
  `scripts/measure_insights_copy_limits.py` after any font-size/line-count
  change rather than trusting the doc's table. **The live styles are NOT the
  ones this repo created** — the `12412102` set is archived; what serves is
  `Native (WxH)` (ids **1014148 / 1014151 / 1014379**) on template **12552841**,
  gated `?nwdemocr=native`, running byte-identical copies of the repo's two
  files, so a CSS edit reaches production only via
  `setup_insights_native_styles.py --style-ids …` (or the
  `push_insights_native_style.yml` workflow).
  `scripts/preview_insights_native.py` renders a
  real creative's values at exact pixel size in headless Chromium and flags
  overflow before a flight ships, and `scripts/build_insights_test_pages.py`
  emits a self-contained test page (units in a mock article shell + isolated at
  1:1, each in an iframe sized to exactly its slot). Both **drop** the
  `3RDPARTYTRACKING1/2` pixels instead of substituting them — a QA render is
  not an impression. Setup: `scripts/setup_insights_native_styles.py`
  (dry-run by default, lookup-first, `--update` pushes CSS edits to live styles).
- `docs/prebid_viewability.md` — why some **Prebid wrapper bidders** read
  far below the site's Active View baseline (2026-09: smilewanted 40.4% and
  ogury 54.4% on banner, onetag 47.7% on video, vs 78.7%/86.5% for everyone
  else on the same slots). Covers the mix-vs-render split
  (`dl.viewability_mix_adjusted`, leave-one-out peer baselines — a bidder is
  never graded against its own bad impressions), the two diagnostics
  (`scripts/prebid_viewability_audit.py` for the GAM Active View cut by
  hb_bidder × unit × device × size, `scripts/prebid_render_forensics.py` for
  on-page DOM/GPT forensics on **article pages** — the homepage runs a
  different slot set and none of these bidders is configured on it), and the
  decision rules for when the Mobkoi iframe mirror actually applies (a
  breakout floors at ~0%, so 40–56% is a different animal). **Ogury,
  resolved:** on `dfp-ad-sticky` the GPT-served iframe is the slot's *only*
  iframe and is hidden at 0×0 `display:none` with nothing rendered in its
  place — an impression counted with no ad, which Active View reports
  non-viewable **correctly**. That is the opposite of Mobkoi (whose number
  was wrong because a real unit was measured in the wrong element), so
  **never mirror it** — a mirror there would manufacture viewability for an
  ad that was never shown. It is a delivery defect to raise with Ogury, and
  a reason to drop them from that slot meanwhile; their in-article renders
  are healthy and need nothing. **SmileWanted** is requested on every
  auction and never bids from a US datacenter IP (67/67 no-bid), so on-page
  forensics for it needs an EU/residential egress.
- `docs/video_click_tracking.md` — why **Innovid-tagged video reads 0
  clicks in GAM** (2026-09: zero across 4 advertisers / 184,686 impressions,
  while DCM 1.26% / Rubicon 0.61% / amazon 0.63% / adsrvr 0.18% click on
  the same `vid.newsweek` unit). GAM's served wrapper *does* carry a
  `<ClickTracking>` to `pubads.g.doubleclick.net` and the player fires the
  wrapper's other tracking events, and the creatives are plain MP4 linears
  (`apiFramework` omid only) — so it is neither "GAM can't count third-party
  VAST" nor VPAID swallowing the click. Don't grade an Innovid flight on GAM
  CTR. Diagnostic: `scripts/diagnose_video_clicks.py` /
  `.github/workflows/diagnose_video_clicks.yml`.
- `docs/betting_cpa.md` — Spinfinite betting/gambling CPA optimization
  (order 4068491190, IO1109). Covers the sub_id contract with Improvado,
  the macro-expansion learning (GAM doesn't expand `%`-prefixed macros in
  destinationUrl), the audience-segment picks, the test-LI batch plan,
  in-flight experiment state, and decision rules for the future engine.
  Companion scripts under `scripts/`: `betting_snapshot_source.py` (read-only
  diagnostic) and `betting_test_lis_batch.py` (the dry-run-by-default batch
  that creates the test LIs + creatives + LICAs and reduces the control goal).
- `docs/screenshots_document.md` — proof-of-placement Screenshots
  Documents for any Direct campaign. Dispatch
  `pull_screenshots_source.yml` with a GAM order id; it returns the raw
  facts as JSON **and** the doc body as markdown (lead, campaign table,
  per-size capture checklist, live blockers), all derived from the pull
  rather than a fixed template. Campaign-agnostic — an order id OR a line
  item id in (a line item resolves its own order), doc out. Capture is
  `capture_screenshots.yml` → `scripts/capture_screenshots.py`: desktop +
  mobile, per creative, and it **only shoots a creative on a viewport its
  width fits** — a 970x250 on a 390px mobile slot serves a Newsweek house
  ad instead of the client's creative (seen for real 2026-09-21). It hides
  the Ketch consent overlay rather than clicking it (hiding is not
  consenting). **In-context shots only — no close-up crops in the deck** (Roger,
  2026-09-23; the `_crop` file is kept only as a legibility check), each shot
  in its `_framed` iPhone / MacBook Pro copy (`scripts/frame_device_shot.py`).
  The client deck is cover → summary → one slide per framed shot → a seller
  slide, **one deck per advertiser**, **always delivered as a `.pptx`**
  (`scripts/build_screenshots_deck.py`). The end-to-end checklist (order id →
  `.pptx`) is the runbook's first section, with an example spec in
  `docs/snippets/screenshots_deck_spec.example.json`.
  `preview_mobkoi_dom.yml` stays a Mobkoi DOM-forensics tool
  and is mobile-only — don't use it for deliverables.
  **The page a shot is taken on has to clear two tests**, both enforced in
  code before anything is shot: in the client's industry (vertical = token
  2 of the order name → a `cat`/`sitecat` slug) AND brand safe. The
  brand-safety flag is **`brandsafe`** (`y` passes, `n` fails) with
  **`adexclusion`** a label list, not a verdict: only a label containing
  `brand_safety` (e.g. `generic_brand_safety`) fails the page; others such
  as `nopassfq` (DoubleVerify flagging the headless runner) are logged and
  don't block (#384) — verified live 2026-09-21/22; `ABS`/`CBS`/`BSC` and Proximic
  `vnd_prx_segments` are opaque segment-id lists, NOT a pass/fail.
  On-topic-but-grim (malpractice, outbreak, death) is the classic trap,
  and **the section listing lies** — an article under /health read
  `cat=nwus-family_parenting`, so only the page's own KV counts. A
  run-of-site line says outright that the page is a presentation choice,
  not contextual targeting that was bought.

## Comscore CCR setup forms
Comscore (Kristie Chesebro) needs a **CCR setup form** for every Direct
campaign carrying Comscore tags, and chases any campaign ID whose tag activity
starts before its form arrives (4 times Aug–Sep 2026). Dispatch
`build_ccr_form.yml` with the order id(s) — commas make one combined form,
spaces make one form per order; it runs `scripts/build_ccr_form.py`
(read-only against GAM) to fill `templates/comscore_ccr_template.xlsx` and
uploads the form as the `ccr-form` artifact — review, then attach. Filled:
campaign name (order name, ≤150 chars), flight, "End of campaign report"
period(s) (≤92 days each), advertiser/brand/product/category from name tokens
7/7/8/2 (overridable — the tokens are shorthand like `AppleTv-Slow-Horses-S6`),
**Category is always the order name's vertical (token 2)** (Roger, 2026-09-25) —
don't derive it from the creative or from past forms for the same advertiser.
**Advertiser / brand / product follow the creative, not the order name** when
they disagree: the run prints each included LI's creatives and the landing
pages found in their tags (`landing_pages`, fetched one script level deep), so
check them before sending. Order 4203010941 was named `AppleTv-Sky-Program`
but its creative landed on apple.com/iphone-18-pro, so it went out as
Apple / iPhone / iPhone 18 Pro via the workflow's override inputs.
**Email subject** for sending the form (Roger, 2026-09-25):
`ComScore//Newsweek - CCR Form New Campaign - <campaign name on the form>`, e.g.
`ComScore//Newsweek - CCR Form New Campaign - Newsweek_PG_Tech_ADX_DV360_Omnicom_OMD_AppleTv-Sky-Program_FY26-Flight3_US_Interstitial_$16_Team-USA_ILee`.
The subject always carries the **same** campaign name as the form. When the
advertiser is corrected from the creative, correct that name too with the
workflow's `campaign_name` input (4203010941 went out as
`…_Omnicom_OMD_Apple-Sky-Program_FY26-Flight3_…`, not `AppleTv-…`).
The run prints the subject (`email_subject`).
**Every CCR form is delivered with its Comscore email** (Roger, 2026-09-25):
To (Kristie Chesebro), the subject above, a short body (campaign name, campaign
ID + ad server, flight, KPIs) and the attachment's filename — never the
spreadsheet alone.
**Browser version: the "Comscore CCR Builder" artifact**
(https://claude.ai/artifact/FDYM3mFkGrJNpyLVifFiWE, 2026-09-25). Input is just
the order name or ID; it reads `gam_campaigns` through the viewer's Supabase
connector, fills the same template in the browser (JSZip cell edits, so logos
and validations survive — ExcelJS crashes on this template's drawings), and
shows the email elements with copy buttons. Same rules as the script. Two
limits: a new order only appears after the next daily refresh (a by-hand entry
covers that), and it can't read creatives, so the creative check stays a
manual step there.
KPIs (CTR or VCR + Viewability), campaign ID + ad server. **The Media Details
Digital/CTV partner impression breakdown is left blank** (Roger, 2026-09-23).
**Apple News
and newsletter lines are excluded** (not Comscore-tagged, Kael 2026-08-28), as
are canceled/archived ones. **The template must carry no hidden sheets except "Data
Validation"** — the original had a hidden "Q4 2024 - $128k" Verizon media plan
(another client's pricing) that went to Comscore with every form; it was
removed, the script refuses to write if one reappears, and a test pins it.
Keep Pillow installed wherever the script runs, or openpyxl silently drops the
Comscore logos.

**Checking a Comscore CCR invoice against GAM**: transcribe the invoice into
`scripts/invoices/<invoice#>.json` and run `reconcile_comscore_invoice.yml`
(push to the branch or dispatch). It compares Comscore's billed impressions per
campaign ID (= GAM order id; the pixel's `c3=%ebuy!` macro) with GAM
`AD_SERVER_IMPRESSIONS` for the month, both on all lines and excluding the
Apple News / newsletter lines Comscore doesn't tag; the tagged figure is the
fair comparison. **Match on the ID, not the campaign name**: on CINV-CUS-143077
(Aug 2026) Comscore's names for two IDs belonged to other campaigns.
`scripts/probe_order_delivery.py` shows an order's flight and monthly delivery
when an ID bills for a month GAM shows nothing.

## Creating a Direct order from a signed IO
`scripts/setup_io_order.py` + one spec per IO under `scripts/orders/<IO#>.json`
(first used for **SO01190**, OMD / Apple TV+ "Way of the Warrior Kid", 2026-09-23
→ order **4204198540**, LIs 7437342360 Pre-Avail / 7440393028 Avail). Transcribe
the PDF into the spec — the script checks `qty × CPM == amount` per line before
touching GAM — then run `.github/workflows/setup_io_order.yml` (repo GAM secrets;
no session has local creds). **A push to the branch is always a dry run**; to
write, flip `APPLY_ON_PUSH` to `"true"` in its own commit, read the run, then flip
it back in the next commit. The script is lookup-first (never duplicates an order
or LI) and corrects a still-DRAFT LI's type/priority/goal in place; it refuses to
retype a non-DRAFT line. Rules learned on SO01190:
- **The IO drives line type and goal.** A CPM buy with a quantity is **STANDARD,
  priority 8** (Roger, 2026-09-23), with a **LIFETIME impression goal = the IO
  qty**. Targeting, placeholders and roadblocking are cloned from a *template* LI
  of a prior flight of the same product — but **not** its line type. The first
  SO01190 apply copied the Cape Fear template's **SPONSORSHIP p4, 100% daily**
  setup, which drops the IO quantity entirely (GAM rejects a LIFETIME goal on
  Sponsorship); Roger caught it and it was corrected. Mirroring a template's type
  is now opt-in only (`"line_item_type": "TEMPLATE"`) — ask before using it.
- **Apple TV+ / OMD** runs under advertiser **`[nw] Omnicom` (5744377675)**, no
  agency company, salesperson "Newsweek - Sales - Ivy Lee" (255224230). Template:
  Cape Fear SO01090 paid line **7330684240** — ad unit 23295929518 + descendants,
  3 custom KVs, **2x1 PIXEL** placeholder (the custom interstitial), BROWSER,
  ONLY_ONE roadblocking. Prefer the paid template line over its $0 "AV" sibling.
- **Names mirror the advertiser's own precedent**:
  `Newsweek_Direct_Tech_NA_NA_Omnicom_OMD_AppleTv_'<Title>'-FY27-Q1_Display-<Pre-Avail|Avail>_US_Interstitial_<SO#>_Team-USA_ILee`
  (order name uses plain `Display` in that slot). Format sits at token 11 here, not
  10 — `derive_format` still finds "Interstitial" by keyword.
- **PO field = the SO number** (as on SO01090); the client's PO goes in the order
  notes along with the IO campaign string and totals.
- New LIs land **DRAFT, no creatives**; the service account can't approve, so
  creatives + order approval happen in the GAM UI.

## GAM facts (network 22541732127)
- **`ad_server_cpm_and_cpc_revenue` is NET of a ~10% Google fee on AdX
  programmatic deals (Preferred Deal + Programmatic Guaranteed), not gross.**
  Every PD/PG line's realized eCPM is exactly **0.90× the booked CPM** —
  verified network-wide 2026-06-22 (123 `PREFERRED_DEAL` + 24 AdX-`STANDARD`/PG
  lines all at 0.90; the Luckyland/Chumba `$6` PG deals report `$5.40`). The
  metric maps from GAM's `AD_SERVER_GROSS_REVENUE`, but for AdX-transacted
  demand Google's rev-share is already removed, so the stored figure
  (`gam_campaigns.lifetime_revenue` / `revenue_*d`, and `gam_pmp_deals`) is
  effectively **net**. **Direct sold at rate card (`PRICE_PRIORITY` and Direct
  `STANDARD`) reports `1.00×` — already gross** (2,189 + 12 lines at 1.00). To
  report **gross** booked revenue for PD/PG (Roger's ask 2026-06-22), use
  `revenue ÷ 0.90` = delivered impressions × booked CPM (the `$<floor>`/rate
  token). The dashboard's Direct + PMP revenue columns currently surface the
  **net** figure.
- **Line-item `start_time`/`end_time` are instants in the network tz
  (America/New_York), not UTC.** GAM ends a line at 23:59 ET on the flight's
  last day, so `end_time` for a 6/30 flight is `2026-07-01T03:59Z` — reading the
  date in UTC rolls it to 7/1 (and the date-derived Completed/Delivering status
  lags a day). `gam_client._ts_to_date` converts to `_GAM_TZ` before `.date()`;
  keep any new timestamp→date conversion on that path. (Starts are 00:00 ET, same
  UTC day, so only ends rolled; PMP/proposal dates use the SOAP `_soap_date_to_iso`
  path, which reads y/m/d directly and was never affected.)
- The network has exactly **two yield groups**: `display` (id 680328) and
  `video` (id 680331). Both are **100% Open Bidding** — every ad source has
  `yieldIntegrationType: OPEN_BIDDING`. There is no Mediation traffic, so any
  per-buyer `YIELD_GROUP_*` reporting filtered to these groups is OB-only by
  construction.
- `YIELD_GROUP_CALLOUTS` is what the GAM UI calls "Ad requests" for a yield
  partner. Bid funnel goes: `YIELD_GROUP_CALLOUTS` → `YIELD_GROUP_BIDS` →
  `YIELD_GROUP_AUCTIONS_WON` → `YIELD_GROUP_IMPRESSIONS`.
- `HEADER_BIDDER_INTEGRATION_TYPE_NAME` is **incompatible with every
  `YIELD_GROUP_*` metric** in the v1 REST reporting API — adding it returns
  `REPORT_ERROR_CONSTRAINTS_INCOMPATIBILITY`. To distinguish OB from
  Mediation you have to inspect yield-group definitions via the SOAP
  `YieldGroupService` (not REST). In `v202605` the entity fields are
  `yieldGroupId` / `yieldGroupName` — not `id` / `name`.
- The service account **cannot create ad units** (`PERMISSION_DENIED` on
  `InventoryService.createAdUnits`) but can create native styles, line
  items, creatives, and LICAs. Out-of-page units forecast ~no inventory,
  so LIs targeting them need both `skipInventoryCheck` AND `allowOverbook`
  at create. Native-style macros are `[%Var%]` — bare `[Var]` is not
  substituted.
- **Third-party creatives must declare their ad technology** (GAM UI:
  "Ad technology providers"; API: `thirdPartyDataDeclaration` =
  `{declarationType: DECLARED, thirdPartyCompanyIds: [...]}`). The ids are
  Google's global ATP list, not network Companies, so `CompanyService` can't
  resolve them — look ids up in Google's dictionary
  (`https://storage.googleapis.com/adx-rtb-dictionaries/providers.csv`):
  **209 = "Innovid"** (Flashtalking's parent; its entry covers
  `servedby.flashtalking.com` / `cdn.flashtalking.com`), **62 = comScore**. `scripts/setup_demo_creative.py`
  copies the template creative's declaration and refuses to create an
  undeclared tag (Roger, 2026-09-23 — the first Matchbox demo creative shipped
  without one). Gated demos: `scripts/setup_demo_creative.py` clones a demo LI
  on Newsweek_Test-2 and attaches a tag behind `?nwdemocr=<value>` — **the
  value is always the tag sheet's `Placement_ID`** (Roger, 2026-09-23; the
  script refuses any other value);
  `scripts/inspect_line_item.py` dumps any LI's full setup + creative tags.
- **Interstitial creatives on production orders always carry the
  `interstitial` creative label** (Roger, 2026-09-23). `scripts/attach_tag_to_order.py`
  (traffics a declared tag onto a real order's LIs) adds it automatically when
  the order/LI name says Interstitial or the LI targets the `interstitial` ad
  unit, and labels an already-existing creative it reuses.
- **Every interstitial campaign carries the Comscore pixel** (Roger,
  2026-09-23) — `scripts/orders/pixels/comscore_interstitial.txt`, kept
  verbatim (c2=6972086; its `%e…!` / `%%…%%` macros are GAM's). It goes on
  the creative as a **third-party impression tracker**
  (`thirdPartyImpressionTrackingUrls`), never spliced into the agency tag;
  `attach_tag_to_order.py` adds it with the Interstitial label. **Adding the
  pixel means declaring Comscore (ATP 62)** alongside the tag's vendor —
  every vendor that fires on the creative is declared.
- **Out-of-page slots need "Out of page"-size creatives, not 1x1** — a
  plain 1x1 CustomCreative created via API will not serve an OOP slot.
  LI placeholder: `creativeSizeType: INTERSTITIAL`; create the creative
  itself from the LI in the UI (size "Out of page"). The site's `?nwdemocr=`
  URL param sets a same-named GPT key-value for demo-gating test campaigns.
- One-off Actions-driven GAM pulls: `.github/workflows/pull_index_ob_requests.yml`
  is a template — it uses `secrets.GAM_SERVICE_ACCOUNT_JSON` /
  `secrets.GAM_NETWORK_ID` and posts the script's stdout as a PR comment.
  Copy it when you need to run a one-off pull from a cloud session that
  doesn't have GAM creds locally.
- **Avails / inventory-opportunity pulls** (`scripts/gam_intl_avails.py`,
  `.github/workflows/gam_intl_avails.yml`). An avail has to count inventory
  we did *not* fill, so the pull needs `UNFILLED_IMPRESSIONS` — and GAM
  rejects that metric alongside `INVENTORY_FORMAT_NAME`,
  `LINE_ITEM_ENVIRONMENT_TYPE_NAME` and `AD_REQUEST_SIZES` with
  `REPORT_ERROR_CONSTRAINTS_INCOMPATIBILITY`. It **is** compatible with
  `AD_UNIT_NAME_TOP_LEVEL` and `REQUESTED_AD_SIZES`, which is how the
  format/size split is done instead. Three facts that follow:
  - **The top-level ad unit is the format split.** `newsweek` is the site
    display book, `vid.newsweek` is 100% of video ("In-stream video" /
    "In-stream video or audio"); every other unit is 100% "Banner".
    `applenews.newsweek`, `newsletter.newsweek` and `Default` are separate
    top-level units and are *not* part of the site book — note that
    `AD_UNIT_NAME` is the **leaf** name, so filtering it to `newsweek` gets
    you the bare parent (~173 impr/mo), not the site. Use
    `AD_UNIT_NAME_TOP_LEVEL`.
  - **`REQUESTED_AD_SIZES` is a size *set* per request**, not one size per
    row ("1x1, 300x250", "300x50, 320x50"). So per-size avails **overlap and
    must never be summed** — an opportunity eligible for both 300x250 and
    970x250 is counted under each. The script emits a de-duplicated
    "eligible for at least one" column for when one number is needed.
  - **`AD_REQUESTS` > impressions + unfilled.** Requests that dropped out
    before an ad could be returned are counted in the first and neither of
    the others, so `avails = impressions + unfilled` is the defensible
    sellable pool and ad requests is the upper bound. On 2026 Q3 non-US
    traffic the gap runs ~4-7%.
  - `MONTH_YEAR` comes back as an int code = `(year - 1900) * 12 +
    (month - 1)` (1519 = 2026-08); the script asserts the decode against the
    requested window rather than trusting it.
- **Forecasting a month that hasn't happened** is a different API:
  `scripts/gam_avails_forecast.py` (SOAP `ForecastService` v202605). The REST
  v1 surface has **no forecast service at all**, so this is the one path that
  still needs the legacy `googleads` library; the historical pull stays REST.
  `getAvailabilityForecast` returns **`matchedUnits`** (gross pool matching the
  targeting) and **`availableUnits`** (what is still unreserved after other
  line items) — quote *available*. Gotchas:
  - A **VIDEO_PLAYER line item needs three fields set together** or the call
    fails: `environmentType=VIDEO_PLAYER`, `targeting.requestPlatformTargeting`
    (else `NotNullError.NULL @ targeting.requestPlatformTargeting`), and
    `videoMaxDuration` (else `INVALID_MAX_VIDEO_CREATIVE_DURATION`,
    trigger `'0'`). The fault message names **`maxVideoCreativeDuration`**, but
    that field **does not exist** in the v202605 WSDL — zeep rejects it as an
    unknown key. The real field is `videoMaxDuration`. Don't chase the name in
    the error.
  - **One line item with several creative placeholders forecasts the UNION**
    of those sizes — which is exactly the de-duplicated "eligible for at least
    one of the four" figure, in a single call. Per-size calls still overlap.
  - **`ForecastingError.EXCEEDED_QUOTA` is the throttle**, and it is easy to
    burn: ~1400 calls at 5 workers tripped it. Retry on that exact string
    (not "QuotaExceeded", which never matches), keep workers ≤3, and treat a
    dropped call as **missing, never zero** — a failed cut rendered as 0
    reads as "no inventory in France", which is a very different claim. The
    script keeps gaps as NaN, reports the count, and takes `--resume-from` to
    fill them on a second pass.
  - Countries join to `Geo_Target` by **ISO country code, not name** — the
    reporting API and Geo_Target disagree on wording ("The Netherlands" vs
    "Netherlands", "Türkiye", "Czechia").
  - Sanity-check any forecast against the trailing-28d run-rate before
    quoting it. On 2026-09, GAM's Oct forecast came in at 82% of run-rate for
    display and 77% for video, against a 0.88× Sep→Oct seasonal factor
    observed in 2025 — i.e. GAM is modestly conservative, which is the
    expected shape and a signal the call was built right.
- **Active View reads ~0% viewable on any creative that renders in the
  parent DOM instead of the GPT slot iframe** — Mobkoi interscroller/
  uniscroller, the `addImageToHomepage`-style takeover customs, the Kia
  Homepage-Insight template. AV measures the iframe the tag hides (100%
  measurable / ~0% viewable) and DV instruments the same element, so
  `dv_attention` agrees and is equally meaningless there. The tell it's an
  artifact: healthy CTR, even more clicks than "viewable" impressions.
  In-frame renders measure organically on the same slots (ClipCentric
  Center Stage takeovers 58–67%, fluid native template 61.6%, site display
  baseline 75.4%) — **rendering in the measured iframe is the only way to
  move AV; there is no declare-viewable macro/API.** `%%VIEW_URL_UNESC%%`
  counts *impressions* for out-of-page creatives (delayed impression
  counting), NOT viewability — tested live 2026-06-11/12 (in-view watcher
  pinging it on LI 7310815861 creative 138562143597): viewable% unchanged,
  null result. GAM-report-native proxy if ever needed: in-view watcher →
  $0 tracking-LI pixel (watcher must live in the parent document — the
  breakout destroys the iframe realm and its observers/timers — and use
  AV's 30% threshold for elements >242,500 px²). Publisher-side fix that
  **works, proven in production 2026-06-12**: Mobkoi *hides* the GPT iframe
  (display:none, not detached) and its unit's box == the slot div, so an
  **iframe mirror** (absolute transparent fill of the slot div, applied via
  `apply_mobkoi_iframe_mirror.py` after the breakout signature) makes AV
  score real geometry — `docs/snippets/mobkoi_iframe_mirror_creative.html`.
  Live on all three Mobkoi LIs, first full mirrored day read **34–57%
  viewable vs ~0.4%** the prior month; same-LI A/B (retired control
  creative vs mirror) = 0.51% → 56.81%, ~100% measurable. Mirror ONLY the
  iframe, never the GPT container (it props the well height; absolutizing
  it collapses the well to 0). Mobkoi creatives are Celtra-built with
  advertiser-side DV `sid=mobkoi`.
  On-site preview + DOM forensics for any creative: dispatch
  `preview_mobkoi_dom.yml` (SOAP `getPreviewUrl` + headless Chromium;
  screenshots in artifacts). Debrief: `docs/mobkoi_viewability.md`.
  Per-LI AV pulls: dispatch `diagnose_mobkoi_viewability.yml` with any
  `line_item_ids`. Never set vCPM goals on breakout formats. **Wrapper
  demand is a separate question** — a Prebid bidder reading 40–56% is not
  a breakout (those floor at ~0%); see `docs/prebid_viewability.md`.

## MCP servers
Project-scoped servers live in the checked-in `.mcp.json`, so anyone opening
this repo in Claude Code is offered the same set (Claude Code prompts once to
approve project servers; approval is per-user, stored outside the repo).

| Server | Transport | URL | Auth |
|---|---|---|---|
| `beehiiv` | http | `https://mcp.beehiiv.com/mcp` | OAuth in the browser on first use |

It is a **remote HTTP server with browser OAuth** — no API key goes in the
repo or in `.env`, and neither can be authorized from a headless/cloud session
(Claude Code on the web, Actions). Authorize them once from an interactive
local `claude` session (`/mcp`, pick the server, approve in the browser); the
token is stored in your local Claude Code config, never here. Until then their
tools are simply unavailable and any work that needs them has to run locally.

Equivalent one-off CLI add (writes to *your* config, not the repo — prefer
editing `.mcp.json` so the whole team gets it):
`claude mcp add --transport http beehiiv https://mcp.beehiiv.com/mcp`

## Things to never commit
- `.env`, `*.db`, `*.csv`, `.streamlit/secrets.toml` (already in `.gitignore`).
- Magnite / GAM / Pubmatic credentials.
