# TTD scheduled reports — Chumba (and the retired Luckyland)

> Moved verbatim from CLAUDE.md on 2026-11-28 (CLAUDE.md is now a short index). Pipeline: `ttd_client.py`, `refresh_cache._refresh_ttd_campaign`.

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
