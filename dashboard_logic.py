"""Pure decision logic for the dashboard (next/api renders, this module decides).

Originally extracted from the Streamlit dashboard.py (removed 2026-11-28, tag
`streamlit-final`) so the rules that classify formats and color cells are
unit-testable. The extraction exists because two silent bugs
lived in this exact logic while it was inline in the 7k-line app script,
and no test *could* catch them there: the DV ".0" join keys (#151) and the
"Video Preroll >30s" recategorization running before ad_format existed
(#156 — every long-form video line graded under the plain Video
benchmarks).

Division of labor: next/api and next/web own rendering and shaping; this
module owns decisions (what format a line is, what thresholds apply, which
band a value falls in). When the app grows a new decision, put it here with a
test, not inline.
"""

from __future__ import annotations

import math
import re
from datetime import date, timedelta
from functools import lru_cache

import pandas as pd

# Long-form video gets its own benchmark band: longer spots complete less,
# so grading a 60s film against 15s-preroll VCR targets just paints the
# table red. See benchmarks_by_format in the dashboard settings.
LONG_PREROLL_FORMAT = "Video Preroll >30s"
LONG_PREROLL_MIN_SECONDS = 30.0


def bump_video_format(fmt, max_duration_seconds):
    """Benchmark BAND for a line item: video whose longest creative runs
    longer than 30s grades as "Video Preroll >30s"; everything else keeps
    its format. The band only feeds threshold lookups (_bench_format) —
    the Format filter shows plain "Video". Unknown/NaN durations stay
    unchanged — the manual long_preroll_lines rules exist for those
    (3rd-party tags hide duration).
    """
    if not isinstance(fmt, str) or "video" not in fmt.lower():
        return fmt
    try:
        dur = float(max_duration_seconds)
    except (TypeError, ValueError):
        return fmt
    if math.isnan(dur):
        return fmt
    return LONG_PREROLL_FORMAT if dur > LONG_PREROLL_MIN_SECONDS else fmt


def matches_long_preroll(row, rules) -> bool:
    """True when a user-curated long_preroll_lines rule matches this row.

    `row` is any mapping with line_item_id / order_name / line_item_name
    (a pandas Series works). Rules: {match_field, match_value} where
    line_item_id matches exactly and the *_name fields match as
    case-insensitive substrings (order_name tolerates a trailing * or %).
    Malformed rules are skipped, never raised on — settings are user input.
    """
    for rule in rules or []:
        if not isinstance(rule, dict):
            continue
        field = (rule.get("match_field") or "").strip()
        val = (rule.get("match_value") or "").strip()
        if not field or not val:
            continue
        if field == "line_item_id":
            if str(row.get("line_item_id") or "") == val:
                return True
        elif field == "order_name":
            cell = str(row.get("order_name") or "").lower()
            needle = val.lower().rstrip("*").rstrip("%")
            if needle and needle in cell:
                return True
        elif field == "line_item_name":
            cell = str(row.get("line_item_name") or "").lower()
            if val.lower() in cell:
                return True
    return False


def bench_target(bench_cfg, fmt, key, fallback_key=None, fallback=None):
    """The green floor for `key` (e.g. 'vcr_pct') for this format: the
    format's own configured value, else `fallback_key`'s, else the literal
    `fallback` (None = metric not benchmarked for this format)."""
    if isinstance(fmt, str) and fmt in bench_cfg:
        v = bench_cfg[fmt].get(key)
        if v is not None:
            return float(v)
    if fallback_key and fallback_key in bench_cfg:
        v = bench_cfg[fallback_key].get(key)
        if v is not None:
            return float(v)
    return float(fallback) if fallback is not None else None


def bench_red_cut(bench_cfg, fmt, key, target, fallback_key=None):
    """The red ceiling for `key` (e.g. 'vcr'): the format's configured
    `<key>_red_below`, else `fallback_key`'s, else `target * 0.85` (the
    original implicit band). None when there's no target at all."""
    red_key = f"{key}_red_below"
    if isinstance(fmt, str) and fmt in bench_cfg:
        v = bench_cfg[fmt].get(red_key)
        if v is not None:
            return float(v)
    if fallback_key and fallback_key in bench_cfg:
        v = bench_cfg[fallback_key].get(red_key)
        if v is not None:
            return float(v)
    return target * 0.85 if target else None


def band(value, target, red_cut) -> str:
    """'red' | 'amber' | 'green' for a metric value: below the red ceiling
    is red, below the green floor is amber, at-or-above the floor is green.
    Boundary semantics match the cell renderers: value == red_cut is amber,
    value == target is green."""
    if red_cut is not None and value < red_cut:
        return "red"
    if target is not None and value < target:
        return "amber"
    return "green"


def attention_band(idx) -> str:
    """Band for the DV Attention Index (100 = DV's industry median):
    red < 85 (15%+ below median), amber 85-100, green ≥ 100."""
    v = float(idx)
    if v < 85:
        return "red"
    return "amber" if v < 100 else "green"


def ivt_band(pct) -> str:
    """Band for an impression-weighted IVT% (industry thresholds):
    green < 1, amber 1-3, red ≥ 3. Boundary semantics: exactly 1 is
    amber, exactly 3 is red — rising fraud rounds against us."""
    v = float(pct)
    if v >= 3:
        return "red"
    return "amber" if v >= 1 else "green"


def idle_band(days) -> str:
    """Band for a stale-deal idle age (days with no bid response): red ≥ 180
    (6+ months gone), amber 90-179 (the staleness floor), "" below 90 (not
    stale). Drives the colored 'days idle' pill in the stale-deals list."""
    v = float(days)
    if v >= 180:
        return "red"
    return "amber" if v >= 90 else ""


def inactivity_band(days) -> str:
    """3-step severity for a **No-delivery** deal's days-inactive (set up but
    never winning impressions): ``"crit"`` > 180d (long dead), ``"warn"``
    30-180d, ``"muted"`` < 30d (recently set up). Distinct from `idle_band`
    (stale-deals, 90/180 cutoffs) — a deal that is *enabled but never
    delivering* is notable sooner, so the most-stale dead deals stand out
    instead of all reading one red. Non-numeric → ``"muted"``."""
    try:
        v = float(days)
    except (TypeError, ValueError):
        return "muted"
    if v > 180:
        return "crit"
    if v >= 30:
        return "warn"
    return "muted"


# ── DV / IVT aggregation ───────────────────────────────────────────────


def choose_join_col(df, id_col: str = "line_item_id",
                    name_col: str = "line_item_name") -> str:
    """Prefer the numeric-ID join column (immune to line-item renames)
    when the frame carries any non-null IDs; fall back to the name
    column. This is the dashboard side of the #151 join — the IDs only
    work because the DV parsers normalize them to integer strings."""
    if id_col in df.columns and df[id_col].notna().any():
        return id_col
    return name_col


def merge_lookups(primary: dict, secondary: dict) -> dict:
    """Overlay `primary` on `secondary` — primary wins on key collision.

    Used to give the PMP DV lookups a fallback key: order_name is the
    canonical PMP join (primary), but some deals are trafficked with the
    abbreviated word in `programmatic_deal_name` (the dashboard's "Deal"
    key) while DV's Order column carries the long form — e.g.
    "..._Tech_..._Video_$14" vs "..._Technology_..._Video_$14"
    (2026-06-15). DV's Line Item column mirrors the abbreviated spelling,
    so a line_item_name-keyed lookup (secondary) closes the gap. Verified
    on prod: 0 collisions between PMP-style line_item_name keys and the
    order lookup, so the fallback never overrides a real order match."""
    if not secondary:
        return dict(primary)
    merged = dict(secondary)
    merged.update(primary)
    return merged


def _is_last_date(frame) -> "pd.Series":
    """Bool mask over a (line, date)-indexed, sorted frame/series: True on
    each line's latest date — what the old loops dropped with ``iloc[:-1]``."""
    idx = frame.index
    dates = pd.Series(idx.get_level_values(1), index=idx)
    last = dates.groupby(level=0).transform("max")
    return (dates == last).to_numpy()


def _tail_lists(series, n: int) -> dict:
    """{str(line): last n values, oldest first} from a sorted (line, date) series."""
    if series.empty:
        return {}
    t = series.groupby(level=0).tail(n)
    return {str(k): [float(v) for v in g.tolist()] for k, g in t.groupby(level=0)}


def attention_current_and_prior(dv_df, group_col: str) -> tuple[dict, dict]:
    """Per-group Attention Index lookups: (current = mean of per-date
    means over the whole window, prior = same excluding the latest date —
    powers the per-row Δ annotation). Multiple DV rows per (line, date)
    exist when DV measured several creatives on the line; averaging per
    date first keeps heavy-creative days from dominating the mean."""
    if group_col not in dv_df.columns:
        return {}, {}
    sub = dv_df.dropna(subset=[group_col, "attention_index", "date"])
    if sub.empty:
        return {}, {}
    daily = (sub.groupby([group_col, "date"])["attention_index"]
                .mean().sort_index())
    # Vectorized (was a per-line Python loop — ~1 s per call on prod DV data;
    # behaviour-identical, proven on prod 2026-11-28): prior = mean of each
    # line's dates except its latest.
    cur = {k: float(v) for k, v in daily.groupby(level=0).mean().items()}
    prior = {k: float(v) for k, v in daily[~_is_last_date(daily)].groupby(level=0).mean().items()}
    return cur, prior


def ivt_share_with_prior(ivt_df, group_col: str,
                         fraud_label: str) -> tuple[dict, dict]:
    """Per-group impression-weighted IVT% lookups per the MRC standard:

        IVT % = Σ Monitored Ads (rows of this fraud bucket) /
                Σ Monitored Ads (all rows) × 100

    Returns (current = whole-window share, prior = share excluding the
    latest date — powers the per-row Δ annotation). Groups with zero
    monitored impressions are omitted, never reported as 0%."""
    if not {group_col, "traffic_validity", "monitored_ads", "date"}.issubset(ivt_df.columns):
        return {}, {}
    sub = ivt_df.dropna(subset=[group_col, "date"])
    if sub.empty:
        return {}, {}
    ads = pd.to_numeric(ivt_df["monitored_ads"], errors="coerce").fillna(0)
    validity = ivt_df["traffic_validity"].astype(str)
    ads_sub = ads.reindex(sub.index)
    mask = validity.reindex(sub.index) == fraud_label

    tot_pd = ads_sub.groupby([sub[group_col], sub["date"]]).sum()
    frd_pd = (ads_sub[mask]
                  .groupby([sub.loc[mask, group_col], sub.loc[mask, "date"]])
                  .sum())
    joined = pd.DataFrame({"tot": tot_pd, "frd": frd_pd}).fillna(0).sort_index()

    # Vectorized (was a per-line Python loop — ~0.6 s per call on prod DV data;
    # behaviour-identical, proven on prod 2026-11-28).
    def share(frame) -> dict:
        g = frame.groupby(level=0)[["tot", "frd"]].sum()
        g = g[g["tot"] > 0]
        return {k: float(f / t * 100) for k, t, f in zip(g.index, g["tot"], g["frd"])}
    cur = share(joined)
    prior = share(joined[~_is_last_date(joined)])
    prior = {k: v for k, v in prior.items() if k in cur}
    return cur, prior


def attention_daily_series_by_li(dv_df, group_col: str, n: int = 7) -> dict:
    """Per-line daily mean Attention Index (oldest-first, last `n` dates),
    keyed by str(line). One groupby pass — precompute once, then look up per
    row (the drawer builds eagerly for every row). Mirrors
    attention_current_and_prior's per-(line,date) averaging. Powers the
    drawer's Attention trend sparkline."""
    if dv_df is None or group_col not in getattr(dv_df, "columns", []):
        return {}
    if not {"attention_index", "date"}.issubset(dv_df.columns):
        return {}
    sub = dv_df.dropna(subset=[group_col, "attention_index", "date"])
    if sub.empty:
        return {}
    daily = sub.groupby([group_col, "date"])["attention_index"].mean().sort_index()
    return _tail_lists(daily, n)


def ivt_daily_series_by_li(ivt_df, group_col: str, fraud_label: str,
                           n: int = 7) -> dict:
    """Per-line daily impression-weighted IVT% for one Fraud bucket (MRC:
    Σ Monitored Ads of this bucket / Σ all Monitored Ads × 100, per date),
    oldest-first last `n` dates, keyed by str(line). One groupby pass. Days
    with zero monitored ads are dropped, never reported as 0% (days with
    traffic but no fraud are a real 0% and kept). Powers the drawer's
    SIVT/GIVT trend sparklines."""
    if ivt_df is None or group_col not in getattr(ivt_df, "columns", []):
        return {}
    if not {"traffic_validity", "monitored_ads", "date"}.issubset(ivt_df.columns):
        return {}
    sub = ivt_df.dropna(subset=[group_col, "date"])
    if sub.empty:
        return {}
    ads = pd.to_numeric(sub["monitored_ads"], errors="coerce").fillna(0)
    validity = sub["traffic_validity"].astype(str)
    tot_pd = ads.groupby([sub[group_col], sub["date"]]).sum()
    mask = validity == fraud_label
    frd_pd = ads[mask].groupby([sub.loc[mask, group_col], sub.loc[mask, "date"]]).sum()
    joined = pd.DataFrame({"tot": tot_pd, "frd": frd_pd}).fillna(0)
    joined["pct"] = (joined["frd"] / joined["tot"] * 100).where(joined["tot"] > 0)
    return _tail_lists(joined["pct"].dropna().sort_index(), n)


def daily_series_by_deal(daily_df, value_col: str = "revenue", n: int = 7):
    """Per-deal daily series of ``value_col`` over a *contiguous* last-`n`-day
    window, keyed by ``(ssp, deal)`` and ordered oldest→newest. `daily_df` has
    columns ``[ssp, deal, date, <value_col>]`` (one row per deal·day per
    source). One groupby pass — precompute once, then look up per row (the PMP
    drawer builds its charts eagerly). Missing days inside the window are filled
    0.0, so a gap reads as a dip rather than a dropped point. The window ends at
    the latest date present (PMP data lags a couple days), not "today".

    Returns ``(series_by_deal, window_dates)`` where window_dates is the list of
    `n` ``date`` objects (oldest→newest); both empty when there's no usable
    daily data. Powers the PMP drawer's revenue / total-requests / bid-responses
    7-day trend charts (and the mobile-card revenue sparkline via the wrapper
    below)."""
    cols = getattr(daily_df, "columns", [])
    if daily_df is None or not {"ssp", "deal", "date", value_col}.issubset(cols):
        return {}, []
    sub = daily_df.dropna(subset=["deal", "date"]).copy()
    if sub.empty:
        return {}, []
    sub[value_col] = pd.to_numeric(sub[value_col], errors="coerce").fillna(0.0)
    sub["date"] = pd.to_datetime(sub["date"], errors="coerce").dt.normalize()
    sub = sub.dropna(subset=["date"])
    if sub.empty:
        return {}, []
    end = sub["date"].max()
    window = [end - pd.Timedelta(days=i) for i in range(n - 1, -1, -1)]
    sub = sub[sub["date"].isin(window)]
    if sub.empty:
        return {}, []
    daily = sub.groupby(["ssp", "deal", "date"])[value_col].sum()
    out: dict = {}
    for ssp, deal in daily.index.droplevel(2).unique():
        s = daily.loc[(ssp, deal)]
        out[(str(ssp), str(deal))] = [float(s.get(d, 0.0)) for d in window]
    return out, [d.date() for d in window]


def revenue_daily_series_by_deal(daily_df, n: int = 7):
    """Per-deal daily **revenue** series — thin wrapper over
    ``daily_series_by_deal`` for the revenue column (kept as the named entry
    point the PMP table + its test use). See that function for the windowing
    and 0-fill contract."""
    return daily_series_by_deal(daily_df, "revenue", n)


