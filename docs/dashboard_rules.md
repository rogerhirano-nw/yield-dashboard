# Dashboard rules — formats, names, floors, landing risk

> Moved verbatim from CLAUDE.md on 2026-11-28 (CLAUDE.md is now a short index). Decisions live in `dashboard_logic.py` (tested in `tests/test_dashboard_logic.py`); the app is `next/`. Mentions of `dashboard.py` / Streamlit describe the removed app — the rule itself still holds.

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
