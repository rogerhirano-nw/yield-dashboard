# Pipeline rules — DV joins, retention, Magnite one-day pulls

> Moved verbatim from CLAUDE.md on 2026-11-28 (CLAUDE.md is now a short index). Code: `refresh_cache.py`, `dashboard_logic.py`.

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
`_magnite_append_days` logs a WARNING naming the gap so the daily health email
carries it ("Notes from the refresh"). **Never re-widen a Magnite pull** (no `last_N` preset, no
multi-day start/end); `refresh_one_report` raises if a config sets one, and
`tests/test_magnite_one_day.py` pins every call to one day.
`scripts/seed_pmp_last_bid_date.py` refuses Magnite unless `--days=1`.

For one-off DV backfills (manually downloaded Pinnacle CSV), use `scripts/seed_dv_attention.py /path/to/file.csv`.

For first-deploy seeding of `pmp_last_bid_date` with 90 days of history, use `scripts/seed_pmp_last_bid_date.py` (default `--days=90`, `--sources=pubmatic,gam` — Magnite only with `--days=1`, see above). Safe to re-run — upsert never regresses `last_bid_date`. Supports `--dry-run` to preview without writing.