def window_last_n_days(frame, n: int = 7, date_col: str = "date"):
    """Keep only rows within the last `n` calendar days of the frame's *own*
    latest date (the inclusive window ``[max_date - (n-1) … max_date]``).

    The source daily tables now retain more than `n` days (the pulls were
    widened to power week-vs-week spend momentum), but the PMP **summary** must
    stay a fixed `n`-day view so its revenue / impression / eCPM totals don't
    move when the retention grows. Anchored on the frame's max date, not
    "today", so each source tracks its own lag (PMP data trails a couple days).
    A frame with no usable `date_col` is returned unchanged."""
    cols = getattr(frame, "columns", [])
    if frame is None or date_col not in cols or len(frame) == 0:
        return frame
    d = pd.to_datetime(frame[date_col], errors="coerce")
    if d.notna().sum() == 0:
        return frame
    cutoff = d.max().normalize() - pd.Timedelta(days=n - 1)
    return frame[d >= cutoff]


def spend_momentum(df, name_col, rev_col, window: int = 7,
                   min_window_rev: float = 0.5, min_delta: float = 100.0):
    """Rank PMP deals by recent-vs-prior spend. `df` is one row per deal·day
    (sources pre-concatenated) with a deal-name column (`name_col`), a `_date`
    column, and a revenue column (`rev_col`).

    The comparison window is **adaptive**: with ``D`` distinct dates it uses
    ``w = min(window, D // 2)`` days on each side, so it grades
    **last-7-vs-prior-7** once the daily pulls carry 14 days, and degrades to a
    smaller symmetric split (3-vs-3 on the current ~7-day cache) without ever
    overlapping the two windows. At the 7-day regime this is behaviour-identical
    to the old inline 3-vs-3 split (``min(7, 7//2) == 3``).

    Returns ``(summary, n_gaining, n_losing)``; `summary` has one row per
    surviving deal (``_recent_rev / _prior_rev / _delta / _pct``), sorted by
    recent revenue — the top earner first, not by Δ. Filters, in order: drop
    deals below `min_window_rev` in *both* windows ($0→$0 noise), then drop
    ``|Δ| ≤ min_delta`` (not a meaningful move). This is the decision half of
    the spend-momentum list; the HTML rows are built in dashboard.py."""
    cols = getattr(df, "columns", [])
    if df is None or name_col not in cols or "_date" not in cols or rev_col not in cols:
        return pd.DataFrame(), 0, 0
    d = df.copy()
    d["_date"] = pd.to_datetime(d["_date"], errors="coerce")
    d[rev_col] = pd.to_numeric(d[rev_col], errors="coerce").fillna(0)
    d = d.dropna(subset=[name_col, "_date"])
    if d.empty:
        return pd.DataFrame(), 0, 0
    sorted_dates = sorted(d["_date"].unique(), reverse=True)
    w = min(window, len(sorted_dates) // 2)
    if w < 1:
        return pd.DataFrame(), 0, 0
    recent_dates = sorted_dates[:w]
    prior_dates  = sorted_dates[w:2 * w]
    recent = d[d["_date"].isin(recent_dates)].groupby(name_col)[rev_col].sum()
    prior  = d[d["_date"].isin(prior_dates)].groupby(name_col)[rev_col].sum()
    out = pd.DataFrame({"_recent_rev": recent, "_prior_rev": prior}).fillna(0).reset_index()
    # Hide deals with no visible revenue in either window ($0 → $0 noise).
    out = out[(out["_recent_rev"].abs() >= min_window_rev)
              | (out["_prior_rev"].abs() >= min_window_rev)].copy()
    if out.empty:
        return pd.DataFrame(), 0, 0
    out["_delta"] = out["_recent_rev"] - out["_prior_rev"]
    # Only meaningful movers — drop deals whose spend shifted by ≤ min_delta.
    out = out[out["_delta"].abs() > min_delta].copy()
    if out.empty:
        return pd.DataFrame(), 0, 0
    out["_pct"] = out.apply(
        lambda r: r["_delta"] / r["_prior_rev"] * 100 if r["_prior_rev"] > 0 else float("nan"),
        axis=1,
    )
    out = out.sort_values("_recent_rev", ascending=False)  # top revenue first, not by Δ
    return out, int((out["_delta"] > 0).sum()), int((out["_delta"] < -0.5).sum())


# ── Delta / ratio math ─────────────────────────────────────────────────


def classify_delta(d, lower_is_worse: bool = True,
                   new_line_threshold: float | None = 100.0,
                   noise_threshold: float = 0.05):
    """Decision half of the "▲/▼ X.Xpp" sub-cell annotation.

    Returns None (no signal: missing value or inside the noise band),
    the string "new" (magnitude says "brand-new line item", when
    new_line_threshold applies), or (arrow, is_improvement) where
    `lower_is_worse=True` means higher values are better (Viewability,
    CTR, VCR, Pace…) and False flips polarity for IVT-style metrics
    where rising = bad."""
    if d is None or pd.isna(d) or abs(d) < noise_threshold:
        return None
    if new_line_threshold is not None and abs(d) > new_line_threshold:
        return "new"
    arrow = "▲" if d > 0 else "▼"
    is_improvement = (d > 0) if lower_is_worse else (d < 0)
    return arrow, is_improvement


def _num(x) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return math.nan


def lt_minus_1d_ratio(lt_num, d1_num, lt_den, d1_den, scale: float = 100.0):
    """The "prior" value for ratio metrics: (lifetime − latest-day)
    numerator over the same-window denominator, scaled. None when any
    input is missing or the prior-window denominator is ≤ 0 (a line
    that only ever delivered on the latest day has no prior)."""
    ltn, d1n, ltd, d1d = _num(lt_num), _num(d1_num), _num(lt_den), _num(d1_den)
    if any(math.isnan(x) for x in (ltn, d1n, ltd, d1d)):
        return None
    den = max(ltd - d1d, 0)
    if den <= 0:
        return None
    return (ltn - d1n) / den * scale


def volume_pct_delta(lifetime, day):
    """% change of the latest day's volume vs everything before it —
    volumes need % change, not pp. None when inputs are missing or there
    is no prior volume to compare against."""
    lt, d1 = _num(lifetime), _num(day)
    if math.isnan(lt) or math.isnan(d1):
        return None
    prior = lt - d1
    if prior <= 0:
        return None
    return d1 / prior * 100


# ── Name-token parsing (14-field line-item convention) ─────────────────

# The AE short-handle rides in the "Team-USA_RShore" / "Team-INTL_AShah"
# tail of order and line-item names; the team token is the USA|INTL part.
AE_TOKEN_RE = r"Team-(?:USA|INTL)_([A-Za-z]+)"
TEAM_TOKEN_RE = r"_Team-(USA|INTL)_"


def parse_gam_salesperson(val):
    """Extract the short name from GAM's User.display_name.

    GAM returns values like "Newsweek - Sales - Theresa Hern" or
    "Newsweek - Sales- Jeremy Makin (jmakin@newsweek.com)" — strip the
    "Newsweek - Sales[-] " prefix and any trailing email parenthetical.
    Returns None for empty / non-string inputs."""
    if not isinstance(val, str) or not val.strip():
        return None
    m = re.search(r"-\s*([^-(]+?)\s*(?:\(|$)", val)
    return m.group(1).strip() if m else val.strip()


def li_part(name, idx: int):
    """Token at position `idx` of an underscore-delimited line-item name
    (the 14-field convention: advertiser=7, campaign=8, format=10).
    None for non-strings or names too short to carry the token."""
    if not isinstance(name, str):
        return None
    parts = name.split("_")
    return parts[idx].strip() if len(parts) > idx else None


@lru_cache(maxsize=8192)
def line_item_display_name(name) -> str:
    """Friendly "<Advertiser> — <Campaign>" label for a GAM line-item name
    (14-field convention: advertiser = token 7, campaign = token 8).

    The campaign token is where the *placement / product* lives
    (Newsmakers-Centerstage, Qx65-Homepage-Takeover, Apple-News,
    Custom-Audience-Pre-roll, MANV-Sponsorship, …), so it's the field that
    actually tells sibling line items apart. Token 10 (format) is deliberately
    NOT used here: it's redundant with the canonical-taxonomy chip that the row
    already shows, and the raw token is frequently wrong (an Apple-News or a
    Centerstage line both carry "Display" at token 10). Format belongs to the
    chip; the name carries identity.

    Cleaning: strips a leading "#N " ordinal badge; drops the advertiser prefix
    the campaign token usually repeats ("Infiniti-Newsmakers-…" → "Newsmakers
    …") so the name doesn't say "Infiniti — Infiniti…"; spaces out dashes; and
    preserves any trailing "(Article)" / "(copy N)" marker, the only thing that
    separates some same-campaign / same-format variants. Falls back to the
    advertiser alone, then mid-name tokens, then the cleaned name when the
    campaign token is missing. Also the alphabetical sort key for the Direct
    table (so an advertiser's campaigns group together A–Z), so it must match
    exactly what the row renders."""
    if name is None or (isinstance(name, float) and pd.isna(name)):
        return ""
    raw = str(name)
    # A trailing parenthetical ("(Article)", "(copy 1)") is the only
    # disambiguator for some otherwise-identical campaign/format pairs — peel
    # it off before tokenizing and re-append it to whatever name we build.
    note = ""
    m_note = re.search(r"\s*(\([^()]*\))\s*$", raw)
    if m_note:
        note = " " + m_note.group(1).strip()
        raw = raw[:m_note.start()]
    clean = re.sub(r"^#\d+\s+", "", raw)
    tokens = clean.split("_")
    adv_raw = tokens[7] if len(tokens) >= 8 else ""
    camp_raw = tokens[8] if len(tokens) >= 9 else ""
    adv = adv_raw.strip() if adv_raw and adv_raw not in ("NA", "N/A", "") else ""
    camp = camp_raw.strip() if camp_raw and camp_raw not in ("NA", "N/A", "") else ""
    if adv and camp.lower().startswith(adv.lower() + "-"):
        camp = camp[len(adv) + 1:]
    adv_disp = adv.replace("-", " ")
    camp_disp = camp.replace("-", " ").strip()
    if adv_disp and camp_disp:
        return f"{adv_disp} — {camp_disp}{note}"
    if camp_disp:
        return camp_disp + note
    if adv_disp:
        return adv_disp + note
    if len(tokens) >= 5:
        return "_".join(tokens[2:5]) + note
    if len(tokens) >= 3:
        return "_".join(tokens[2:]) + note
    return clean + note


_PMP_CONV_RE = re.compile(r"^Newsweek_(PG|PD|PA|PMP)_")
_PMP_NA = ("", "NA", "N/A")


def pmp_deal_display_name(name):
    """(primary, sub) display label for a PMP deal name.

    The Newsweek deal-name convention —
    `Newsweek_<PG|PD|PA|PMP>_<vertical>_<exchange>_<dsp>_<holding>_<agency>_
    <advertiser>_<campaign>_<geo>_<format>_<floor>_<team>_<ae>` — puts the
    advertiser at token 7 and the campaign at token 8 (same positions as the
    Direct line-item convention), so the deal reads as
    **`<Advertiser> — <Campaign>`** with the buying **agency (· holding)** as
    the secondary line. The old name surfaced `<vertical>_<exchange>_<dsp>`
    (e.g. "Automotive_Adx_DV360") as the primary and buried the advertiser,
    collapsing distinct deals together. DSP / SSP / Format / eCPM / Deal Type /
    Seller are already their own columns, so the name carries identity only.

    SSP-native / non-convention names (Pubmatic "3PS_Pubmatic_DE_Display_High
    CTR", DSP-minted "Google_US_Always-On_…") have no such structure, so they're
    returned cleaned but whole (underscores → spaces) — the buyer-defined
    string *is* the identity. Empty / "NA" / "N/A" → ("—", "")."""
    if not isinstance(name, str) or name.strip() in _PMP_NA:
        return ("—", "")
    raw = name.strip()
    if _PMP_CONV_RE.match(raw):
        t = raw.split("_")

        def _tok(i):
            return t[i].strip() if len(t) > i and t[i].strip() not in _PMP_NA else ""

        adv, camp = _tok(7), _tok(8)
        if camp.lower().startswith("newsweek-"):  # another deal's whole name pasted in (GAM typo)
            camp = ""
        if adv and camp.lower().startswith(adv.lower() + "-"):
            camp = camp[len(adv) + 1:]
        if adv or camp:
            primary = " — ".join(p.replace("-", " ") for p in (adv, camp) if p)
            sub_bits = list(dict.fromkeys(
                b.replace("-", " ") for b in (_tok(6), _tok(5)) if b))
            return (primary, " · ".join(sub_bits))
    # Non-convention SSP-native name: show it whole, lightly cleaned.
    return (re.sub(r"\s+", " ", raw.replace("_", " ")).strip(), "")


def pmp_deal_floor(name):
    """Configured floor (a CPM, as a float) parsed from a Newsweek-convention
    PMP deal name — token 11 (`<floor>`) of
    `Newsweek_<type>_<vertical>_<exchange>_<dsp>_<holding>_<agency>_<advertiser>_
    <campaign>_<geo>_<format>_<floor>_<team>_<ae>`. E.g. the `$14` in
    "…_US_Video_$14_Team-USA_ILee" → 14.0.

    This is the per-deal floor Newsweek set when creating the deal. The SSP
    delivery feeds don't carry one (Pubmatic/Magnite report none; GAM exposes
    `floor_price` only for PA deals, and not joinable to the revenue rows), and
    the deal name is already how the dashboard derives advertiser / campaign /
    format. Returns a positive float, or None for a non-convention name, a
    missing/NA floor token, or an unparseable / non-positive value."""
    if not isinstance(name, str) or name.strip() in _PMP_NA:
        return None
    raw = name.strip()
    if not _PMP_CONV_RE.match(raw):
        return None
    t = raw.split("_")
    if len(t) <= 11:
        return None
    tok = t[11].strip()
    if tok in _PMP_NA:
        return None
    m = re.search(r"\d+(?:\.\d+)?", tok.replace(",", ""))
    if not m:
        return None
    try:
        val = float(m.group(0))
    except ValueError:
        return None
    return val if val > 0 else None


def ecpm_floor_band(ecpm, floor):
    """3-step eCPM-vs-rate-floor band for programmatic yield cells — the
    programmatic equivalent of CPA-vs-goal, graded by how far BELOW the floor
    the eCPM has fallen:
      ``"above"`` eCPM ≥ floor            (at/above floor — healthy, green)
      ``"near"``  floor×0.9 ≤ eCPM < floor (within 10% below — precarious, amber)
      ``"below"`` eCPM < floor×0.9        (>10% below — money leaking, red)
    ``None`` when either value is missing/NaN or the floor isn't positive —
    no floor, no band (cell renders plain). Centralized so the PMP table and
    the rolled-out SSP tables (Magnite/Pubmatic) band identically."""
    try:
        e = float(ecpm)
        f = float(floor)
    except (TypeError, ValueError):
        return None
    if pd.isna(e) or pd.isna(f) or f <= 0:
        return None
    if e >= f:
        return "above"
    if e >= f * 0.9:
        return "near"
    return "below"


# ── Pacing ──────────────────────────────────────────────────────────────


def pace_band(p, target) -> str:
    """Band for a pacing % against the configured target:
    red < 75% of target, amber < 90%, green ≤ 110%, "over" beyond that —
    overpacing renders amber too (burning budget early is also a flag).
    No/zero target → "over": can't judge, draw a look rather than show
    green."""
    ratio = p / target if target else None
    if ratio is not None and ratio < 0.75:
        return "red"
    if ratio is not None and ratio < 0.90:
        return "amber"
    if ratio is not None and ratio <= 1.10:
        return "green"
    return "over"


def prior_pacing(goal, lifetime, imp_1d, raw_start, raw_end, today):
    """Pace as of the day BEFORE yesterday — the 'prior' for the Pace Δ.

    Pro-rates the impression goal over the flight days elapsed through
    day-before-yesterday (clamped to the flight end) and divides the
    cumulative delivery excluding the latest day by it. None whenever the
    inputs can't support the math (no goal, missing dates, flight too
    young to have a prior). `today` is injected for testability."""
    try:
        if not (goal and goal > 0 and pd.notna(lifetime) and pd.notna(imp_1d)):
            return None
        start = pd.to_datetime(raw_start)
        end = pd.to_datetime(raw_end)
        if pd.isna(start) or pd.isna(end):
            return None
        dbf_yest = today - pd.Timedelta(days=2)
        total_days = max((end - start).days, 1)
        elapsed_dbf = max((min(dbf_yest, end) - start).days, 0)
        if elapsed_dbf <= 0:
            return None
        pro_rated_goal = goal * (elapsed_dbf / total_days)
        if pro_rated_goal <= 0:
            return None
        cum_dbf = max(lifetime - imp_1d, 0)
        return cum_dbf / pro_rated_goal * 100
    except Exception:  # noqa: BLE001 — row data is user/API input; None = no prior
        return None


def is_new_line_item(lifetime, latest_day) -> bool:
    """True when a line item's *first* delivery is the latest data day — it
    delivered on the latest day (`latest_day` > 0) and had no impressions
    before it (cumulative `lifetime` == that day). This is the existence-based
    "new line item" flag for the pace cell: a line that didn't exist the prior
    day has no real pace trend to compare against, so the pace Δ is meaningless.
    Reads cumulative `lifetime_impressions_delivered` vs the latest day's
    `impressions_1d`; it distinguishes a just-launched line (no prior delivery)
    from an old one that merely stopped delivering (which keeps its prior
    lifetime, so `lifetime > latest_day`)."""
    lt, ld = _num(lifetime), _num(latest_day)
    if math.isnan(lt) or math.isnan(ld):
        return False
    return bool(ld > 0 and (lt - ld) <= 0)


# ── Stale PMP deals ─────────────────────────────────────────────────────


def stale_deal_mask(lbd_df, cutoff_iso: str):
    """Boolean mask over a pmp_last_bid_date frame: stale = last bid
    strictly before the cutoff, or never bid at all and first seen before
    the cutoff. Date columns are ISO strings with NA for missing — string
    comparison is correct because ISO dates sort lexicographically."""
    lb = lbd_df["last_bid_date"]
    fs = lbd_df["first_seen_date"]
    return (lb.notna() & (lb < cutoff_iso)) | (lb.isna() & fs.notna() & (fs < cutoff_iso))


def recently_seen_mask(lbd_df, seen_cutoff_iso: str):
    """Boolean mask over a pmp_last_bid_date frame: True = keep (still live),
    False = hide (gone). A deal is "gone" when `last_seen_date` — the last day
    it appeared in ANY source row (bid or not) — is strictly before the cutoff,
    i.e. it stopped being reported (paused/removed). Deals with no
    `last_seen_date` (NA: pre-tracking rows) are kept, so the filter only ever
    hides deals we positively know went silent. Pairs with `stale_deal_mask`:
    *stale AND recently-seen* = active but not winning bids (actionable, keep);
    *stale AND not seen* = paused/removed (hide). When the column is absent
    (old cached frame) every row is kept — behaviour is unchanged until the
    refresh starts populating it."""
    if "last_seen_date" not in getattr(lbd_df, "columns", []):
        return pd.Series(True, index=lbd_df.index)
    ls = lbd_df["last_seen_date"]
    return ls.isna() | (ls >= seen_cutoff_iso)


def idle_days(last_bid_date, first_seen_date, today: date) -> int:
    """Days since the deal last showed life: last bid date when known,
    first-seen date for deals that never bid, 0 when neither parses."""
    for v in (last_bid_date, first_seen_date):
        if pd.notna(v) and str(v) not in ("", "None", "nan"):
            try:
                return (today - date.fromisoformat(str(v))).days
            except ValueError:
                pass
    return 0


# ── Format canonicalization ─────────────────────────────────────────────

# The format taxonomy (Roger, 2026-06-12). Note "Video Preroll >30s" is
# NOT here — it's a benchmark band layered on Video via bump_video_format
# and carried in a separate _bench_format column, never a filter format.
CANONICAL_FORMATS = ("Display", "Video", "Interstitial", "Interscroller",
                     "FITO", "Centerstage", "Apple News")

_SIZE_TOKEN_RE = re.compile(r"\d{2,4}x\d{2,4}")


def canonicalize_format(raw, aliases=None):
    """Collapse the ad-format zoo into the house taxonomy (per Roger,
    2026-06-12): Display, Video, Interstitial, FITO, Centerstage,
    Apple News — plus the derived "Video Preroll >30s" band the >30s
    bump layers on top of Video.

    The raw column mixes GAM's INVENTORY_FORMAT_NAME strings ("Banner",
    "In-stream video") with the freeform position-10 token of line-item
    names (FITO-Video, Contextual-PreRoll, Backfill-970x250…) and, for
    names that don't follow the 14-field convention, outright junk
    (initials, prices, geos). Resolution order:

      1. user format_aliases (settings) — matched case-insensitively on
         the raw value, and re-applied once to the rule result, so an
         alias can re-route a whole rule-derived bucket
      2. canonical names pass through (case-normalized)
      3. family rules: FITO before video/display (FITO-Video is FITO);
         Apple News before the article/multi folds; Centerstage before
         the generic display family; native/multi/branded-article promos
         fold into Display (no Native/Multi buckets in the taxonomy)
      4. anything else → None: junk tokens are not formats. None keeps
         them out of the Format filter; their rows stay table-visible on
         default benchmark fallbacks, as before.

    A new legitimate format surfaces as None until it gets a rule here
    or a settings alias — the Settings page's unmapped-formats panel is
    where to spot one."""
    alias_map = {str(k).strip().lower(): v for k, v in (aliases or {}).items()}

    def _alias(value):
        return alias_map.get(str(value).strip().lower(), value)

    if not isinstance(raw, str) or not raw.strip():
        return None
    s = _alias(raw.strip())
    if not isinstance(s, str) or not s.strip():
        return None
    low = s.strip().lower()

    canon_by_low = {c.lower(): c for c in CANONICAL_FORMATS}
    if low in canon_by_low:
        result = canon_by_low[low]
    elif "fito" in low:
        result = "FITO"
    elif "apple-news" in low or "apple news" in low:
        result = "Apple News"
    elif "centerstage" in low:
        result = "Centerstage"
    elif "interstitial" in low:
        result = "Interstitial"
    elif "interscroller" in low or "uniscroller" in low:
        # One format, two product names — Uniscroller folds into
        # Interscroller (Roger, 2026-06-12).
        result = "Interscroller"
    elif ("preroll" in low or "pre-roll" in low
          or "in-stream" in low or "video" in low):
        result = "Video"
    elif ("display" in low or "banner" in low or "native" in low
          or "multi" in low
          or low.startswith("backfill") or _SIZE_TOKEN_RE.search(low)
          or "article" in low or "insight" in low):
        # Display is the catch-all visual family: native and multi/branded-
        # article promo lines fold here (no Native/Multi buckets), as do
        # size-named placements.
        result = "Display"
    else:
        return None

    final = _alias(result)
    return final if isinstance(final, str) and final.strip() else None


# Formats GAM's INVENTORY_FORMAT_NAME cannot express — it reports web
# interstitials and high-impact/custom units as "Banner" (and FITO video
# as "In-stream video") — so the line-item NAME is the source of truth
# for these. Ordered by precedence; matched anywhere in the name, which
# also survives the token-position drift some names have (e.g. the
# AppleTv Cape Fear lines carry their format word at position 11, not 10).
NAME_FORMAT_KEYWORDS = (
    ("fito", "FITO"),
    ("apple-news", "Apple News"),
    ("apple news", "Apple News"),
    ("centerstage", "Centerstage"),
    ("interscroller", "Interscroller"),
    ("uniscroller", "Interscroller"),
    ("interstitial", "Interstitial"),
)


def derive_format(inventory_format_name, line_item_name, aliases=None):
    """Canonical format for a line item from its two signals.

    Resolution order:
      1. name keywords (NAME_FORMAT_KEYWORDS) — the name wins for formats
         GAM's inventory vocabulary flattens into Banner/In-stream
      2. the API's INVENTORY_FORMAT_NAME, canonicalized — authoritative
         for the display/video families
      3. the name's position-10 token, canonicalized (pre-dimension rows)
    User format_aliases re-route any of the three outcomes."""
    if isinstance(line_item_name, str):
        low = line_item_name.lower()
        for kw, fmt in NAME_FORMAT_KEYWORDS:
            if kw in low:
                return canonicalize_format(fmt, aliases)
    if isinstance(inventory_format_name, str) and inventory_format_name.strip():
        return canonicalize_format(inventory_format_name, aliases)
    return canonicalize_format(li_part(line_item_name, 10), aliases)


# ── Delivery landing risk (ending-soon under-delivery) ──────────────────


def landing_projection(goal, delivered, daily_rate, days_left):
    """Projected final delivery at the current daily pace.

    Returns ``{projected, projected_pct, short}`` or None when the line
    isn't goal-graded (no positive impressions_goal — e.g. house/AV
    lines). `days_left` is clamped at 0, so a line ending today projects
    to exactly what it has delivered. A missing/NaN daily rate counts as
    0 (no further delivery assumed) rather than erroring."""
    g = _num(goal)
    if math.isnan(g) or g <= 0:
        return None
    d = _num(delivered)
    if math.isnan(d):
        return None
    rem = max(int(days_left), 0) if days_left is not None else 0
    rate = _num(daily_rate)
    proj = d + (0.0 if math.isnan(rate) else rate) * rem
    return {"projected": proj, "projected_pct": proj / g * 100.0,
            "short": max(g - proj, 0.0)}


def landing_at_risk(days_left, projected_pct,
                    window_days: int = 7, threshold_pct: float = 100.0) -> bool:
    """True when a line is ending within `window_days` (and not already
    past) AND projected to finish under `threshold_pct` of goal. Both
    None-guarded: a line with no end date or no projection never flags.
    Defaults match the owner's pick (within 7 days, projected < 100%)."""
    if days_left is None or projected_pct is None:
        return False
    return 0 <= days_left <= window_days and projected_pct < threshold_pct


# ── TTD Luckyland CPA ────────────────────────────────────────────────────

def ttd_cpa_summary(df: pd.DataFrame, start=None, end=None) -> dict:
    """Summarise a `ttd_luckyland` DataFrame for the CPA accordion.

    Returns a dict:
      date_min / date_max  — window edges (date objects)
      impressions          — total int
      clicks               — total int
      conversions          — total int (0 when column absent)
      spend_usd            — total float
      cpa                  — spend / conversions (None when 0 conversions)
      conv_rate            — conversions / clicks × 100 (None when 0 clicks)
      by_media_type        — list of dicts {media_type, impressions, clicks,
                             conversions, spend_usd, cpa, conv_rate}
      by_ad_size           — same shape keyed on `ad_size`, parsed as a WxH
                             token from the creative name (or a creative_size
                             column if a future report adds one) — the ad-size
                             breakdown shown when the card is opened; empty when
                             no creative carries a size (e.g. video-only)
      daily_conversions    — list of (date, n) sorted by date
      daily_cpa            — list of (date, cpa_float) sorted by date (only
                             days with conversions > 0)
      delta_conversions    — % change recent-half vs prior-half (None when
                             insufficient date range)
      delta_cpa            — absolute CPA change (recent − prior; None same)
      delta_spend          — % spend change (None same)

    `start` / `end` — optional datetime.date window; rows are kept where
    `start <= date <= end` (either bound may be None for open-ended). The
    dashboard passes `start` = the earliest start_date of the campaign's LIs
    that pass the active Status filter, so each card's window follows the
    dashboard filter (e.g. "Delivering" → starts this month, dropping last
    month's now-inactive flight). Both None = the whole frame (flight-to-date).
    All keys are always present; missing/filtered-out data becomes 0/None/[].
    """
    empty = {
        "date_min": None, "date_max": None,
        "impressions": 0, "clicks": 0, "conversions": 0,
        "spend_usd": 0.0, "cpa": None, "conv_rate": None,
        "by_media_type": [], "by_ad_size": [],
        "daily_conversions": [], "daily_cpa": [],
        "delta_conversions": None, "delta_cpa": None, "delta_spend": None,
    }
    if df.empty:
        return empty

    df = df.copy()
    if "date" in df.columns:
        df["date"] = pd.to_datetime(df["date"], errors="coerce").dt.date
        df = df.dropna(subset=["date"])
        if start is not None:
            df = df[df["date"].map(lambda d: d >= start)]
        if end is not None:
            df = df[df["date"].map(lambda d: d <= end)]
    if df.empty:
        return empty

    # Derive ad size for the breakdown. The TTD tables have no creative_size
    # column — size is encoded in the creative name (e.g.
    # "…_DisplayBanner_300x250_May_…"), so parse a WxH token from `creative`
    # (fall back to a real creative_size column if a future report adds one).
    # No match — video creatives carry a duration (RT_30s), not a pixel size —
    # yields NaN, which groupby drops, so those rows just don't appear in the
    # size table.
    if "creative_size" in df.columns:
        df["_ad_size"] = df["creative_size"]
    elif "creative" in df.columns:
        df["_ad_size"] = df["creative"].astype(str).str.extract(
            r"(\d{2,4}x\d{2,4})", expand=False)

    _c = df.columns.tolist()
    impr   = int(pd.to_numeric(df["impressions"], errors="coerce").fillna(0).sum()) if "impressions" in _c else 0
    clicks = int(pd.to_numeric(df["clicks"],      errors="coerce").fillna(0).sum()) if "clicks"      in _c else 0
    # Use Media Cost (media_spend_usd) to match the manual CPA reports; fall
    # back to Advertiser Cost (spend_usd) only when the media column is absent.
    _spend_col = "media_spend_usd" if "media_spend_usd" in _c else "spend_usd"
    spend  = float(pd.to_numeric(df[_spend_col], errors="coerce").fillna(0.0).sum()) if _spend_col in _c else 0.0
    convs  = int(pd.to_numeric(df.get("attributed_conversions", pd.Series(dtype=float)),
                               errors="coerce").fillna(0).sum()) if "attributed_conversions" in _c else 0

    cpa        = round(spend / convs, 2) if convs > 0 else None
    conv_rate  = round(convs / clicks * 100, 3) if clicks > 0 else None
    date_min   = df["date"].min() if "date" in _c else None
    date_max   = df["date"].max() if "date" in _c else None

    # ── breakdowns: by media type and by ad size (creative_size) ──
    # Same shape, one helper; sorted by spend desc. Blank/NaN group keys
    # (e.g. video rows that carry no creative size) are skipped.
    def _breakdown(col, label_key):
        out: list[dict] = []
        if col in _c and "date" in _c:
            for key, grp in df.groupby(col):
                if key is None or (isinstance(key, float) and pd.isna(key)) or str(key).strip() == "":
                    continue
                g_impr  = int(pd.to_numeric(grp.get("impressions", pd.Series(dtype=float)), errors="coerce").fillna(0).sum())
                g_clk   = int(pd.to_numeric(grp.get("clicks",      pd.Series(dtype=float)), errors="coerce").fillna(0).sum())
                g_spend = float(pd.to_numeric(grp.get(_spend_col, pd.Series(dtype=float)), errors="coerce").fillna(0).sum())
                g_conv  = int(pd.to_numeric(grp.get("attributed_conversions", pd.Series(dtype=float)), errors="coerce").fillna(0).sum()) if "attributed_conversions" in _c else 0
                out.append({
                    label_key:     str(key),
                    "impressions": g_impr,
                    "clicks":      g_clk,
                    "conversions": g_conv,
                    "spend_usd":   g_spend,
                    "cpa":         round(g_spend / g_conv, 2) if g_conv > 0 else None,
                    "conv_rate":   round(g_conv / g_clk * 100, 3) if g_clk > 0 else None,
                })
            out.sort(key=lambda r: r["spend_usd"], reverse=True)
        return out

    by_media = _breakdown("media_type", "media_type")
    by_size  = _breakdown("_ad_size", "ad_size")

    # ── daily series (summed across all ad groups / media types) ──
    daily_convs: list[tuple] = []
    daily_cpa_s: list[tuple] = []
    if "date" in _c:
        day_agg: dict[object, dict] = {}
        for _, row in df.iterrows():
            d = row["date"]
            if d not in day_agg:
                day_agg[d] = {"spend": 0.0, "convs": 0}
            day_agg[d]["spend"] += float(pd.to_numeric(row.get(_spend_col, 0), errors="coerce") or 0)
            day_agg[d]["convs"] += int(pd.to_numeric(row.get("attributed_conversions", 0), errors="coerce") or 0) if "attributed_conversions" in _c else 0
        for d in sorted(day_agg):
            n = day_agg[d]["convs"]
            s = day_agg[d]["spend"]
            daily_convs.append((d, n))
            if n > 0:
                daily_cpa_s.append((d, round(s / n, 2)))

    # ── window-half deltas (recent half vs prior half by distinct dates) ──
    delta_convs = delta_cpa_v = delta_spend = None
    if "date" in _c and "attributed_conversions" in _c:
        dates_sorted = sorted(day_agg.keys()) if daily_convs else []
        D = len(dates_sorted)
        if D >= 6:
            half = D // 2
            prior_dates = set(dates_sorted[:half])
            recent_dates = set(dates_sorted[half:])
            p_spend = sum(day_agg[d]["spend"] for d in prior_dates)
            r_spend = sum(day_agg[d]["spend"] for d in recent_dates)
            p_conv  = sum(day_agg[d]["convs"] for d in prior_dates)
            r_conv  = sum(day_agg[d]["convs"] for d in recent_dates)
            if p_conv > 0:
                delta_convs = round((r_conv - p_conv) / p_conv * 100, 1)
            if p_spend > 0:
                delta_spend = round((r_spend - p_spend) / p_spend * 100, 1)
            p_cpa = round(p_spend / p_conv, 2) if p_conv > 0 else None
            r_cpa = round(r_spend / r_conv, 2) if r_conv > 0 else None
            if p_cpa is not None and r_cpa is not None:
                delta_cpa_v = round(r_cpa - p_cpa, 2)

    return {
        "date_min":           date_min,
        "date_max":           date_max,
        "impressions":        impr,
        "clicks":             clicks,
        "conversions":        convs,
        "spend_usd":          spend,
        "cpa":                cpa,
        "conv_rate":          conv_rate,
        "by_media_type":      by_media,
        "by_ad_size":         by_size,
        "daily_conversions":  daily_convs,
        "daily_cpa":          daily_cpa_s,
        "delta_conversions":  delta_convs,
        "delta_cpa":          delta_cpa_v,
        "delta_spend":        delta_spend,
    }


# ── TTD CPA ↔ GAM line-item linkage ───────────────────────────────────────
# The TTD feed has no GAM line_item_id, and gam_campaigns has no TTD deal_id,
# but both names encode the same two dimensions for the gambling CPA flights —
# audience (Casino/Social) + ad size — so we join on those. The TTD ad_group
# (`LC_ACQ_TTD_US_Display_..._728x90-300x250_CasinoGamblers`) and the GAM LI
# name (`..._Display-CasinoGamblers-JUNE-728x90-300x250_...`) both carry them.
_CPA_AUD_RE = re.compile(r"(casino|social)gamblers", re.I)
_CPA_SIZE_RE = re.compile(r"(\d{2,4}x\d{2,4}(?:-\d{2,4}x\d{2,4})*)")


def cpa_goal_delta(cpa, goal):
    """Compare a CPA to the acquisition goal for the Priority-flights cards.
    Returns ``{"over": bool, "delta": abs($ from goal)}`` — `over` True when the
    CPA exceeds the goal (bad), with the absolute distance. None when either
    side is missing/NaN or the goal isn't positive, so the card only shows a
    verdict when both a CPA and a real goal exist. Exactly at goal = not over."""
    try:
        c = float(cpa)
        g = float(goal)
    except (TypeError, ValueError):
        return None
    if pd.isna(c) or pd.isna(g) or g <= 0:
        return None
    return {"over": c > g, "delta": abs(c - g)}


def trend_delta(values, fmt="pct", invert=False):
    """KPI-tile trend chip: latest value vs the mean of the PRIOR points (the
    "vs 7-day avg" comparison the Today's-totals strip shows under each number).

    ``fmt``:
      - ``"pct"`` → relative change, rendered ``"▲ 14.3%"``; ``basis`` is
        ``"vs 7-day avg"`` (the tile's subtitle when there's no fixed target).
      - ``"pp"``  → percentage-point change, rendered ``"▲ 3.3pp"``; no basis
        (the tile shows its ``target`` instead).
      - ``"pts"`` → point change on an index (DV Attention, 100 = baseline),
        rendered ``"▲ 3.3 pts"`` — an index isn't a percentage.
    ``invert``: set True when a RISE is *bad* (SIVT / GIVT) so the good/bad
    color flips — a climb in fraud reads as worsening, a drop reads green.

    Banding (``cls``, mapped to ``.kpi-delta-*`` in the app):
      ``|d| < 0.5`` → ``"flat"`` (noise band, neutral); improving → ``"up"``
      (muted green, the design's "fine/improving" tier); worsening →
      ``"neutral"`` (<2), ``"amber"`` (<5), ``"down"`` (≥5, red).

    Returns ``None`` when there are <2 valid points or a zero pct base; else
    ``{"delta": float, "text": str, "cls": str, "basis": str|None}``."""
    nums = [float(v) for v in (values or [])
            if v is not None and not (isinstance(v, float) and math.isnan(v))]
    if len(nums) < 2:
        return None
    latest = nums[-1]
    prior = nums[:-1]
    base = sum(prior) / len(prior)
    if fmt == "pct":
        if base == 0:
            return None
        d = (latest - base) / abs(base) * 100.0
        unit, basis = "%", "yesterday vs prior days"
    else:
        d = latest - base
        unit, basis = (" pts" if fmt == "pts" else "pp"), None
    ad = abs(d)
    if ad < 0.5:
        return {"delta": d, "text": "flat", "cls": "flat", "basis": basis}
    good = (d < 0) if invert else (d > 0)
    arrow = "▲" if d > 0 else "▼"
    if good:
        cls = "up"
    elif ad < 2:
        cls = "neutral"
    elif ad < 5:
        cls = "amber"
    else:
        cls = "down"
    return {"delta": d, "text": f"{arrow} {ad:.1f}{unit}", "cls": cls, "basis": basis}


def cpa_join_key(name):
    """Key linking a TTD ad_group ↔ a GAM line-item name for the gambling CPA
    flights: ``"<audience>|<size>"`` (e.g. ``"casino|728x90-300x250"``). None
    when the name carries neither token (most LIs, and the video ad_groups that
    have no pixel size) — those simply don't get a CPA block."""
    if not isinstance(name, str):
        return None
    a = _CPA_AUD_RE.search(name)
    s = _CPA_SIZE_RE.search(name)
    if not a or not s:
        return None
    return f"{a.group(1).lower()}|{s.group(1)}"


def _norm_deal_id(v) -> str:
    """Normalize a deal id for joining — string, stripped, trailing ``.0`` gone
    (the #151 float-suffix hazard: a numeric read of an int id stringifies as
    ``"4211124.0"`` and never matches ``"4211124"``)."""
    if v is None:
        return ""
    s = str(v).strip()
    if s.endswith(".0"):
        s = s[:-2]
    return s


def _ttd_cpa_window(df, start, end):
    """Coerce `date` to dates and clamp to [start, end] (either may be None)."""
    if "date" not in df.columns:
        return df
    df = df.copy()
    df["date"] = pd.to_datetime(df["date"], errors="coerce").dt.date
    df = df.dropna(subset=["date"])
    if start is not None:
        df = df[df["date"].map(lambda d: d >= start)]
    if end is not None:
        df = df[df["date"].map(lambda d: d <= end)]
    return df


def _ttd_cpa_aggregate(df):
    """Roll a filtered + windowed TTD frame into the per-LI CPA summary dict
    ``{cpa, conversions, spend_usd, daily_cpa: [(date, cpa), …]}`` — shared by
    the deal-id (`ttd_cpa_for_deal`) and name-token (`ttd_cpa_for_li`) joins."""
    conv  = int(pd.to_numeric(df.get("attributed_conversions", pd.Series(dtype=float)), errors="coerce").fillna(0).sum())
    # Use Media Cost (media_spend_usd) to match the manual CPA reports; fall
    # back to Advertiser Cost (spend_usd) only when the media column is absent.
    _sc = "media_spend_usd" if "media_spend_usd" in df.columns else "spend_usd"
    spend = float(pd.to_numeric(df.get(_sc, pd.Series(dtype=float)), errors="coerce").fillna(0).sum())
    daily_cpa: list[tuple] = []
    if "date" in df.columns:
        agg: dict[object, dict] = {}
        for _, r in df.iterrows():
            e = agg.setdefault(r["date"], {"spend": 0.0, "convs": 0})
            e["spend"] += float(pd.to_numeric(r.get(_sc, 0), errors="coerce") or 0)
            e["convs"] += int(pd.to_numeric(r.get("attributed_conversions", 0), errors="coerce") or 0)
        for d in sorted(agg):
            if agg[d]["convs"] > 0:
                daily_cpa.append((d, round(agg[d]["spend"] / agg[d]["convs"], 2)))
    return {
        "cpa":         round(spend / conv, 2) if conv > 0 else None,
        "conversions": conv,
        "spend_usd":   spend,
        "daily_cpa":   daily_cpa,
    }


def ttd_cpa_for_deal(df, deal_id, start=None, end=None):
    """Per-LI CPA summary keyed by the GAM/TTD shared **DEAL_ID** — the robust
    join. GAM's report DEAL_ID equals the TTD feed's `deal_id` for our PG
    flights, so this sidesteps every failure mode of the name-token join
    (`cpa_join_key`): RShore↔ILee re-trafficking, the `Casino-Gamblers` hyphen,
    and the GAM-vs-TTD ad-size taxonomies. Same shape as `ttd_cpa_for_li`.
    None when `deal_id` is blank/0, the frame has no `deal_id` column, or no
    rows match the window."""
    if df is None or df.empty or "deal_id" not in df.columns:
        return None
    key = _norm_deal_id(deal_id)
    if not key or key.lower() in {"0", "nan", "none", "<na>"}:
        return None
    df = df[df["deal_id"].map(_norm_deal_id) == key]
    if df.empty:
        return None
    df = _ttd_cpa_window(df, start, end)
    if df.empty:
        return None
    return _ttd_cpa_aggregate(df)


def ttd_cpa_for_li(df, key, start=None, end=None):
    """Aggregate the TTD rows whose ad_group matches `key` (cpa_join_key) into a
    per-LI CPA summary for the line-item drawer:
    ``{cpa, conversions, spend_usd, daily_cpa: [(date, cpa), …]}``. Windowed to
    [start, end] (dates; either may be None). None when `key` is None or no
    matching rows fall in the window. **Name-token fallback** — used only when
    the LI has no `deal_id` (`ttd_cpa_for_deal` is the primary join)."""
    if df is None or df.empty or key is None or "ad_group" not in df.columns:
        return None
    df = _ttd_cpa_window(df.copy(), start, end)
    if df.empty:
        return None
    df = df[df["ad_group"].map(lambda n: cpa_join_key(n) == key)]
    if df.empty:
        return None
    return _ttd_cpa_aggregate(df)


# Active View's own MRC thresholds: 50% of a creative's pixels in view for
# 1 continuous second, or 30% when the creative is larger than 242,500px²
# (Google's "large creative" cutoff — a full-height in-article unit).
AV_LARGE_CREATIVE_PX = 242_500
AV_THRESHOLD_SMALL_PCT = 50
AV_THRESHOLD_LARGE_PCT = 30


def av_threshold_pct(width, height) -> int:
    """The in-view share Active View requires for this creative size."""
    try:
        area = float(width) * float(height)
    except (TypeError, ValueError):
        return AV_THRESHOLD_SMALL_PCT
    return AV_THRESHOLD_LARGE_PCT if area > AV_LARGE_CREATIVE_PX else AV_THRESHOLD_SMALL_PCT


def viewability_mix_adjusted(df, group_col, cell_cols,
                             imp_col="impressions", view_col="viewable_impressions"):
    """Split each group's viewability gap vs the site into MIX and RENDER.

    A bidder can read low on Active View for two very different reasons, and
    the fix is different for each:

    * **mix** — it wins on slots/devices that are inherently less viewable
      (below-the-fold in-article positions, refreshed slots, desktop rails).
      Nothing is broken; it's a yield conversation.
    * **render** — on the *same* slot and device as everyone else it still
      measures worse, which points at how the creative renders (the Mobkoi
      breakout class of problem — see docs/mobkoi_viewability.md).

    Method: for every (group, cell) pair, compare the group's actual viewable
    rate against what the *site* achieves in that same cell, then re-weight to
    the group's own impression mix:

        expected = Σ_cells (group_imps_cell × site_rate_cell) / Σ group_imps

    `expected` is "what this bidder should score given only where it buys".
    So `mix_gap = expected − peers_pct` (placement effect) and
    `render_gap = actual − expected` (bidder-specific effect); the two add up
    to the group's total gap vs its peers. A large negative render_gap on
    decent volume is the signal worth a DOM investigation.

    Every baseline here is leave-one-out — both the per-cell rates and the
    overall `peers_pct` exclude the group being scored. Grading a bidder
    partly against its own bad impressions would leak the render effect into
    the mix term (a bidder alone in one cell would show a positive "mix"
    advantage purely because it dragged the site average down).

    `cell_cols` are the columns defining a comparable cell (typically ad unit
    + device + creative size). Site rates are computed from `df` itself, so
    pass the full population, not a pre-filtered slice. Cells where the site
    has no impressions contribute nothing to `expected` and are reported as
    `uncovered_impressions` — a group living entirely in cells nobody else
    touches can't be mix-adjusted, and saying so beats a fake number.

    Returns a DataFrame, one row per group, sorted by impressions desc.
    """
    cols = [group_col, *cell_cols, imp_col, view_col]
    d = df[cols].copy()
    for c in (imp_col, view_col):
        d[c] = pd.to_numeric(d[c], errors="coerce").fillna(0.0)
    d = d[d[imp_col] > 0]
    if d.empty:
        return pd.DataFrame(columns=[group_col, "impressions", "actual_pct",
                                     "expected_pct", "mix_gap_pp", "render_gap_pp",
                                     "peers_pct", "uncovered_impressions"])

    total_imp = d[imp_col].sum()
    total_view = d[view_col].sum()

    # Per-cell rates EXCLUDING the group being scored, so a bidder that
    # dominates a cell isn't measured against its own broken number.
    cell = d.groupby(list(cell_cols), dropna=False)[[imp_col, view_col]].sum()

    rows = []
    for name, g in d.groupby(group_col, dropna=False):
        gi = g.groupby(list(cell_cols), dropna=False)[[imp_col, view_col]].sum()
        others_imp = cell[imp_col].reindex(gi.index).fillna(0.0) - gi[imp_col]
        others_view = cell[view_col].reindex(gi.index).fillna(0.0) - gi[view_col]
        covered = others_imp > 0
        rate = (others_view[covered] / others_imp[covered])
        weights = gi.loc[covered, imp_col]
        imps = float(g[imp_col].sum())
        views = float(g[view_col].sum())
        expected = float((rate * weights).sum() / weights.sum() * 100.0) if weights.sum() else float("nan")
        actual = views / imps * 100.0
        peer_imp = total_imp - imps
        peers = (total_view - views) / peer_imp * 100.0 if peer_imp > 0 else float("nan")
        rows.append({
            group_col: name,
            "impressions": imps,
            "actual_pct": actual,
            "expected_pct": expected,
            "mix_gap_pp": expected - peers,
            "render_gap_pp": actual - expected,
            "peers_pct": peers,
            "uncovered_impressions": float(gi.loc[~covered, imp_col].sum()),
        })
    out = pd.DataFrame(rows).sort_values("impressions", ascending=False)
    return out.reset_index(drop=True)


# ── Naming / taxonomy standard (AdOps SOP 1.3) ────────────────────────────
# The 14-field campaign + deal name the "Taxonomy Standard" workbook builds:
#   Newsweek_DealType_Vertical_SSP_DSP_HoldingCompany_Agency_Client_Campaign_
#   Geo_MediaType_CPMorIO_Team_Seller
# Token positions are what the rest of the dashboard parses (advertiser =
# token 7, campaign = token 8, floor = token 11), so a name built here has to
# split back into exactly 14 underscore-separated fields.
TAXONOMY_FIELDS = (
    ("site", "Site"), ("deal_type", "Deal type"), ("vertical", "Vertical"),
    ("ssp", "SSP"), ("dsp", "DSP"), ("holding", "Holding company"),
    ("agency", "Agency"), ("client", "Client / advertiser"),
    ("campaign", "Campaign"), ("geo", "Geo"), ("media_type", "Media type"),
    ("cpm_or_io", "CPM or IO"), ("team", "Team"), ("seller", "Seller"),
)
TAXONOMY_SITES = ("Newsweek", "Unconventional")
TAXONOMY_DEAL_TYPES = ("Direct", "PD", "PA", "PG", "House")
TAXONOMY_MEDIA_TYPES = ("Display", "Video", "Interscroller", "Multi")
TAXONOMY_TEAMS = ("Team-USA", "Team-International")
TAXONOMY_REGIONS = ("EMEA", "APAC", "LATAM", "Global")


def taxonomy_clean(value) -> str:
    """One field's value as it goes into the name: trimmed, spaces and
    underscores become hyphens (an underscore would add a field), blank → NA."""
    s = re.sub(r"[\s_]+", "-", str(value or "").strip()).strip("-")
    return s or "NA"


def taxonomy_name(values: dict, line_item: bool = False) -> tuple[str, list[str]]:
    """Build the name from ``values`` (keys from ``TAXONOMY_FIELDS``) and list
    what breaks the standard. The name is always returned so the user can see
    it while fixing the problems. ``line_item`` → field 12 is a NetSuite line
    id (``SO00687-3``) instead of the IO."""
    v = {k: taxonomy_clean(values.get(k)) for k, _ in TAXONOMY_FIELDS}
    name = "_".join(v[k] for k, _ in TAXONOMY_FIELDS)
    p: list[str] = []
    label = dict(TAXONOMY_FIELDS)
    required = ("site", "deal_type", "vertical", "client", "campaign", "geo",
                "media_type", "team", "seller")  # cpm_or_io: its format check below
    for k in required:
        if v[k] == "NA":
            p.append(f"{label[k]} can't be NA.")
    if v["site"] not in TAXONOMY_SITES:
        p.append(f"Site should be one of {', '.join(TAXONOMY_SITES)}.")
    if v["deal_type"] not in TAXONOMY_DEAL_TYPES:
        p.append(f"Deal type should be one of {', '.join(TAXONOMY_DEAL_TYPES)}.")
    if v["media_type"] not in TAXONOMY_MEDIA_TYPES:
        p.append(f"Media type should be one of {', '.join(TAXONOMY_MEDIA_TYPES)}.")
    if v["team"] not in TAXONOMY_TEAMS:
        p.append(f"Team should be one of {', '.join(TAXONOMY_TEAMS)}.")
    direct = v["deal_type"] in ("Direct", "House")
    if direct:
        if v["ssp"] != "NA" or v["dsp"] != "NA":
            p.append("Direct and House names use NA for SSP and DSP.")
        pat = r"SO\d{4,6}-\d+" if line_item else r"SO\d{4,6}"
        if v["deal_type"] == "House" and v["cpm_or_io"] == "NA":
            p.append("CPM or IO can't be NA.")
        elif v["deal_type"] == "Direct" and not re.fullmatch(pat, v["cpm_or_io"]):
            p.append("CPM or IO: a Direct name takes the NetSuite IO, e.g. "
                     + ("SO00687-3 (IO#-row#) for a line item." if line_item else "SO00687."))
    else:
        if v["ssp"] == "NA":
            p.append("A programmatic deal needs its SSP.")
        if not re.fullmatch(r"\$\d+(\.\d{1,2})?", v["cpm_or_io"]):
            p.append("CPM or IO: a programmatic deal takes its CPM floor, e.g. $16.")
    geo = v["geo"]
    codes = geo.split("-")
    if geo not in TAXONOMY_REGIONS and not (
            1 <= len(codes) <= 3 and all(re.fullmatch(r"[A-Z]{2}", c) for c in codes)):
        p.append("Geo: a country code (US), two or three joined by hyphens (US-UK), "
                 "or a region (EMEA, APAC, LATAM, Global) for four or more.")
    if v["seller"] != "NA" and not re.fullmatch(r"[A-Z][A-Za-z]+", v["seller"]):
        p.append("Seller: first initial plus last name, e.g. BRobinson.")
    if name.count("_") != len(TAXONOMY_FIELDS) - 1:  # pragma: no cover - clean() guarantees it
        p.append("The name doesn't split into 14 fields.")
    return name, p


def order_ordinals(order_keys) -> list:
    """``#N`` badges for the rows as displayed: 1, 2, … per order, in row order,
    only when that order has more than one row *in the list given* — so a
    filtered view never shows gaps (#9, #11, #12 with #10 filtered out) and a
    lone line of a big order shows no badge. ``None`` = no badge."""
    keys = list(order_keys)
    counts: dict = {}
    for k in keys:
        counts[k] = counts.get(k, 0) + 1
    seen: dict = {}
    out = []
    for k in keys:
        if k is None or (isinstance(k, float) and math.isnan(k)) or counts[k] < 2:
            out.append(None)
            continue
        seen[k] = seen.get(k, 0) + 1
        out.append(seen[k])
    return out


def floor_breach_summary(rows):
    """The PMP floor-breach banner. ``rows``: dicts with ``ecpm``, ``floor``,
    ``impressions`` (paid). A breach is a deal that *delivered* below its floor
    (a deal with no impressions has no eCPM to speak of and costs nothing, so
    it can't be "worst"). ``left`` = (floor − eCPM) × impressions / 1000, the
    dollars a floor-priced sale would have added. Worst = most dollars left.
    Returns None when nothing breaches, else ``{"n", "left", "worst"}`` with
    ``worst`` the breaching row plus its own ``left``."""
    hits = []
    for r in rows:
        e, f, i = r.get("ecpm"), r.get("floor"), r.get("impressions")
        if None in (e, f, i) or any(isinstance(x, float) and math.isnan(x) for x in (e, f, i)):
            continue
        if i > 0 and e < f:
            hits.append({**r, "left": (f - e) * i / 1000})
    if not hits:
        return None
    worst = max(hits, key=lambda h: h["left"])
    return {"n": len(hits), "left": sum(h["left"] for h in hits), "worst": worst}


def dsp_win_watch(stats, min_share=1.0, rel=0.5):
    """Which DSPs' win rates deserve a look on the Magnite DSP view.

    ``stats``: ``{dsp: (revenue, win_rate_pct)}`` for the date range.
    Only DSPs with *meaningful revenue* count — at least ``min_share`` % of
    total revenue (Roger, 2026-11-28); the long tail of near-zero DSPs isn't
    actionable. A fixed threshold doesn't work for Magnite's win rate: among
    the DSPs that matter it runs ~1–3% (a 10% cut flagged 99 of 102), so a DSP
    is flagged when its win rate is under ``rel`` × the median of the
    meaningful DSPs' win rates.

    Returns ``{"meaningful": [(dsp, revenue, share_pct, win)], sorted by
    revenue, "median": float|None, "cutoff": float|None, "flagged": [dsp]}``."""
    clean = {k: (float(r), float(w)) for k, (r, w) in stats.items()
             if r is not None and w is not None and not (isinstance(w, float) and math.isnan(w))}
    total = sum(r for r, _ in clean.values())
    if total <= 0:
        return {"meaningful": [], "median": None, "cutoff": None, "flagged": []}
    rows = sorted(((k, r, r / total * 100, w) for k, (r, w) in clean.items() if r / total * 100 >= min_share),
                  key=lambda x: -x[1])
    wins = sorted(w for *_, w in rows)
    if not wins:
        return {"meaningful": [], "median": None, "cutoff": None, "flagged": []}
    n = len(wins)
    median = wins[n // 2] if n % 2 else (wins[n // 2 - 1] + wins[n // 2]) / 2
    cutoff = median * rel
    return {"meaningful": rows, "median": median, "cutoff": cutoff,
            "flagged": [k for k, _, _, w in rows if w < cutoff]}


# ── Direct campaign digest (daily adops email) ──────────────────────────

# Thresholds for the daily Direct campaign check email (direct_digest.py).
# Overridable per key through the dashboard setting `direct_digest`. Why each
# number is what it is: docs/digests_and_health_check.md. Conservative on
# purpose: a list ops learns to skim past is worse than no list.
DIGEST_DEFAULTS = {
    "min_flight_days_for_pace": 2,     # pace on a line's first day is noise
    "catchup_days": 3,                 # "catching up" = last N days' average beats the daily need
    "view_drop_pp": 10.0,              # yesterday vs before, percentage points
    "view_min_measurable_1d": 1000,
    "ctr_drop_ratio": 0.5,             # yesterday ≤ half the earlier CTR
    "ctr_min_imps_1d": 10000,
    "ctr_min_prior_pct": 0.05,
    "vcr_drop_pp": 10.0,
    "vcr_min_starts_1d": 1000,
    "landing_flag_pct": 95.0,          # ending soon: flag only if projected under this
    "view_floor_ratio": 0.5,           # lifetime viewability under half the benchmark
    "view_min_measurable_lt": 10000,
    # Active View can't measure creatives that render outside the slot iframe
    # (docs/gam_facts.md), so these formats read ~0% and are never graded.
    "view_skip_formats": ["Interstitial", "Apple News"],
    "ivt_min_monitored": 1000,         # DV ads behind the latest SIVT share
    "ivt_critical_pct": 10.0,          # SIVT is a DV/seller conversation; only extreme is Act today
    # DV's pre-bid keys (ids, vlp) don't apply to Apple News or newsletters
    # (Roger, 2026-12-01). Newsletters have no format of their own, so they're
    # matched by a word in the line-item or order name.
    "dv_targeting_skip_formats": ["Apple News"],
    # Matched ignoring case, spaces, "-" and "_": "AppleNews", "Apple-News" and
    # "Apple News" are one word. An Apple News line's GAM format can read
    # Display, so the name is the reliable signal.
    "dv_targeting_skip_name_words": ["newsletter", "applenews"],
    "gam_window_days": 7,              # creatives / forecast / ASAP: lines starting within this
    "forecast_flag_pct": 90.0,         # GAM forecast swings 10-20 pts early in a flight
    "forecast_late_pct": 95.0,         # ... but in the last N days a shortfall is a makegood
    "forecast_late_days": 10,
    "forecast_critical_pct": 80.0,
    "runout_early_days": 3,            # reaching goal more than this many days before the end
    "escalate_after_runs": 5,          # a Watch item still open this many runs in a row → Act today
    "not_live_statuses": ["Needs creatives", "Inactive", "Draft", "Pending approval",
                          "Disapproved", "Paused", "Paused inventory released"],
}

# The email's sections: what ops has to do, not which metric moved.
DIGEST_SECTIONS = [
    ("fix", "Fix in GAM today",
     "Broken now and fixable in GAM: not delivering, paused or without creatives while live or "
     "about to start, set to deliver as fast as possible, or missing DV's invalid-traffic "
     "avoidance (ids ≠ 1)."),
    ("goal", "Won't deliver as planned",
     "Needs a decision, biggest dollars first. Pace under 90% of target (Act today under 75% when "
     "the last 3 days aren't catching up); or GAM forecast under 90% of goal (95% in the last 10 "
     "days) two days running."),
    ("quality", "Quality drops",
     "A heads-up for the seller or DoubleVerify, not fixable in GAM: viewability or video "
     "completion down 10+ pts yesterday, CTR halved, SIVT 3% or more (Act today over 10%)."),
    ("upcoming", "Starting in the next 7 days",
     "Still time to fix before launch: missing creatives, GAM forecast short of goal, set to "
     "deliver as fast as possible, or no DV invalid-traffic avoidance (ids ≠ 1)."),
]

# Issue kinds, in the order they rank inside a row, with their row label
# and home section (a line that hasn't started yet goes to "upcoming").
DIGEST_KINDS = [
    ("no_delivery", "No delivery", "fix"),
    ("not_live", "Not live", "fix"),
    ("creatives", "Creatives", "fix"),
    ("asap", "ASAP", "fix"),
    ("dv_ids", "DV IVT", "fix"),
    ("overbooked", "Forecast", "goal"),
    ("behind", "Pace", "goal"),
    ("runout", "Runs out early", "goal"),
    ("viewability", "Viewability", "quality"),
    ("ctr", "CTR", "quality"),
    ("vcr", "Completion", "quality"),
    ("ivt", "SIVT", "quality"),
]
KIND_LABEL = {k: label for k, label, _ in DIGEST_KINDS}
KIND_SECTION = {k: sec for k, _, sec in DIGEST_KINDS}
KIND_RANK = {k: n for n, (k, _, _) in enumerate(DIGEST_KINDS)}


def _d(x):
    """A date or None from a date/Timestamp/ISO string."""
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return None
    if isinstance(x, date) and not isinstance(x, pd.Timestamp):
        return x
    try:
        t = pd.to_datetime(x)
    except (TypeError, ValueError):
        return None
    return None if pd.isna(t) else t.date()


def _day(d: date) -> str:
    return f"{d:%a %b} {d.day}"


def _int(x) -> str:
    return f"{x:,.0f}"


def _k(x) -> str:
    """Compact count for the email: 950, 43k, 1.38M."""
    x = float(x)
    if abs(x) >= 1e6:
        return f"{x / 1e6:.2f}M"
    if abs(x) >= 1e4:
        return f"{x / 1e3:.0f}k"
    if abs(x) >= 1e3:
        return f"{x / 1e3:.1f}k"
    return f"{x:,.0f}"


def _usd(x) -> str:
    return f"${x / 1000:,.1f}k" if x >= 10_000 else f"${x:,.0f}"


def zero_delivery_run(row: dict, data_day: date, start=None, max_days: int = 7) -> int:
    """Consecutive days, ending on ``data_day`` (= the ``_1d`` column), with no
    impressions, counting only days on or after the line's start. A missing
    day column counts as zero (GAM reports no row for a line that served
    nothing)."""
    run = 0
    for n in range(1, max_days + 1):
        day = data_day - timedelta(days=n - 1)
        if start is not None and day < start:
            break
        v = _num(row.get(f"impressions_{n}d"))
        if not math.isnan(v) and v > 0:
            break
        run += 1
    return run


def recent_daily_rate(row: dict, data_day: date, start=None, days: int = 3) -> float | None:
    """Average daily impressions over the last ``days`` days of the flight
    (fewer if it started more recently). None before the first day."""
    vals = []
    for n in range(1, days + 1):
        day = data_day - timedelta(days=n - 1)
        if start is not None and day < start:
            break
        v = _num(row.get(f"impressions_{n}d"))
        vals.append(0.0 if math.isnan(v) else v)
    return sum(vals) / len(vals) if vals else None


def account_manager_for(seller, ae_names: dict, account_managers: dict) -> str | None:
    """The AM who owns a seller's campaigns (the dashboard's Manager filter
    mapping: AE code → display name in ``ae_names``, AE code → AM in
    ``account_managers``). None = unassigned."""
    if not seller or (isinstance(seller, float) and math.isnan(seller)):
        return None
    by_name = {(ae_names or {}).get(code, code): am for code, am in (account_managers or {}).items() if am}
    return by_name.get(str(seller))


def direct_line_issues(row: dict, data_day: date, rules: dict | None = None) -> list[dict]:
    """What a Direct line item needs looked at, for the daily adops email.

    ``row`` is one line of the Campaigns view's prepared frame (next/api
    campaigns._build: GAM columns plus pace/view/ctr/vcr/sivt bands and the
    lifetime-minus-yesterday "prior" values), optionally with ``gam`` (a live
    GAM read, see gam_line_issues). ``data_day`` is the latest full day in the
    data (yesterday, ET).

    Returns ``[{kind, section, severity, text, value, sub, detail, usd}]`` in
    DIGEST_KINDS order: severity "critical" (act today) or "watch"; ``usd`` is
    the dollars at risk where that means something (else None);
    ``confirm`` = True marks an issue that only counts if it was also there
    on the previous run (the GAM forecast). Pure: no I/O, no clock."""
    r = {**DIGEST_DEFAULTS, **(rules or {})}
    out: list[dict] = []
    status = str(row.get("status") or "")
    start, end = _d(row.get("start_date")), _d(row.get("end_date"))
    goal = _num(row.get("impressions_goal"))
    lt = _num(row.get("lifetime_impressions_delivered"))
    lt = 0.0 if math.isnan(lt) else lt
    cpm = _num(row.get("cpm_rate"))
    has_goal = not math.isnan(goal) and goal > 0
    goal_met = has_goal and lt >= goal
    sponsor = str(row.get("line_item_type") or "").upper() == "SPONSORSHIP"
    # The email lands the morning after the data day, so a line whose last day
    # was the data day (or earlier) is over: nothing left to act on in GAM.
    in_flight = start is not None and start <= data_day and (end is None or end > data_day)
    today = data_day + timedelta(days=1)
    not_started = start is not None and start > data_day
    gam = row.get("gam") or {}
    asap = (str(gam.get("delivery_rate") or "") == "AS_FAST_AS_POSSIBLE"
            and "asap" not in str(gam.get("notes") or "").lower())

    def money(imps):
        return None if math.isnan(cpm) or imps is None else max(imps, 0) * cpm / 1000

    def add(kind, severity, text, value=None, sub=None, detail=None, usd=None, confirm=False, section=None):
        """text: the full sentence (plain-text email). value/sub/detail: the
        headline number, its caption, and the rest of the sentence (HTML)."""
        out.append({"kind": kind, "severity": severity, "text": text, "value": value, "sub": sub,
                    "detail": detail or text, "usd": usd, "confirm": confirm,
                    "section": "upcoming" if (not_started and start > today) else (section or KIND_SECTION[kind])})

    # DV pre-bid safeguards read from the line's GAM targeting (gam_checks):
    # "ivt_avoidance" — targets ids ≠ 1 (DV Invalid Traffic Avoidance) on
    # every branch; "vlp_floor" — lowest DV Viewability Level Prediction
    # (vlp, 0-10) it requires, None = not targeted. Absent = not read.
    dv_read = "ivt_avoidance" in gam
    squash = lambda x: re.sub(r"[\s_\-]+", "", str(x or "")).lower()  # noqa: E731
    names = squash(row.get("line_item_name")) + " " + squash(row.get("order_name"))
    newsletter = "newsletter" in names
    dv_applies = (str(row.get("ad_format") or "") not in r["dv_targeting_skip_formats"]
                  and not any(squash(w) in names for w in r["dv_targeting_skip_name_words"]))

    # Not set to deliver: running, or starting today/tomorrow, but GAM's
    # status says it can't serve.
    starting_soon = start is not None and data_day < start <= today
    # A line paused mid-flight that served nothing all week was parked on
    # purpose; only a recent pause (or one before launch) is news.
    parked = status == "Paused" and in_flight and zero_delivery_run(row, data_day, None) >= 7
    if status in r["not_live_statuses"] and (in_flight or starting_soon) and not goal_met and not parked:
        when = f"it starts {_day(start)}" if starting_soon else "it is mid-flight"
        add("not_live", "watch" if (status == "Paused" and in_flight) else "critical",
            f"GAM status is “{status}” but {when}",
            value="Off", sub="in GAM", detail=f"“{status}” in GAM, but {when}")

    # No delivery: running, should be serving, served nothing.
    if in_flight and status not in r["not_live_statuses"] and status != "Completed" and not goal_met:
        run = zero_delivery_run(row, data_day, start)
        if run:
            never = lt <= 0
            if never:
                text = detail = f"Nothing served since it started {_day(start)}"
            elif run == 1:
                text = detail = f"Nothing served on {_day(data_day)}"
            else:
                since = data_day - timedelta(days=run - 1)
                text = detail = f"Nothing served since {_day(since)} ({run} days)"
            add("no_delivery", "critical" if (never or run >= 2) else "watch", text,
                value=f"{run}d" if not never else "0", sub="no delivery" if not never else "ever",
                detail=detail)

    # Pace (backward-looking), judged on the last few days, not one.
    p = _num(row.get("pacing_pct"))
    days_in = (data_day - start).days + 1 if start else 0
    graded = has_goal and not sponsor and not goal_met and in_flight
    days_left = (end - data_day).days if end else None  # days after the data day
    rate = recent_daily_rate(row, data_day, start, r["catchup_days"]) or 0.0
    band_ = row.get("pace_band")
    if graded and not math.isnan(p) and days_in >= r["min_flight_days_for_pace"] and band_ in ("red", "amber"):
        bits = [f"{_k(lt)} of {_k(goal)}"]
        catching_up, short = False, None
        if days_left and days_left > 0:
            need = (goal - lt) / days_left
            catching_up = rate >= need
            short = goal - lt - rate * days_left
            bits.append(f"needs {_k(need)}/day, averaging {_k(rate)}" + (" — catching up" if catching_up else ""))
        if end:
            bits.append(f"ends {_day(end)}")
        usd = money(short) if short and short > 0 else None
        if usd:
            bits.append(f"~{_usd(usd)} at risk")
        add("behind", "critical" if band_ == "red" and not catching_up else "watch",
            f"Pacing {p:.0f}% · " + " · ".join(bits), value=f"{p:.0f}%", sub="pace",
            detail=" · ".join(bits), usd=usd)
    elif graded and days_left and days_in >= r["min_flight_days_for_pace"]:
        proj = landing_projection(goal, lt, rate, days_left)
        if proj and landing_at_risk(days_left, proj["projected_pct"], threshold_pct=r["landing_flag_pct"]):
            usd = money(proj["short"])
            add("behind", "watch",
                f"Ends {_day(end)} — at the recent rate it lands at {proj['projected_pct']:.0f}% of goal",
                value=f"{proj['projected_pct']:.0f}%", sub="projected",
                detail=f"Ends {_day(end)} · at {_k(rate)}/day ~{_k(proj['short'])} short"
                       + (f" · ~{_usd(usd)} at risk" if usd else ""), usd=usd)

    # Delivering too fast: the setting (ASAP) or the arithmetic (runs out early).
    # GAM paces EVENLY and FRONTLOADED lines itself (it slows them near the
    # end), so straight-line arithmetic says "runs out early" for lines that
    # won't. It only means something when GAM isn't pacing: ASAP (its own
    # check, below) or a setting we couldn't read.
    paced_by_gam = str(gam.get("delivery_rate") or "") in ("EVENLY", "FRONTLOADED")
    runout = None
    if graded and end and rate > 0 and not paced_by_gam:
        reach = data_day + timedelta(days=math.ceil((goal - lt) / rate))
        early = (end - reach).days
        if early > r["runout_early_days"]:
            runout = (reach, early)
    window_ok = start is not None and start <= data_day + timedelta(days=r["gam_window_days"]) \
        and (end is None or end > data_day)
    if asap and has_goal and not sponsor and not goal_met and window_ok:
        tail = (f" · at {_k(rate)}/day it reaches goal {_day(runout[0])}, {runout[1]} days before it ends"
                if runout else "")
        add("asap", "critical", "Set to deliver as fast as possible — it will use up its goal early" + tail,
            value="ASAP", sub="delivery", detail="Delivery set to “As fast as possible”" + tail)
    elif runout:
        setting = ""
        add("runout", "watch",
            f"At {_k(rate)}/day it reaches goal {_day(runout[0])}, {runout[1]} days before it ends {_day(end)}",
            value=f"{runout[0]:%b} {runout[0].day}", sub="hits goal",
            detail=f"At {_k(rate)}/day{setting} it reaches goal {runout[1]} days before it ends {_day(end)}, "
                   "then stops serving")

    # Quality: a sharp drop yesterday, or lifetime far below benchmark.
    def drop_pp(num, den, prior, min_den, pp):
        n, d = _num(row.get(num)), _num(row.get(den))
        pr = _num(prior)
        if math.isnan(n) or math.isnan(d) or d < min_den or math.isnan(pr):
            return None
        y = n / d * 100
        return (y, pr) if pr - y >= pp else None

    v, vt = _num(row.get("viewability")), row.get("view_target")
    # Active View can't measure an email open either: newsletters aren't graded.
    view_ok = (in_flight and str(row.get("ad_format") or "") not in r["view_skip_formats"]
               and not newsletter)
    dv_ = drop_pp("viewable_imps_1d", "measurable_imps_1d", row.get("view_prior"),
                  r["view_min_measurable_1d"], r["view_drop_pp"])
    def vlp_note():
        """Is DV's viewability prediction targeting (vlp) on? Missing = a GAM fix."""
        if not dv_read:
            return "", None, "couldn't read the line's DV targeting"
        floor = gam.get("vlp_floor")
        if floor is None:
            return (" · no DV viewability targeting (vlp) on the line — add it in GAM", "fix",
                    "no DV Viewability Level Prediction (vlp) targeting")
        return f" · DV viewability targeting already on (vlp ≥ {floor})", None, f"vlp ≥ {floor} already targeted"

    if view_ok and (dv_ or (vt and not math.isnan(v) and v < float(vt) * r["view_floor_ratio"]
                            and _num(row.get("lifetime_measurable_imps")) >= r["view_min_measurable_lt"])):
        tail, sec, why = vlp_note()
        if dv_:
            add("viewability", "watch", f"Viewability fell to {dv_[0]:.0f}% yesterday (was {dv_[1]:.0f}%); {why}",
                value=f"{dv_[0]:.0f}%", sub=f"was {dv_[1]:.0f}%",
                detail=f"Viewability down {dv_[1] - dv_[0]:.0f} pts yesterday{tail}", section=sec)
        else:
            add("viewability", "watch", f"Viewability {v:.0f}% (benchmark {float(vt):.0f}%); {why}",
                value=f"{v:.0f}%", sub=f"bench {float(vt):.0f}%",
                detail=f"Viewability under half the benchmark, lifetime{tail}", section=sec)

    ci, cc, cp = _num(row.get("impressions_1d")), _num(row.get("clicks_1d")), _num(row.get("ctr_prior"))
    if (in_flight and not math.isnan(ci) and ci >= r["ctr_min_imps_1d"] and not math.isnan(cc)
            and not math.isnan(cp) and cp >= r["ctr_min_prior_pct"]
            and cc / ci * 100 <= cp * r["ctr_drop_ratio"]):
        add("ctr", "watch", f"CTR fell to {cc / ci * 100:.2f}% yesterday (was {cp:.2f}%)",
            value=f"{cc / ci * 100:.2f}%", sub=f"was {cp:.2f}%",
            detail=f"CTR halved yesterday · {_int(cc)} clicks on {_k(ci)}")

    if row.get("is_video"):
        dvc = drop_pp("video_completes_1d", "video_starts_1d", row.get("vcr_prior"),
                      r["vcr_min_starts_1d"], r["vcr_drop_pp"])
        if in_flight and dvc:
            add("vcr", "watch", f"Completion rate fell to {dvc[0]:.0f}% yesterday (was {dvc[1]:.0f}%)",
                value=f"{dvc[0]:.0f}%", sub=f"was {dvc[1]:.0f}%", detail=f"Completion down {dvc[1] - dvc[0]:.0f} pts yesterday")

    s = _num(row.get("sivt"))
    mon = _num(row.get("ivt_monitored"))
    if (in_flight and row.get("sivt_band") == "red" and not math.isnan(s)
            and (math.isnan(mon) or mon >= r["ivt_min_monitored"])):
        if dv_read and dv_applies and not gam.get("ivt_avoidance"):
            # The one IVT problem ops can fix in GAM: DV's avoidance key is off.
            add("ivt", "critical", f"Sophisticated invalid traffic {s:.1f}% and the line doesn't target "
                "ids ≠ 1 (DV Invalid Traffic Avoidance)", value=f"{s:.1f}%", sub="SIVT",
                detail="SIVT (DoubleVerify) · the line doesn't target ids ≠ 1 (DV Invalid Traffic Avoidance) "
                       "— add it in GAM", section="fix")
        else:
            on = ("" if not dv_applies else
                  " · DV IVT avoidance (ids ≠ 1) already on — raise with DoubleVerify / the seller"
                  if dv_read else " · couldn't read the line's DV targeting")
            add("ivt", "critical" if s >= r["ivt_critical_pct"] else "watch",
                f"Sophisticated invalid traffic {s:.1f}% (DoubleVerify)" + on.replace(" · ", "; "),
                value=f"{s:.1f}%", sub="SIVT", detail="Sophisticated invalid traffic (DoubleVerify)" + on)

    # Every line DV applies to should avoid invalid traffic up front (Roger,
    # 2026-12-01), not just the ones already showing it. A line already
    # flagged for SIVT says this in its own row.
    if (dv_read and dv_applies and not gam.get("ivt_avoidance") and window_ok and not goal_met
            and not any(i["kind"] == "ivt" for i in out)):
        add("dv_ids", "critical", "Doesn't target ids ≠ 1 (DV Invalid Traffic Avoidance) — add it in GAM",
            value="ids", sub="not set", detail="No DV Invalid Traffic Avoidance (ids ≠ 1) in the targeting")

    if gam:
        for i in gam_line_issues(gam, row, data_day, r):
            if i["kind"] == "creatives" and status == "Needs creatives":
                continue  # the not-live row already says it
            add(**{k: i[k] for k in ("kind", "severity", "text", "value", "sub", "detail")},
                usd=i.get("usd"), confirm=i.get("confirm", False))

    return sorted(out, key=lambda x: KIND_RANK[x["kind"]])


def _size(w, h) -> str:
    return f"{int(w)}x{int(h)}"


def creative_gaps(placeholders: list[dict], licas: list[dict]) -> dict:
    """Which of a line's expected sizes have no active creative.

    ``placeholders``: [{w, h, size_type}] (GAM creativePlaceholders).
    ``licas``: [{status, sizes: [(w, h)]}] — sizes are the LICA's override
    sizes, else the creative's own size. Native and 1x1 (out-of-page /
    interstitial) placeholders can't be matched by pixel size, so for them
    any active creative counts.

    Returns {"active": n, "inactive": n, "missing": ["728x90", …]}."""
    active = [x for x in licas if str(x.get("status")) == "ACTIVE"]
    have = {_size(w, h) for x in active for (w, h) in (x.get("sizes") or [])}
    missing = []
    for p in placeholders:
        sz = _size(p["w"], p["h"])
        loose = str(p.get("size_type") or "") in ("NATIVE", "IGNORED") or sz == "1x1"
        if (loose and active) or sz in have:
            continue
        if sz not in missing:
            missing.append(sz)
    return {"active": len(active), "inactive": len(licas) - len(active), "missing": missing}


def gam_line_issues(gam: dict, row: dict, data_day: date, rules: dict | None = None) -> list[dict]:
    """Issues from a live GAM read of one line (direct_digest.gam_checks):
    creatives and the delivery forecast. ``gam`` = {placeholders, licas,
    video, skip_inventory_check, delivery_rate, notes, forecast: {predicted,
    delivered} | None}. Only lines not yet over and starting within
    ``gam_window_days``. Forecast issues carry ``confirm`` (two days running)."""
    r = {**DIGEST_DEFAULTS, **(rules or {})}
    out = []
    start, end = _d(row.get("start_date")), _d(row.get("end_date"))
    if start is None or (end is not None and end <= data_day) or start > data_day + timedelta(days=r["gam_window_days"]):
        return out
    soon = start <= data_day + timedelta(days=1)  # running, or starts today
    when = "it is running" if start <= data_day else f"it starts {_day(start)}"

    g = creative_gaps(gam.get("placeholders") or [], gam.get("licas") or [])
    if "licas" not in gam:  # the read didn't cover creatives: say nothing about them
        pass
    elif g["active"] == 0:
        extra = f" ({g['inactive']} inactive)" if g["inactive"] else ""
        out.append({"kind": "creatives", "severity": "critical" if soon else "watch",
                    "text": f"No active creatives{extra} and {when}",
                    "value": "0", "sub": "creatives", "detail": f"No active creative{extra}"})
    elif g["missing"] and not gam.get("video"):
        sizes = ", ".join(g["missing"])
        out.append({"kind": "creatives", "severity": "watch",
                    "text": f"No active creative for {sizes}",
                    "value": str(len(g["missing"])), "sub": "sizes empty",
                    "detail": f"No active creative for {sizes}"})

    f = gam.get("forecast") or {}
    goal, cpm = _num(row.get("impressions_goal")), _num(row.get("cpm_rate"))
    sponsor = str(row.get("line_item_type") or "").upper() == "SPONSORSHIP"
    pred, done = _num(f.get("predicted")), _num(f.get("delivered"))
    if (f and not sponsor and not gam.get("skip_inventory_check") and not math.isnan(goal) and goal > 0
            and not math.isnan(pred)):
        done = 0.0 if math.isnan(done) else done
        pct = (done + pred) / goal * 100
        late = end is not None and (end - data_day).days <= r["forecast_late_days"]
        if pct < (r["forecast_late_pct"] if late else r["forecast_flag_pct"]):
            short = goal - done - pred
            usd = None if math.isnan(cpm) else short * cpm / 1000
            out.append({"kind": "overbooked",
                        "severity": "critical" if (pct < r["forecast_critical_pct"] and soon) else "watch",
                        "text": f"GAM forecasts {pct:.0f}% of goal (~{_int(short)} short) — "
                                "overbooked or targeting too narrow",
                        "value": f"{pct:.0f}%", "sub": "forecast",
                        "detail": f"GAM forecast ~{_k(short)} short"
                                  + (f" (~{_usd(usd)})" if usd else "") + " · overbooked or targeting too narrow",
                        "usd": usd, "confirm": True})
    return out


# ── Digest rows: merge per line, add day-to-day memory ──────────────────

def issue_streaks(today: set, history: dict) -> dict:
    """``today``: {(line_id, kind)} flagged now. ``history``: {run_day:
    {(line_id, kind)}} from earlier runs (any days, weekends skipped
    naturally). Returns {key: n} — 1 = new today, n = flagged on this run
    and the n-1 runs before it without a gap."""
    days = sorted(history, reverse=True)
    out = {}
    for key in today:
        n = 1
        for d in days:
            if key in history[d]:
                n += 1
            else:
                break
        out[key] = n
    return out


def digest_rows(found: list[dict], history: dict, live_ids: set | None = None,
                changes: dict | None = None, rules: dict | None = None) -> dict:
    """Shape the email: one row per (section, line), its issues merged.

    ``found``: [{row, issues}] from direct_line_issues. ``history``: as for
    issue_streaks. Issues marked ``confirm`` are dropped unless the previous
    run also had them (a one-day forecast dip is noise). ``live_ids``: lines
    still running or upcoming — a line that simply ended isn't "fixed".

    Returns {"sections": [(key, title, help, [row…])], "new": n, "open": n,
    "fixed": [line_id…], "first_run": bool} where a row is {row, issues,
    severity, streak, escalated, changes, usd, no_charge}. A Watch row open
    ``escalate_after_runs`` runs in a row is escalated to Act today: an
    ignored problem keeps getting louder, not quieter. ``changes``: {line_id:
    ["status Paused → Delivering", …]} from snapshot_changes. Inside a
    section: Act today first, then dollars at risk, paid before no-charge."""
    esc = int((rules or {}).get("escalate_after_runs") or DIGEST_DEFAULTS["escalate_after_runs"])
    changes = changes or {}
    prev = history[max(history)] if history else set()
    kept = []
    for f in found:
        lid = str(f["row"].get("line_item_id"))
        issues = [i for i in f["issues"] if not i.get("confirm") or (lid, i["kind"]) in prev]
        if issues:
            kept.append({"row": f["row"], "issues": issues, "lid": lid})
    keys = {(f["lid"], i["kind"]) for f in kept for i in f["issues"]}
    streak = issue_streaks(keys, history)
    rows: dict[str, list] = {k: [] for k, _, _ in DIGEST_SECTIONS}
    line_streak: dict[str, int] = {}
    for f in kept:
        by_sec: dict[str, list] = {}
        for i in f["issues"]:
            by_sec.setdefault(i["section"], []).append(i)
        for sec, issues in by_sec.items():
            st = max(streak[(f["lid"], i["kind"])] for i in issues)
            usds = [i["usd"] for i in issues if i.get("usd")]
            cpm = _num(f["row"].get("cpm_rate"))
            crit = any(i["severity"] == "critical" for i in issues)
            rows[sec].append({"row": f["row"], "issues": issues, "streak": st,
                              "severity": "critical" if (crit or st >= esc) else "watch",
                              "escalated": not crit and st >= esc,
                              "changes": changes.get(f["lid"], []),
                              "usd": max(usds) if usds else 0.0, "no_charge": cpm == 0})
        line_streak[f["lid"]] = max(streak[(f["lid"], i["kind"])] for i in f["issues"])
    for sec in rows:
        rows[sec].sort(key=lambda x: (x["severity"] != "critical", x["no_charge"], -x["usd"], -x["streak"]))
    flagged_now = {f["lid"] for f in kept}
    fixed = {lid for lid, _ in prev} - flagged_now
    if live_ids is not None:
        fixed &= {str(x) for x in live_ids}
    return {"sections": [(k, t, h, rows[k]) for k, t, h in DIGEST_SECTIONS if rows[k]],
            "new": sum(1 for s in line_streak.values() if s == 1),
            "open": sum(1 for s in line_streak.values() if s > 1),
            "fixed": sorted(fixed), "first_run": not history, "lines": len(kept)}


# What the email remembers about each line's GAM setup between runs.
SNAPSHOT_FIELDS = [("status", "status"), ("start", "start"), ("end", "end"), ("goal", "goal"),
                   ("priority", "priority"), ("delivery_rate", "delivery"), ("active_creatives", "active creatives"),
                   ("sizes", "sizes with creatives"), ("ivt_avoidance", "DV IVT avoidance (ids ≠ 1)"),
                   ("vlp_floor", "DV viewability targeting (vlp ≥)"), ("targeting", "targeting")]


def gam_snapshot(gam: dict) -> dict:
    """The comparable part of a live GAM read (direct_digest.gam_checks)."""
    licas = gam.get("licas") or []
    active = [x for x in licas if str(x.get("status")) == "ACTIVE"]
    return {"status": gam.get("status"), "start": gam.get("start"), "end": gam.get("end"),
            "goal": gam.get("goal"), "priority": gam.get("priority"),
            "delivery_rate": gam.get("delivery_rate"), "active_creatives": len(active),
            "sizes": ",".join(sorted({_size(w, h) for x in active for (w, h) in (x.get("sizes") or [])})),
            "ivt_avoidance": ("on" if gam["ivt_avoidance"] else "off") if "ivt_avoidance" in gam else None,
            "vlp_floor": (gam.get("vlp_floor") if gam.get("vlp_floor") is not None else "off")
            if "ivt_avoidance" in gam else None,
            "targeting": gam.get("targeting_hash"), "modified": gam.get("modified")}


# Said when GAM shows an edit but none of SNAPSHOT_FIELDS moved.
UNTRACKED_EDIT = "Dates, goal, creatives and targeting are unchanged."


def _friendly_date(v) -> str:
    try:
        t = pd.Timestamp(v)
    except (ValueError, TypeError):
        return str(v)
    return f"{t:%b} {t.day}"


def _friendly_value(key: str, v) -> str:
    if v in (None, ""):
        return "none"
    if key in ("start", "end"):
        return _friendly_date(v)
    if key in ("status", "delivery_rate"):
        return str(v).replace("_", " ").capitalize()
    return str(v)


def snapshot_changes(prev: dict | None, cur: dict | None) -> list[str]:
    """Plain-English differences between two gam_snapshot()s of one line:
    ["status Paused → Delivering", "end date Dec 15 → Dec 31", …]. Every
    change is reported, helpful or not — the email says what was done and
    lets the still-open flag say whether it worked."""
    if not prev or not cur:
        return []
    out = []
    for key, label in SNAPSHOT_FIELDS:
        a, b = prev.get(key), cur.get(key)
        if a == b or (a in (None, "") and b in (None, "")):
            continue
        if key == "targeting":
            out.append("targeting edited")
        elif key == "goal" and isinstance(a, (int, float)) and isinstance(b, (int, float)):
            out.append(f"goal {_k(a)} → {_k(b)}")
        elif key == "ivt_avoidance":
            out.append(f"DV IVT avoidance turned {b}")
        elif key == "vlp_floor":
            if a in (None, "", "off"):
                out.append(f"DV viewability targeting added (vlp ≥ {b})")
            elif b in (None, "", "off"):
                out.append("DV viewability targeting removed")
            else:
                out.append(f"DV viewability targeting vlp ≥ {a} → {b}")
        else:
            out.append(f"{_FRIENDLY_LABEL.get(key, label)} {_friendly_value(key, a)} → {_friendly_value(key, b)}")
    if not out and prev.get("modified") != cur.get("modified") and cur.get("modified"):
        out.append(UNTRACKED_EDIT)
    return out


_FRIENDLY_LABEL = {"start": "start date", "end": "end date", "delivery_rate": "pacing",
                   "active_creatives": "active creatives", "sizes": "creative sizes"}


def _person(name: str) -> str:
    """GAM display names carry the team: "Newsweek - AdOps - Gloria Lopez" → "Gloria Lopez"."""
    return name.rsplit(" - ", 1)[-1].strip() or name


def _join_names(names: list[str]) -> str:
    if len(names) > 3:
        names = names[:2] + [f"{len(names) - 2} others"]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def describe_change(diffs: list[str], events: list[dict] | None, tz=None) -> str | None:
    """One plain-English sentence for a row's "changed in GAM" note, e.g.
    "Gloria Lopez edited this line in GAM on Wed at 2:10 PM: end date Dec 15 → Dec 31.".

    ``diffs``: snapshot_changes output (what changed). ``events``: GAM change
    log entries for the line since the last run, [{when: ISO-8601, who: name
    | None, op}] (who changed it; the log has no field-level detail). Either
    may be empty. None when there's nothing to say."""
    events = [e for e in (events or []) if e.get("when")]
    who, last = [], None
    for e in sorted(events, key=lambda e: e["when"]):
        if e.get("who") and _person(e["who"]) not in who:
            who.append(_person(e["who"]))
        last = e["when"]
    if not diffs and not events:
        return None
    head = (_join_names(who) + " edited this line in GAM") if who else "Edited in GAM"
    if last:
        t = pd.Timestamp(last)
        if tz is not None:
            t = t.tz_convert(tz) if t.tzinfo else t.tz_localize("UTC").tz_convert(tz)
        hour = t.hour % 12 or 12
        head += f" on {t:%a} at {hour}:{t:%M} {'AM' if t.hour < 12 else 'PM'}"
    if not who and not last:
        head += " since the last email"
    if len(events) > 1:
        head += f" ({len(events)} edits)"
    real = [d for d in diffs if d != UNTRACKED_EDIT]
    return f"{head}: " + ", ".join(real) + "." if real else f"{head}. {UNTRACKED_EDIT}"



# ── DV pre-bid targeting in a GAM custom-targeting tree ─────────────────
# Tree shape (direct_digest._tree): {"logic": "OR"|"AND", "children": [...]}
# or a leaf {"key": key_id, "op": "IS"|"IS_NOT", "vals": [value_id, ...]}.
# GAM serves a line when ANY top-level OR branch matches, so a safeguard is
# only "on" if every branch carries it.

def _branches(tree) -> list:
    if not tree:
        return []
    if tree.get("logic") == "OR":
        return tree.get("children") or []
    return [tree]


def _leaves(node) -> list:
    if not node:
        return []
    if "key" in node:
        return [node]
    return [x for ch in (node.get("children") or []) for x in _leaves(ch)]


def ids_excluded(tree, ids_key, v1, v0=None) -> bool:
    """True if every branch targets ids IS NOT 1 (or ids IS 0 only)."""
    def ok(leaf):
        vals = {str(v) for v in leaf.get("vals") or []}
        return str(leaf.get("key")) == str(ids_key) and (
            (leaf.get("op") == "IS_NOT" and str(v1) in vals)
            or (v0 is not None and leaf.get("op") == "IS" and vals == {str(v0)}))
    br = _branches(tree)
    return bool(br) and all(any(ok(lf) for lf in _leaves(b)) for b in br)


def vlp_floor(tree, vlp_key, names: dict):
    """Lowest DV Viewability Level Prediction level (vlp IS …) the line
    requires across every branch, or None if any branch doesn't target vlp.
    ``names``: {value_id: "0".."10"}."""
    floors = []
    for b in _branches(tree):
        lv = [int(names[str(v)]) for lf in _leaves(b)
              if str(lf.get("key")) == str(vlp_key) and lf.get("op") == "IS"
              for v in (lf.get("vals") or []) if str(names.get(str(v), "")).isdigit()]
        if not lv:
            return None
        floors.append(min(lv))
    return min(floors) if floors else None


# ── OpenSincera: user-ID (UID) modules ───────────────────────────────────
# Prebid user-ID submodules are named "<vendor>IdSystem" (id5IdSystem,
# uid2IdSystem, sharedIdSystem, ...). OpenSincera's module list and a
# publisher's tech_stack both carry those names, so the suffix identifies them
# whatever the category label or JSON layout is.
_UID_RE = re.compile(r"^[A-Za-z0-9_]+IdSystem$")


def is_user_id_module(name, category=None) -> bool:
    """True for a Prebid user-ID module (by name, or a 'user id' category)."""
    if isinstance(name, str) and _UID_RE.match(name.strip()):
        return True
    c = re.sub(r"[\s_-]", "", str(category or "")).lower()
    return c in ("id", "userid", "userids", "useridmodule", "useridmodules", "identity")  # OpenSincera uses "id"


def uid_label(name: str) -> str:
    """'id5IdSystem' → 'id5'; leaves other names alone."""
    n = str(name).strip()
    return n[: -len("IdSystem")] if n.endswith("IdSystem") and len(n) > len("IdSystem") else n


def user_id_modules(tech_stack) -> list[str]:
    """Sorted user-ID module names found anywhere in a publisher's tech_stack
    (JSON text or parsed). Empty when there is none or it can't be read."""
    import json
    v = tech_stack
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except ValueError:
            v = re.findall(r"[A-Za-z0-9_]+IdSystem", v)
    found: set[str] = set()

    def walk(x):
        if isinstance(x, dict):
            for k, y in x.items():
                walk(k)
                walk(y)
        elif isinstance(x, (list, tuple, set)):
            for y in x:
                walk(y)
        elif isinstance(x, str) and _UID_RE.match(x.strip()):
            found.add(x.strip())
    walk(v)
    return sorted(found)


# ── OpenSincera: competitor tech stack ───────────────────────────────────
# A publisher record's tech_stack is {category: [vendor, ...]}. Categories in
# display order, with a label and what the category means.
TECH_STACK_CATEGORIES = [
    ("identity_providers", "Identity (user IDs)", "User-ID / identity providers whose IDs the site passes to buyers."),
    ("wrappers", "Header bidding wrappers", "Header-bidding wrappers on the page (Prebid.js builds, Amazon APS, OpenWrap, …)."),
    ("ad_servers", "Ad servers & monetisation", "Ad servers and monetisation vendors (GAM, native/recirculation widgets, outstream)."),
    ("audience", "Audience, data & verification", "Audience/data platforms (DMP/CDP) and verification vendors (DV, IAS)."),
    ("video_players", "Video players", "Video players detected on the page."),
    ("technical_sales_houses", "Sales houses / managed services", "Third parties that run the site's ad stack or sell it."),
    ("analytics", "Analytics", "Audience analytics and experimentation tools."),
    ("auth", "Sign-in", "Login / authentication providers."),
    ("survey", "Surveys", "Survey and feedback tools."),
    ("affiliate", "Affiliate", "Affiliate-commerce programmes."),
    ("encrypted_signals", "Encrypted signals", "Google Encrypted Signals (ESP) providers."),
]
TECH_CATEGORY_LABEL = {k: lab for k, lab, _ in TECH_STACK_CATEGORIES}
TECH_CATEGORY_HELP = {k: h for k, _, h in TECH_STACK_CATEGORIES}

# OpenSincera reports wrappers by their JS global; name the known ones.
WRAPPER_LABELS = {
    "pbjs": "Prebid.js",
    "amz_aps": "Amazon APS (TAM/UAM)",
    "owpbjs": "PubMatic OpenWrap (Prebid)",
    "[MagniteDM]pbjs": "Magnite Demand Manager (Prebid)",
    "[Media.net]pbjs": "Media.net (Prebid)",
    "media.net": "Media.net",
}


def tech_vendor_label(category: str, vendor: str) -> str:
    v = str(vendor).strip()
    return WRAPPER_LABELS.get(v, v) if category == "wrappers" else v


def parse_tech_stack(value) -> dict[str, list[str]]:
    """tech_stack JSON (text or dict) → {category: sorted vendor labels}.
    Anything unreadable gives {}."""
    import json
    v = value
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except ValueError:
            return {}
    if not isinstance(v, dict):
        return {}
    out: dict[str, list[str]] = {}
    for cat, vendors in v.items():
        if isinstance(vendors, (list, tuple)):
            names = sorted({tech_vendor_label(cat, x) for x in vendors if isinstance(x, str) and x.strip()},
                           key=str.lower)
            out[str(cat)] = names
    return out


def tech_stack_matrix(stacks: dict[str, dict[str, list[str]]], focus: str) -> list[dict]:
    """One row per (category, vendor) across publishers.

    ``stacks`` maps a publisher key (domain) to its parsed tech stack; ``focus``
    is Newsweek's key. Each row: category, vendor, users (sorted keys), peers
    (count excluding focus), focus (bool). Sorted by category order, then
    most-used first."""
    order = {k: i for i, (k, _, _) in enumerate(TECH_STACK_CATEGORIES)}
    seen: dict[tuple[str, str], set[str]] = {}
    for pub, st in stacks.items():
        for cat, vendors in st.items():
            for vnd in vendors:
                seen.setdefault((cat, vnd), set()).add(pub)
    rows = []
    for (cat, vnd), users in seen.items():
        peers = len(users - {focus})
        rows.append({"category": cat, "vendor": vnd, "users": sorted(users), "peers": peers,
                     "focus": focus in users})
    rows.sort(key=lambda r: (order.get(r["category"], len(order)), -r["peers"], r["vendor"].lower()))
    return rows


def tech_gaps(matrix: list[dict], n_peers: int, min_share: float = 0.25, min_peers: int = 2) -> list[dict]:
    """Vendors the focus site doesn't run but at least ``min_share`` of peers
    (and ``min_peers``) do: the "peers use it, we don't" list, most used first."""
    need = max(min_peers, math.ceil(n_peers * min_share)) if n_peers else min_peers
    gaps = [r for r in matrix if not r["focus"] and r["peers"] >= need]
    return sorted(gaps, key=lambda r: (-r["peers"], r["vendor"].lower()))


# Prebid user-ID module → the company behind it, where the module name doesn't
# say (identityLink is LiveRamp's RampID, pairId is Google's PAIR, ...).
UID_MODULE_VENDOR = {
    "identityLink": "LiveRamp", "liveRamp": "LiveRamp", "rampId": "LiveRamp",
    "pairId": "Google", "googleId": "Google",
    "lotamePanoramaId": "Lotame",
    "uid2": "The Trade Desk", "euid": "The Trade Desk", "tdid": "The Trade Desk", "unifiedId": "The Trade Desk",
    "liveIntentId": "LiveIntent", "id5": "ID5", "sharedId": "Prebid SharedID", "pubCommonId": "Prebid SharedID",
    "criteo": "Criteo", "merkle": "Merkle", "33acrossId": "33Across", "yahooConnectId": "Yahoo",
    "connectId": "Yahoo", "quantcastId": "Quantcast", "amxId": "AMX", "teadsId": "Teads",
}


def _squash(x) -> str:
    return re.sub(r"[^a-z0-9]", "", str(x or "").lower())


def _uid_key(x) -> str:
    """'pairIdSystem', 'pairId', 'pair' → 'pair' (squashed, id suffixes dropped)."""
    k = _squash(x)
    for suf in ("idsystem", "system", "id"):
        if k.endswith(suf) and len(k) > len(suf):
            k = k[: -len(suf)]
            break
    return k


def uid_module_vendor(module) -> str | None:
    """Company behind a Prebid user-ID module ('identityLinkIdSystem' → 'LiveRamp')."""
    key = _uid_key(module)
    for k, v in UID_MODULE_VENDOR.items():
        if key == _uid_key(k):
            return v
    return None


def works_with(name, providers) -> bool:
    """Is ``name`` (an identity provider, or a Prebid user-ID module) one of
    ``providers`` (the identity providers detected on our site)? Matches the
    module's company, or the provider's name inside the module name
    ('lotamePanoramaId' ↔ 'Lotame')."""
    ps = {_squash(p) for p in providers or [] if _squash(p)}
    if not ps:
        return False
    if _squash(name) in ps:
        return True
    vendor = uid_module_vendor(name)
    if vendor and _squash(vendor) in ps:
        return True
    n = _squash(uid_label(name))
    return any(len(p) >= 4 and p in n for p in ps)


# What newsweek.com's Prebid is really set up with, from the user-ID audit of
# 2026-12-01 (headless Chrome, 2 articles x mobile/desktop, signed-out visitor):
# the configured userSync.userIds of both Prebid builds (pbjs v11.51 and The
# Trade Desk's OpenAds "oajs" v10.29), and whether each one's ID was attached
# to bid requests in that test. Email-based IDs (UID2, RampID, PAIR) only
# resolve for signed-in / known readers, so "configured, not sent" is expected
# for them. OpenSincera's crawler detects a narrower list (vendor scripts it
# recognises), which is why the dashboard shows both.
NEWSWEEK_UID_AUDIT_DATE = "2026-12-01"
NEWSWEEK_UID_SETUP = {          # module → sent to bidders in the audit
    "pubProvidedId": True, "lotamePanoramaId": True, "criteo": True, "teadsId": True,
    "unifiedId": True, "sharedId": True,
    "identityLink": False, "pairId": False, "uid2": False, "liveIntentId": False,
    "fabrickId": False, "merkleId": False, "amxId": False,
}
UID_MODULE_VENDOR.update({"fabrickId": "TransUnion", "fabrick": "TransUnion",
                          "pubProvidedId": "Newsweek (publisher-provided)", "teads": "Teads",
                          "criteoId": "Criteo", "merkleId": "Merkle", "amx": "AMX"})


def our_uid_status(name, setup: dict[str, bool] | None = None) -> str | None:
    """'sent' / 'configured' if our Prebid runs this user-ID module, or this
    company's module; None otherwise. ``setup`` is {module: sent} from the
    latest weekly audit (uid_setup_from_audit), else the NEWSWEEK_UID_SETUP
    snapshot."""
    setup = setup or NEWSWEEK_UID_SETUP
    key = _uid_key(name)
    for mod, sent in setup.items():      # the module itself wins
        if key == _uid_key(mod):
            return "sent" if sent else "configured"
    if isinstance(name, str) and _UID_RE.match(name.strip()):   # a Prebid module we don't run
        return None
    vendor = _squash(name)                             # a company / provider name
    best = None
    for mod, sent in setup.items():
        mv = _squash(uid_module_vendor(mod) or "")
        if mv and (mv == vendor or (len(vendor) >= 4 and vendor in mv)):
            if sent:
                return "sent"
            best = "configured"
    return best


def our_uid_label(status) -> str:
    return {"sent": "✓ Configured · sent", "configured": "✓ Configured"}.get(status or "", "—")


# ── Weekly user-ID audit (scripts/uid_audit.py → newsweek_uid_audit) ─────
# EID source (the "source" Prebid puts on bid requests) → the user-ID module
# that produces it. newsweek.com itself is the publisher-provided ID.
EID_SOURCE_MODULE = {
    "pubcid.org": "sharedId", "adserver.org": "unifiedId", "crwdcntrl.net": "lotamePanoramaId",
    "criteo.com": "criteo", "teads.com": "teadsId", "newsweek.com": "pubProvidedId",
    "liveramp.com": "identityLink", "uidapi.com": "uid2", "google.com": "pairId",
    "liveintent.com": "liveIntentId", "neustar.biz": "fabrickId", "merkleinc.com": "merkleId",
    "amxdt.net": "amxId", "id5-sync.com": "id5Id", "33across.com": "33acrossId", "yahoo.com": "connectId",
    "quantcast.com": "quantcastId",
}


def uid_audit_rows(loads: list[dict], run_at: str) -> list[dict]:
    """Per-module rows for one audit run from the per-load page dumps.

    Each load dict: {"configured": [module names], "eid_sources": [sources on
    bid requests], "bidders": {source: [bidders]}}. A module is *configured* if
    any Prebid build lists it, *sent* if its EID was on bid requests in any
    load; ``loads_sent`` counts the loads it was sent in."""
    n = len(loads)
    configured: set[str] = set()
    sent: dict[str, int] = {}
    bidders: dict[str, set[str]] = {}
    for ld in loads:
        configured.update(x for x in ld.get("configured", []) if x)
        mods_this = set()
        for src in ld.get("eid_sources", []):
            mod = EID_SOURCE_MODULE.get(str(src).lower(), f"eid:{src}")
            mods_this.add(mod)
            bidders.setdefault(mod, set()).update((ld.get("bidders") or {}).get(src, []))
        for mod in mods_this:
            sent[mod] = sent.get(mod, 0) + 1
    rows = []
    for mod in sorted(configured | set(sent), key=str.lower):
        rows.append({"run_at": run_at, "module": mod, "company": uid_module_vendor(mod) or "",
                     "configured": mod in configured, "sent": sent.get(mod, 0) > 0,
                     "loads_sent": sent.get(mod, 0), "loads": n, "bidders_sent": len(bidders.get(mod, ()))})
    return rows


def uid_setup_from_audit(df) -> tuple[str, dict[str, bool]] | None:
    """(audit date, {module: sent}) from the latest run in newsweek_uid_audit,
    configured modules only; None when the table is empty or unreadable."""
    if df is None or getattr(df, "empty", True) or not {"run_at", "module", "configured", "sent"} <= set(df.columns):
        return None
    last = df[df["run_at"].astype(str) == str(df["run_at"].astype(str).max())]
    conf = last[last["configured"].map(lambda x: str(x).lower() in ("true", "1", "t"))]
    if conf.empty:
        return None
    setup = {str(m): str(s).lower() in ("true", "1", "t") for m, s in zip(conf["module"], conf["sent"])}
    return str(last["run_at"].iloc[0])[:10], setup


# ── Direct check: paid social campaigns (Meta + LinkedIn) ────────────────
# Rows come from social_campaigns / social_campaign_daily (loaded each
# morning by seller-comms campaign_feed.yml, campaign "social_pacing"; source
# Supermetrics until direct Meta/LinkedIn API pulls replace it). A campaign is
# paced against its platform budget: spend to date vs an even share of the
# budget for the days elapsed — the platforms pace a lifetime budget
# themselves, so falling behind means delivery trouble (audience, bid,
# creative, approval), not a setting.
SOCIAL_DEFAULTS = {
    "social_behind_pct": 90.0,       # under this share of even pace → Watch (same as GAM's amber)
    "social_critical_pct": 75.0,     # under this → Act today (GAM's red), unless catching up
    "social_min_days": 2,            # pace on day one is noise
    "social_catchup_days": 3,        # last N days' average spend beats the daily need → catching up
    # Only Newsweek Direct campaigns (naming convention); internal boosts
    # (webinars, rankings) aren't sold and aren't checked.
    "social_name_contains": ["_Direct_"],
}
SOCIAL_LIVE = {"ACTIVE"}
SOCIAL_PLATFORM_LABEL = {"meta": "Meta", "linkedin": "LinkedIn"}
_IO_RE = re.compile(r"(?:^|_)((?:IO|SO)\d+(?:[-_]\d+)?)(?:_|$)", re.I)


def social_display_name(name) -> str:
    """"<Advertiser> — <Campaign>" for convention names, else the raw name."""
    raw = "" if name is None else str(name)
    return line_item_display_name(raw) if raw.count("_") >= 8 else raw


def social_io(name) -> str | None:
    """The IO/SO number in a campaign name (IO1124-3, IO1170_3, SO01149)."""
    m = _IO_RE.search(str(name or ""))
    return m.group(1).replace("_", "-") if m else None


def social_in_scope(c: dict, rules: dict | None = None) -> bool:
    """A Direct campaign by name (``social_name_contains``)."""
    keys = {**SOCIAL_DEFAULTS, **(rules or {})}["social_name_contains"]
    return not keys or any(k in str(c.get("name") or "") for k in keys)


def social_campaign_issues(c: dict, daily: list[dict], day: date, rules: dict | None = None) -> list[dict]:
    """Issues for one social campaign as of ``day`` (the last full day of
    data). ``c``: a social_campaigns row; ``daily``: its social_campaign_daily
    rows. Returns ``[{kind, severity, text, value, sub}]``, empty when the
    campaign is fine, not in flight past ``day``, or not a Direct campaign.

    - ``paused``: not ACTIVE on the platform while the flight still runs (Watch).
    - ``no_spend``: ACTIVE, past day one, and spent nothing on ``day`` (Act today).
    - ``behind``: spend to date under ``social_behind_pct`` of an even share of
      the budget (Act today under ``social_critical_pct`` unless the last
      ``social_catchup_days`` average already beats the daily need).
    """
    r = {**SOCIAL_DEFAULTS, **(rules or {})}
    if not social_in_scope(c, rules):
        return []
    start, end = _d(c.get("start_date")), _d(c.get("end_date"))
    if start is None or start > day or (end is not None and end <= day):
        return []
    status = str(c.get("status") or "").upper()
    rows = [x for x in daily if (d := _d(x.get("date"))) is not None and d <= day]
    spend_by_day: dict = {}
    for x in rows:
        spend_by_day[_d(x["date"])] = spend_by_day.get(_d(x["date"]), 0.0) + float(x.get("spend") or 0)
    spent = sum(spend_by_day.values())
    days_in = (day - start).days + 1
    days_left = (end - day).days if end else None
    budget = float(c["budget"]) if c.get("budget") not in (None, "") and float(c["budget"]) > 0 else None
    out = []

    def add(kind, severity, text, value=None, sub=None):
        out.append({"kind": kind, "severity": severity, "text": text, "value": value, "sub": sub})

    left = f" with {days_left} day{'s' if days_left != 1 else ''} left" if days_left is not None else ""
    if status not in SOCIAL_LIVE:
        if budget and spent >= 0.98 * budget:  # LinkedIn marks a campaign COMPLETED once its budget is spent
            return out
        unspent = f" and ${budget - spent:,.0f} of ${budget:,.0f} unspent" if budget else ""
        add("paused", "watch", f"{status.title().replace('_', ' ') or 'Not active'} on "
            f"{SOCIAL_PLATFORM_LABEL.get(c.get('platform'), c.get('platform'))}{left}{unspent}",
            value=status.split("_")[-1].title() or "Off", sub="status")
        return out
    if days_in >= r["social_min_days"] and spend_by_day.get(day, 0.0) <= 0:
        add("no_spend", "critical", f"No spend on {_day(day)} (${spent:,.0f} to date)", value="$0", sub="yesterday")
    if budget and end and days_in >= r["social_min_days"]:
        total = (end - start).days + 1
        expected = budget * days_in / total
        pace = spent / expected * 100 if expected else float("nan")
        if not math.isnan(pace) and pace < r["social_behind_pct"]:
            need = (budget - spent) / days_left if days_left else float("nan")
            recent_days = [day - timedelta(days=k) for k in range(r["social_catchup_days"])]
            recent = sum(spend_by_day.get(d, 0.0) for d in recent_days) / len(recent_days)
            catching = days_left and recent >= need
            sev = "critical" if pace < r["social_critical_pct"] and not catching else "watch"
            bits = [f"${spent:,.0f} of ${budget:,.0f} spent", f"${expected:,.0f} expected by now"]
            if days_left:
                bits.append(f"needs ${need:,.0f}/day for {days_left} days, last {len(recent_days)} days "
                            f"averaged ${recent:,.0f}" + (" (catching up)" if catching else ""))
            add("behind", sev, f"Pacing {pace:.0f}% · " + " · ".join(bits), value=f"{pace:.0f}%", sub="pace")
    # Act today first
    return sorted(out, key=lambda i: i["severity"] != "critical")
