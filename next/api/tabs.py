"""The SSP / reference tabs: By site/size, By DSP, Magnite deals, Pubmatic
deals, OpenSincera. Ported from dashboard.py (lines ~2514–3338).

Every tab answers with the same shape, so the React side has one renderer:
  date     — {min, max, start, end, preset} (dated tabs)
  filters  — [{key, label, options, selected}]   (+ search)
  metrics  — [{label, value, fmt, sub?}]
  alerts   — [{sev, text, table?}]
  charts   — [{title, kind: line|hbar|bar, points: [[label, value]], fmt, highlight?}]
  tables   — [{title, columns: [{key, label, fmt}], rows, total, csv?}]
Tables send at most MAX_ROWS rows (sorted the way the old tab sorted); the
full table downloads as CSV from the same query (`/api/tab/<name>.csv`).
"""
from __future__ import annotations

import contextvars
import io
import json
from datetime import date, timedelta

import pandas as pd
from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from .campaigns import _clean, dl, today_et
from .data import settings, store

router = APIRouter()
MAX_ROWS = 1000
_LIMIT = contextvars.ContextVar("table_row_limit", default=MAX_ROWS)  # per request
PRESETS = ["Year to date", "Month to date", "Last quarter", "Last 7 days", "Yesterday", "Custom"]


def preset_range(preset: str, dmin: date, dmax: date) -> tuple[date, date]:
    """dashboard.py _preset_range, ET 'today'."""
    t = today_et()
    if preset == "Yesterday":
        return t - timedelta(days=1), t - timedelta(days=1)
    if preset == "Last 7 days":
        return t - timedelta(days=7), t - timedelta(days=1)
    if preset == "Month to date":
        return t.replace(day=1), t - timedelta(days=1)
    if preset == "Last quarter":
        y, q = t.year, (t.month - 1) // 3
        if q == 0:
            return date(y - 1, 10, 1), date(y - 1, 12, 31)
        sm = 3 * (q - 1) + 1
        end = (date(y, sm + 3, 1) - timedelta(days=1))
        return date(y, sm, 1), end
    if preset == "Year to date":
        return date(t.year, 1, 1), t - timedelta(days=1)
    return dmin, dmax


class Q:
    """Query helper: filters arrive as repeated `f.<key>` params."""

    def __init__(self, req: Request):
        self.p = req.query_params

    def multi(self, key):
        return [v for v in self.p.getlist(f"f.{key}") if v]

    def get(self, key, default=""):
        return self.p.get(key, default)


def _dated(df: pd.DataFrame, q: Q):
    df = df.copy()
    df["date"] = pd.to_datetime(df["date"], errors="coerce").dt.date
    dmin, dmax = df["date"].min(), df["date"].max()
    preset = q.get("preset", "Last 7 days")
    if preset == "Custom" and q.get("start") and q.get("end"):
        start, end = date.fromisoformat(q.get("start")), date.fromisoformat(q.get("end"))
    else:
        start, end = preset_range(preset, dmin, dmax)
    start, end = max(start, dmin), min(end, dmax)
    meta = {"min": dmin, "max": dmax, "start": start, "end": end, "preset": preset, "presets": PRESETS}
    return df, df[(df["date"] >= start) & (df["date"] <= end)], meta


def _opts(df, col):
    return sorted(df[col].dropna().astype(str).unique().tolist()) if col in df else []


def _pulled(*dfs):
    vals = [df["_pulled_at"].max() for df in dfs if not df.empty and "_pulled_at" in df]
    return str(max(vals)) if vals else None


def _table(df: pd.DataFrame, cols: list[tuple[str, str, str]], title="", band_col=None, help=None, hl_col=None):
    """``help`` maps a column key to hover text for its header (acronyms, units);
    rows where ``hl_col`` is truthy are highlighted."""
    cols = [c for c in cols if c[0] in df]
    extra = [c for c in (band_col, hl_col) if c and c in df and c not in [k for k, _, _ in cols]]
    out = df[[c[0] for c in cols] + extra].head(_LIMIT.get())
    help = help or {}
    return {"title": title, "columns": [{"key": k, "label": lab, "fmt": f, **({"help": help[k]} if k in help else {})}
                                        for k, lab, f in cols],
            "rows": out.to_dict("records"), "total": int(len(df)), "band": band_col,
            **({"hl": hl_col} if hl_col and hl_col in df else {})}


def _hbar(series: pd.Series, title, fmt="money", highlight=None, help=None):
    return {"title": title, "kind": "hbar", "fmt": fmt, "highlight": highlight or [], **({"help": help} if help else {}),
            "points": [[str(k), float(v)] for k, v in series.items()]}


def _ecpm_band(df, deal_col="deal", ecpm_col="ecpm"):
    """eCPM vs the deal-name floor (dashboard.py _ecpm_floor_styler)."""
    return [dl.ecpm_floor_band(e, dl.pmp_deal_floor(d)) for d, e in zip(df[deal_col], df[ecpm_col])]


# ── By site / size ───────────────────────────────────────────────────────
def site(q: Q, cfg):
    raw = store().get("magnite_site_daily")
    if raw.empty:
        return {"empty": "No data yet."}
    df, v, meta = _dated(raw, q)
    for k, col in (("site", "site"), ("size", "size"), ("device", "device_type_name_v1")):
        if q.multi(k):
            v = v[v[col].astype(str).isin(q.multi(k))]
    alerts = []
    if len(v):
        mx = v["date"].max()
        r7 = v[v["date"] > mx - timedelta(days=7)]["publisher_gross_revenue"].sum()
        p7 = v[(v["date"] <= mx - timedelta(days=7)) & (v["date"] > mx - timedelta(days=14))]["publisher_gross_revenue"].sum()
        if p7 > 0:
            pct = (r7 - p7) / p7 * 100
            if pct <= -10:
                alerts.append({"sev": "amber", "text": f"Revenue down {abs(pct):.1f}% vs prior week (${r7:,.0f} vs ${p7:,.0f})"})
            elif pct >= 10:
                alerts.append({"sev": "ok", "text": f"Revenue up {pct:.1f}% vs prior week (${r7:,.0f} vs ${p7:,.0f})"})
    daily = v.groupby("date")["publisher_gross_revenue"].sum()
    ad_req, bid_req, imps = (float(v[c].sum()) for c in ("ad_requests", "bid_requests", "impressions"))
    return {
        "updated": _pulled(raw), "date": meta,
        "filters": [{"key": "site", "label": "Sites", "options": _opts(df, "site"), "selected": q.multi("site")},
                    {"key": "size", "label": "Sizes", "options": _opts(df, "size"), "selected": q.multi("size")},
                    {"key": "device", "label": "Device types", "options": _opts(df, "device_type_name_v1"), "selected": q.multi("device")}],
        "metrics": [{"label": "Ad requests", "value": v["ad_requests"].sum(), "fmt": "int"},
                    {"label": "Impressions", "value": v["impressions"].sum(), "fmt": "int"},
                    {"label": "Gross revenue", "value": v["publisher_gross_revenue"].sum(), "fmt": "money2"},
                    {"label": "Fill rate", "value": (imps / ad_req * 100) if ad_req else None, "fmt": "pct1",
                     "sub": "impressions ÷ ad requests"},
                    {"label": "Bid requests per ad request", "value": (bid_req / ad_req) if ad_req else None, "fmt": "num1",
                     "sub": "how widely each request is auctioned"}],
        "alerts": alerts,
        "charts": [{"title": "Daily revenue", "kind": "line", "fmt": "money", "wide": True,
                    "points": [[d.isoformat(), float(x)] for d, x in daily.items()]}],
        "tables": [_table(v, [("date", "Date", "date"), ("site", "Site", ""), ("size", "Size", ""),
                              ("device_type_name_v1", "Device", ""), ("ad_requests", "Ad requests", "int"),
                              ("bid_requests", "Bid requests", "int"), ("bid_responses", "Bid responses", "int"),
                              ("auctions", "Auctions", "int"), ("impressions", "Impressions", "int"),
                              ("publisher_gross_revenue", "Gross revenue", "money2"), ("ecpm", "eCPM", "money2")])],
    }


# ── By DSP ───────────────────────────────────────────────────────────────
def dsp(q: Q, cfg):
    raw = store().get("magnite_dsp_daily")
    if raw.empty:
        return {"empty": "No data yet."}
    df, v, meta = _dated(raw, q)
    if q.multi("dsp"):
        v = v[v["partner"].astype(str).isin(q.multi("dsp"))]
    if q.multi("site"):
        v = v[v["site"].astype(str).isin(q.multi("site"))]
    alerts = []
    g = v.groupby("partner").agg(revenue=("publisher_gross_revenue", "sum"), win_rate=("win_rate", "mean"))
    w = dl.dsp_win_watch({k: (r.revenue, r.win_rate) for k, r in g.iterrows()})
    if w["flagged"]:
        names = ", ".join(f"{k} ({win:.1f}%)" for k, _, _, win in w["meaningful"] if k in w["flagged"])
        alerts.append({"sev": "amber", "text": f"Low win rate: {names} — under half the {w['median']:.1f}% median of the "
                       f"{len(w['meaningful'])} DSPs with at least 1% of revenue."})
    top = v.groupby("partner")["publisher_gross_revenue"].sum().nlargest(10).sort_values(ascending=True)
    rows = [{"partner": k, "revenue": r, "share": sh, "win_rate": win,
             "vs": "⚠ low" if k in w["flagged"] else ""} for k, r, sh, win in w["meaningful"]]
    watch = {**_table(pd.DataFrame(rows, columns=["partner", "revenue", "share", "win_rate", "vs"]),
                      [("partner", "DSP", ""), ("revenue", "Revenue", "money2"), ("share", "Share", "pct1"),
                       ("win_rate", "Win rate", "pct1"), ("vs", "Flag", "")],
                      "DSPs that matter — win rate"),
             "note": (f"DSPs with at least 1% of revenue. Median win rate {w['median']:.1f}%; "
                      f"under {w['cutoff']:.1f}% is flagged.") if w["median"] is not None else "No revenue in this range."}
    return {
        "updated": _pulled(raw), "date": meta,
        "filters": [{"key": "dsp", "label": "DSPs", "options": _opts(df, "partner"), "selected": q.multi("dsp")},
                    {"key": "site", "label": "Sites", "options": _opts(df, "site"), "selected": q.multi("site")}],
        "metrics": [{"label": "Impressions", "value": v["impressions"].sum(), "fmt": "int"},
                    {"label": "Gross revenue", "value": v["publisher_gross_revenue"].sum(), "fmt": "money2"},
                    {"label": "Auctions won", "value": v["auctions_won"].sum(), "fmt": "int"}],
        "alerts": alerts,
        "charts": [_hbar(top, "Top 10 DSPs by revenue")],
        "side_tables": [watch],
        "tables": [_table(v.sort_values("publisher_gross_revenue", ascending=False),
                          [("date", "Date", "date"), ("partner", "DSP", ""), ("site", "Site", ""),
                           ("bid_requests", "Bid requests", "int"), ("bid_responses", "Bid responses", "int"),
                           ("auctions_won", "Auctions won", "int"), ("impressions", "Impressions", "int"),
                           ("publisher_gross_revenue", "Gross revenue", "money2"), ("win_rate", "Win rate", "num2")])],
    }


# ── Magnite deals ────────────────────────────────────────────────────────
def magnite(q: Q, cfg):
    raw = store().get("magnite_deal_daily")
    if raw.empty:
        return {"empty": "No data yet."}
    ae = cfg.get("ae_names", {})
    df = raw.copy()
    df["revenue_source"] = df["deal_id"].astype(str).str.strip().map(lambda x: "Open Market" if x == "0" else "Deal")
    df.loc[df["revenue_source"] == "Open Market", "deal"] = "Open Market"
    df["seller_ae"] = df["deal"].astype("string").str.extract(r"Team-(?:USA|INTL)_([A-Za-z]+)", expand=False).map(ae)
    df, v, meta = _dated(df, q)
    for k, col in (("source", "revenue_source"), ("dsp", "partner"), ("format", "ad_format"), ("seller", "seller_ae")):
        if q.multi(k) and col in v:
            v = v[v[col].astype(str).isin(q.multi(k))]
    if q.get("q"):
        v = v[v["deal"].astype(str).str.contains(q.get("q"), case=False, na=False, regex=False)]
    alerts = []
    pm = v[v["deal"] != "Open Market"]
    if len(pm):
        z = pm.groupby("deal")["impressions"].sum()
        z = z[z == 0]
        if len(z):
            sub = pm[pm["deal"].isin(z.index)]
            days = sub.groupby("deal")["date"].nunique()
            m = sub.groupby("deal")[["bid_requests", "bid_responses"]].sum()
            rows = []
            for d in z.index:
                br, bs = m.loc[d, "bid_requests"], m.loc[d, "bid_responses"]
                status = ("Deal not being sent to buyer — check trafficking" if br == 0 else
                          "Buyer hasn't accepted the deal" if bs == 0 else
                          "Accepted but not winning — check floor price or targeting")
                tok = pd.Series([d]).str.extract(r"Team-(?:USA|INTL)_([A-Za-z]+)", expand=False).map(ae).iloc[0]
                rows.append({"Deal": d, "Seller": tok if isinstance(tok, str) else "", "Days": int(days.get(d, 0)), "Status": status})
            rows.sort(key=lambda r: -r["Days"])
            alerts.append({"sev": "amber", "text": f"⚠️ {len(z)} deal(s) with 0 impressions — needs attention.",
                           "table": {"columns": [{"key": "Deal", "label": "Deal", "fmt": ""}, {"key": "Seller", "label": "Seller", "fmt": ""},
                                                 {"key": "Days", "label": "Days with 0 impr.", "fmt": "int"}, {"key": "Status", "label": "Status", "fmt": ""}],
                                     "rows": rows, "total": len(rows)}})
    v = v.assign(deal_name=v["deal"].map(lambda d: d if d == "Open Market" else dl.pmp_deal_display_name(d)[0]))
    deals = v[v["revenue_source"] == "Deal"]
    t = v.sort_values("publisher_gross_revenue", ascending=False).copy()
    t["_band"] = _ecpm_band(t)
    return {
        "updated": _pulled(raw), "date": meta, "search": "Search deals by name",
        "filters": [{"key": "source", "label": "Revenue source", "options": _opts(df, "revenue_source"), "selected": q.multi("source")},
                    {"key": "dsp", "label": "DSP", "options": _opts(df, "partner"), "selected": q.multi("dsp")},
                    {"key": "format", "label": "Format", "options": _opts(df, "ad_format"), "selected": q.multi("format")},
                    {"key": "seller", "label": "Seller", "options": _opts(df, "seller_ae"), "selected": q.multi("seller")}],
        "metrics": [{"label": "Impressions", "value": v["impressions"].sum(), "fmt": "int"},
                    {"label": "Gross revenue", "value": v["publisher_gross_revenue"].sum(), "fmt": "money2"},
                    {"label": "Net revenue", "value": v["seller_net_revenue"].sum(), "fmt": "money2"}],
        "alerts": alerts,
        "charts": [_hbar(v.groupby("revenue_source")["publisher_gross_revenue"].sum().sort_values(), "Revenue by source"),
                   _hbar(deals.groupby("deal_name")["publisher_gross_revenue"].sum().nlargest(10).sort_values(), "Top 10 deals by revenue"),
                   _hbar(deals.groupby("seller_ae")["publisher_gross_revenue"].sum().sort_values(), "Revenue by Seller")],
        "tables": [_table(t, [("date", "Date", "date"), ("deal_name", "Deal", ""), ("revenue_source", "Revenue Source", ""),
                              ("partner", "DSP", ""), ("ad_format", "Format", ""), ("bid_requests", "Bid requests", "int"),
                              ("bid_responses", "Bid responses", "int"), ("impressions", "Impressions", "int"),
                              ("paid_impression", "Paid impressions", "int"), ("publisher_gross_revenue", "Gross revenue", "money2"),
                              ("seller_net_revenue", "Net revenue", "money2"), ("ecpm", "eCPM", "money2"),
                              ("deal", "Marketplace deal name", "")], band_col="_band")],
    }


# ── Pubmatic deals ───────────────────────────────────────────────────────
def pubmatic(q: Q, cfg):
    raw = store().get("pubmatic_deals")
    if raw.empty:
        return {"empty": "No Pubmatic data yet."}
    df = raw.copy()
    for c in ("deal", "publisher_deal_id"):
        if c not in df:
            df[c] = None
    df["deal_label"] = df["deal"].fillna(df["publisher_deal_id"]).fillna(df["deal_meta_id"].astype(str))
    df["deal_name"] = df["deal_label"].map(lambda d: dl.pmp_deal_display_name(d)[0])
    fa = cfg.get("format_aliases") or {}
    if "ad_format" in df:
        df["ad_format"] = df["ad_format"].map(lambda f: dl.canonicalize_format(f, fa))
    aliases = cfg.get("deal_type_aliases", {})
    if "deal_type" in df:
        df["_dt"] = df["deal_type"].replace(aliases)
    df, v, meta = _dated(df, q)
    if q.multi("dsp"):
        v = v[v["dsp"].astype(str).isin(q.multi("dsp"))]
    if q.multi("deal_type") and "_dt" in v:
        v = v[v["_dt"].astype(str).isin(q.multi("deal_type"))]
    if q.multi("format") and "ad_format" in v:
        v = v[v["ad_format"].astype(str).isin(q.multi("format"))]
    if q.get("q"):
        v = v[v["deal_label"].astype(str).str.contains(q.get("q"), case=False, na=False, regex=False)]
    alerts = []
    if "non_zero_bid_responses" in v and len(v):
        nr = (v.groupby("deal_label").agg(p=("paid_impressions", "sum"), r=("non_zero_bid_responses", "sum"))
              .query("p == 0 and r == 0"))
        if len(nr):
            alerts.append({"sev": "amber", "text": f"⚠️ {len(nr)} deal(s) with 0 paid impressions and 0 bid responses."})
    t = v.sort_values("revenue", ascending=False).copy()
    t["_band"] = _ecpm_band(t)
    daily = v.groupby("date")["revenue"].sum()
    return {
        "updated": _pulled(raw), "date": meta, "search": "Search deals by name",
        "filters": [{"key": "dsp", "label": "DSP", "options": _opts(df, "dsp"), "selected": q.multi("dsp")},
                    {"key": "deal_type", "label": "Deal type", "options": _opts(df, "_dt"), "selected": q.multi("deal_type")},
                    {"key": "format", "label": "Format", "options": _opts(df, "ad_format"), "selected": q.multi("format")}],
        "metrics": [{"label": "Paid impressions", "value": v["paid_impressions"].sum(), "fmt": "int"},
                    {"label": "Revenue", "value": v["revenue"].sum(), "fmt": "money2"},
                    {"label": "eCPM", "value": (v["revenue"].sum() / v["paid_impressions"].sum() * 1000)
                     if len(v) and v["paid_impressions"].sum() else None, "fmt": "money2", "sub": "revenue ÷ paid impressions"},
                    {"label": "Win rate", "value": (v["win_rate"].mean() if len(v) and v["win_rate"].fillna(0).any() else None),
                     "fmt": "pct1", "sub": None if len(v) and v["win_rate"].fillna(0).any() else "not reported by Pubmatic"}],
        "alerts": alerts,
        "charts": [_hbar(v.groupby("deal_name")["revenue"].sum().nlargest(10).sort_values(), "Top 10 deals by revenue"),
                   _hbar(v.groupby("dsp")["revenue"].sum().nlargest(10).sort_values(), "Top 10 DSPs by revenue") if "dsp" in v else None,
                   {"title": "Daily revenue trend", "kind": "line", "fmt": "money", "wide": True,
                    "points": [[d.isoformat(), float(x)] for d, x in daily.items()]}],
        "tables": [_table(t, [("date", "Date", "date"), ("deal_name", "Deal", ""),
                              ("publisher_deal_id", "Publisher Deal ID", ""), ("dsp", "DSP", ""), ("deal_type", "Deal type", ""),
                              ("ad_format", "Format", ""), ("paid_impressions", "Paid impressions", "int"),
                              ("non_zero_bid_responses", "Bid Responses", "int"), ("total_requests", "Total requests", "int"),
                              ("revenue", "Revenue", "money2"), ("ecpm", "eCPM", "money2"), ("win_rate", "Win Rate %", "num2"),
                              ("deal_label", "Deal name (Pubmatic)", "")],
                          band_col="_band")],
    }


# ── OpenSincera ──────────────────────────────────────────────────────────
OS_SCORE = [("avg_ads_to_content_ratio_pct", "A2CR %", True, "%.1f%%"), ("avg_ads_in_view", "Ads in view", True, "%.2f"),
            ("avg_page_weight", "Page wt (MB)", True, "%.2f"), ("avg_cpu", "CPU (s)", True, "%.2f"),
            ("reseller_count", "Resellers", True, "%.0f")]


# Hover text for every OpenSincera acronym / unit, keyed by column. Shown on
# the KPI tiles, table headers and chart titles of the OpenSincera tab.
OS_HELP = {
    "avg_ads_to_content_ratio_pct": "A2CR = Ads-to-Content Ratio: share of the page taken up by ads rather than "
                                    "content, averaged over the pages OpenSincera crawled. Lower is better.",
    "avg_ads_in_view": "Average number of ads visible on screen at the same time. Lower means a less cluttered page.",
    "avg_ad_refresh": "Average seconds between ad refreshes in the same slot. Higher means slower (less aggressive) refresh.",
    "avg_page_weight": "Page weight in MB (megabytes): average data downloaded to load the page. Lower is better.",
    "avg_cpu": "CPU (central processing unit) time in seconds: average processor time the browser spends "
               "loading and running the page. Lower is better.",
    "total_unique_gpids": "GPIDs = Global Placement IDs: distinct ad-slot identifiers the site sends to buyers in bid requests.",
    "total_supply_paths": "Distinct routes (seller → SSP, supply-side platform) through which buyers can reach the site's "
                          "inventory, per ads.txt and sellers.json.",
    "reseller_count": "Number of RESELLER entries in the site's ads.txt (sellers allowed to resell its inventory). Lower is cleaner.",
    "primary_supply_type": "Main kind of inventory: web, app or CTV (connected TV).",
    "updated_at": "When OpenSincera last refreshed this publisher's profile (UTC).",
    "global_gpids": "GPIDs = Global Placement IDs: ad-slot identifiers seen across the whole ecosystem.",
    "pubs_with_gpid": "Publishers that send a GPID (Global Placement ID) in their bid requests.",
    "avg_user_modules_deployed": "Average number of Prebid user-ID modules per publisher.",
    "avg_audience_providers_deployed": "Average number of audience/data providers per publisher.",
    "webrisk_flagged_publishers": "Publishers flagged by Google Web Risk (malware, phishing, unwanted software).",
    "known_adsystems": "Ad systems (SSPs, exchanges, ad networks) OpenSincera knows about.",
    "sincera_ecosystem_size": "Publishers in OpenSincera's crawl.",
    "detected_count": "Publishers where OpenSincera detected this Prebid module in the last 90 days (d = days).",
    "adsystem_id": "OpenSincera's ID (identifier) for the ad system behind this module.",
    "id": "OpenSincera's ID (identifier) for this record.",
    "tech_vendors": "Distinct vendors OpenSincera detected on the site, across all tech-stack categories.",
    "tech_gaps": "Vendors at least a quarter of the peers (and at least 2) run that OpenSincera didn't detect on Newsweek.",
    "tech_only": "Vendors detected on Newsweek and on none of the peers shown.",
    "peers": "How many of the peers shown run this vendor (Newsweek not counted).",
    "nw": "Whether OpenSincera detected this vendor on newsweek.com.",
    "category": "OpenSincera's tech-stack category.",
    "vendor": "Vendor as OpenSincera names it; wrappers are shown by product (pbjs = Prebid.js, amz_aps = Amazon APS, owpbjs = PubMatic OpenWrap).",
    "uid_real": "What our Prebid is really configured with (user-ID audit, date in the note). "
                "Configured · sent = the ID went on bid requests for a signed-out visitor; Configured = set up, but "
                "it only resolves for some users (email-based IDs need a signed-in or known reader).",
    "uid_os": "✓ = OpenSincera's crawler detected this provider on newsweek.com. Narrower than what we really run.",
    "uid_ours": "✓ = Newsweek already works with this provider: OpenSincera detected it on newsweek.com "
                "(for a Prebid module: the module's company is one of those providers).",
    "uid_vendor": "Company behind the Prebid user-ID module, where the module name doesn't say (identityLink = LiveRamp).",
    "uid_peers": "How many of the peers shown pass this identity provider's ID (Newsweek not counted).",
    "dev_avg_ads_to_content_ratio": "A2CR = Ads-to-Content Ratio: share of the page taken by ads. Lower is better.",
    "dev_avg_ad_units_in_view": "Average ad units visible on screen at once.",
    "dev_average_refresh_rate": "Average seconds between ad refreshes. Higher = slower refresh.",
    "dev_percentage_of_ad_slots_with_refresh": "Share of ad slots that refresh at all.",
    "uid_module": "UID = user ID: a Prebid user-ID module (e.g. id5, uid2, sharedId) that adds an identifier "
                  "to bid requests so buyers can recognise the user without third-party cookies.",
    "uid_pubs": "Publishers where OpenSincera detected this user-ID module in the last 90 days.",
    "uid_count": "Number of identity (user-ID, UID) providers OpenSincera detected on the site.",
    "uid_list": "Identity (user-ID, UID) providers OpenSincera's crawler detected on the site. Not our full setup: "
                "see Our Prebid user IDs.",
}


def opensincera(q: Q, cfg):
    st = store()
    eco, pubs, sysd, mod = (st.get(t) for t in ("opensincera_ecosystem", "opensincera_publishers",
                                                  "opensincera_adsystems", "opensincera_modules"))
    if eco.empty and pubs.empty and sysd.empty and mod.empty:
        return {"empty": "No OpenSincera data yet."}
    sub = q.get("sub", "pubs")
    out = {"updated": _pulled(eco, pubs, sysd, mod), "subtabs": OS_SUBTABS, "sub": sub,
           "metrics": [], "alerts": [], "charts": [], "tables": [], "filters": []}
    if sub == "eco" and not eco.empty:
        last = eco.sort_values("_pulled_at").iloc[-1]
        for k, lab, f in (("sincera_ecosystem_size", "Publishers", "int"), ("known_adsystems", "Known ad systems", "int"),
                          ("global_gpids", "Global GPIDs", "int"), ("pubs_with_gpid", "Pubs with GPID", "int"),
                          ("avg_user_modules_deployed", "Avg user modules", "num2"),
                          ("avg_audience_providers_deployed", "Avg audience providers", "num2"),
                          ("webrisk_flagged_publishers", "WebRisk-flagged", "int"), ("adult_domains", "Adult domains", "int")):
            out["metrics"].append({"label": lab, "value": pd.to_numeric(last.get(k), errors="coerce"), "fmt": f,
                                   **({"help": OS_HELP[k]} if k in OS_HELP else {})})
        for col, lab in (("pbjs_ad_unit_media_types", "Prebid ad-unit media types"), ("pbjs_major_versions", "Prebid major versions"),
                         ("header_wrappers", "Header wrappers (by ad system)")):
            try:
                parsed = json.loads(last.get(col) or "")
            except Exception:  # noqa: BLE001
                continue
            if isinstance(parsed, dict) and parsed:
                rows = sorted(({"key": k, "count": int(x) if str(x).isdigit() else x} for k, x in parsed.items()),
                              key=lambda r: (-r["count"] if isinstance(r["count"], int) else 0, str(r["key"])))
                out["tables"].append({"title": lab, "collapsed": True, "columns": [{"key": "key", "label": "Key", "fmt": ""},
                                      {"key": "count", "label": "Count", "fmt": "int"}], "rows": rows, "total": len(rows)})
        if len(eco) > 1 and "date" in eco:
            e = eco.assign(date=pd.to_datetime(eco["date"], errors="coerce")).dropna(subset=["date"]).sort_values("date")
            out["charts"].append({"title": "Ecosystem size over time", "kind": "line", "fmt": "int", "wide": True,
                                  "points": [[d.date().isoformat(), float(x)] for d, x in zip(e["date"], pd.to_numeric(e["sincera_ecosystem_size"], errors="coerce").fillna(0))]})
    elif sub == "pubs" and not pubs.empty:
        v = _peer_set(pubs, q, out)
        if "avg_ads_to_content_ratio" in v:
            v["avg_ads_to_content_ratio_pct"] = pd.to_numeric(v["avg_ads_to_content_ratio"], errors="coerce") * 100
        nwm = v["domain"].astype(str).str.contains("newsweek", case=False, na=False)
        if nwm.any():
            nw, peers = v[nwm].iloc[0], v[~nwm]
            w = l_ = t = 0
            for m, lab, lower, fmt in OS_SCORE:
                if m not in v:
                    out["metrics"].append({"label": lab, "value": None, "fmt": "", "help": OS_HELP.get(m)})
                    continue
                x, med = pd.to_numeric(nw.get(m), errors="coerce"), pd.to_numeric(peers[m], errors="coerce").median()
                if pd.isna(x) or pd.isna(med):
                    out["metrics"].append({"label": lab, "value": None, "fmt": "", "help": OS_HELP.get(m)})
                    continue
                d = x - med
                good = (d < 0) if lower else (d > 0)
                if abs(d) <= abs(med) * 0.01:
                    t += 1
                elif good:
                    w += 1
                else:
                    l_ += 1
                out["metrics"].append({"label": lab, "value": fmt % x, "fmt": "text",
                                       "sub": f"{d:+.2f} vs peer median ({fmt % med})", "good": bool(good),
                                       "help": OS_HELP.get(m)})
            out["title"] = f"Newsweek vs. {len(peers)} peers"
            out["note"] = f"Newsweek beats peer median on {w} metric(s), loses on {l_}, ties on {t}."
        v["_nw"] = nwm
        v = v.sort_values(["_nw", "domain"], ascending=[False, True])
        out["tables"].append(_table(v, [("name", "Publisher", ""), ("domain", "Domain", ""), ("primary_supply_type", "Supply", ""),
                                        ("avg_ads_to_content_ratio_pct", "A2CR %", "pct1"), ("avg_ads_in_view", "Ads in view", "num2"),
                                        ("avg_ad_refresh", "Ad refresh (s)", "num1"), ("avg_page_weight", "Page wt (MB)", "num2"),
                                        ("avg_cpu", "CPU (s)", "num2"), ("total_unique_gpids", "GPIDs", "int"),
                                        ("total_supply_paths", "Supply paths", "int"),
                                        ("reseller_count", "Resellers", "int"), ("updated_at", "Updated", "")], help=OS_HELP))
        nwd = v.loc[v["_nw"], "domain"].astype(str).tolist()
        for col, title in (("avg_ads_to_content_ratio_pct", "A2CR by publisher (lower is better)"),
                           ("avg_ad_refresh", "Ad refresh by publisher (higher is slower)")):
            if col in v and v[col].notna().any():
                s = v.dropna(subset=[col]).set_index("domain")[col].astype(float).sort_values()
                out["charts"].append(_hbar(s, title, fmt="num1", highlight=nwd, help=OS_HELP.get(col)))
    elif sub == "ids":
        _user_ids(out, mod, _peer_set(pubs, q, out) if not pubs.empty else pubs)
    elif sub == "stack" and not pubs.empty:
        _tech_stack(out, _peer_set(pubs, q, out), q)
    elif sub == "device" and not pubs.empty:
        _device(out, _peer_set(pubs, q, out))
    elif sub == "sys" and not sysd.empty:
        v = sysd
        if q.get("q"):
            m = (v["name"].astype(str).str.contains(q.get("q"), case=False, na=False, regex=False)
                 | v["canonical_domain"].astype(str).str.contains(q.get("q"), case=False, na=False, regex=False))
            v = v[m]
        out["search"] = "Name or domain…"
        out["note"] = f"{len(sysd):,} ad systems known to Sincera."
        out["tables"].append(_table(v, [("id", "ID", "int"), ("image_url", "Logo", "img"), ("name", "Name", ""),
                                        ("canonical_domain", "Domain", ""), ("description", "Description", "")], help=OS_HELP))
    elif sub == "mod" and not mod.empty:
        v = mod
        if q.multi("cat"):
            v = v[v["module_category"].astype(str).isin(q.multi("cat"))]
        if q.get("q"):
            v = v[v["module_name"].astype(str).str.contains(q.get("q"), case=False, na=False, regex=False)]
        if "detected_count" in v:
            v = v.sort_values("detected_count", ascending=False)
        out["filters"] = [{"key": "cat", "label": "Category", "options": _opts(mod, "module_category"), "selected": q.multi("cat")}]
        out["search"] = "e.g. brightcom"
        out["tables"].append(_table(v, [("id", "ID", "int"), ("module_name", "Module", ""), ("module_category", "Category", ""),
                                        ("adsystem_id", "Ad system ID", "int"), ("detected_count", "Detections (90d)", "int")], help=OS_HELP))
        if "detected_count" in v and len(v):
            out["charts"].append(_hbar(v.head(20).set_index("module_name")["detected_count"].astype(float).sort_values(),
                                       "Top 20 detected modules", fmt="int"))
    return out


OS_SUBTABS = [["pubs", "Publishers"], ["stack", "Tech stack"], ["ids", "User IDs"], ["device", "Mobile vs desktop"],
              ["eco", "Ecosystem"], ["sys", "Ad systems"], ["mod", "Prebid modules"]]
PEER_SETS = ["Our peer list", "OpenSincera similar"]


def _is_nw(df):
    return df["domain"].astype(str).str.contains("newsweek", case=False, na=False)


def _peer_set(pubs, q, out):
    """Newsweek plus the chosen peer set: our hand-picked watch-list (default)
    and/or the publishers OpenSincera rates as similar to Newsweek (pulled as
    queried_domain "similar:<id>"). Adds the filter to ``out``."""
    v = pubs.copy()
    sim = v.get("queried_domain", pd.Series("", index=v.index)).astype(str).str.startswith("similar:")
    v["peer_set"] = sim.map({True: PEER_SETS[1], False: PEER_SETS[0]})
    chosen = [x for x in q.multi("set") if x in PEER_SETS] or [PEER_SETS[0]]
    out["filters"].append({"key": "set", "label": "Peers", "options": PEER_SETS, "selected": chosen})
    if "domain" in v:
        v = v.drop_duplicates("domain")
        nw = _is_nw(v)
        v = v[nw | v["peer_set"].isin(chosen)]
    return v


def _short(dom):
    d = str(dom)
    return d[4:] if d.startswith("www.") else d


def _stacks(v):
    """{domain: parsed tech stack}, Newsweek first, and Newsweek's domain."""
    v = v.assign(_nw=_is_nw(v)).sort_values(["_nw", "domain"], ascending=[False, True])
    stacks = {str(d): dl.parse_tech_stack(t) for d, t in zip(v["domain"], v.get("tech_stack", [None] * len(v)))}
    nwd = next((str(d) for d, n in zip(v["domain"], v["_nw"]) if n), "")
    return v, stacks, nwd


def _tech_stack(out, v, q):
    """OpenSincera › Tech stack: every vendor OpenSincera detected on Newsweek and
    the peer sites, by category, and what peers run that Newsweek doesn't."""
    v, stacks, nwd = _stacks(v)
    out["note"] = ("What OpenSincera detected on each site's pages: identity providers, header-bidding wrappers, "
                   "ad servers, data and verification vendors, video players and more. ● = detected. "
                   "OpenSincera's API doesn't list a site's SSPs; see Ad systems for the ecosystem list.")
    if not any(stacks.values()):
        out["tables"].append({"title": "", "columns": [], "rows": [], "total": 0,
                              "note": "OpenSincera's publisher profiles carry no tech stack yet."})
        return
    peers = [d for d in stacks if d != nwd]
    matrix = dl.tech_stack_matrix(stacks, nwd)
    cats = [lab for k, lab, _ in dl.TECH_STACK_CATEGORIES if any(r["category"] == k for r in matrix)]
    out["filters"].append({"key": "cat", "label": "Category", "options": cats, "selected": q.multi("cat")})
    pick = {k for k, lab, _ in dl.TECH_STACK_CATEGORIES if lab in q.multi("cat")}
    rows_m = [r for r in matrix if not pick or r["category"] in pick]

    nw_n = sum(len(x) for x in stacks.get(nwd, {}).values())
    peer_n = pd.Series([sum(len(x) for x in stacks[d].values()) for d in peers], dtype=float)
    gaps = dl.tech_gaps(matrix, len(peers))
    only = [r for r in matrix if r["focus"] and r["peers"] == 0]
    out["metrics"] += [
        {"label": "Vendors on Newsweek", "value": nw_n, "fmt": "int",
         "sub": f"peer median {peer_n.median():.0f}" if len(peer_n) else None, "help": OS_HELP["tech_vendors"]},
        {"label": "Peers compared", "value": len(peers), "fmt": "int"},
        {"label": "Gaps", "value": len(gaps), "fmt": "int", "help": OS_HELP["tech_gaps"]},
        {"label": "Newsweek only", "value": len(only), "fmt": "int", "help": OS_HELP["tech_only"]},
    ]
    if gaps:
        shown = ", ".join(f"{g['vendor']} ({dl.TECH_CATEGORY_LABEL.get(g['category'], g['category']).lower()}, "
                          f"{g['peers']} of {len(peers)})" for g in gaps[:10])
        out["alerts"].append({"sev": "info", "text": f"Peers use, Newsweek doesn't: {shown}"
                              + (f" and {len(gaps) - 10} more." if len(gaps) > 10 else ".")})

    pcols = [(f"p{i}", _short(d)) for i, d in enumerate(stacks)]
    names = dict(zip(v["domain"].astype(str), v.get("name", v["domain"]).astype(str)))
    rows = []
    for r in rows_m:
        row = {"category": dl.TECH_CATEGORY_LABEL.get(r["category"], r["category"]), "vendor": r["vendor"],
               "peers": r["peers"], "nw": "Yes" if r["focus"] else "—"}
        for (k, _), d in zip(pcols, stacks):
            row[k] = "●" if d in r["users"] else ""
        rows.append(row)
    help_ = {**OS_HELP, **{k: names.get(d, d) for (k, _), d in zip(pcols, stacks)}}
    out["tables"].append(_table(pd.DataFrame(rows), [("category", "Category", ""), ("vendor", "Vendor", ""),
                                                     ("peers", "Peers using", "int")]
                                + [(k, lab, "") for k, lab in pcols],
                                title=f"Who uses what ({len(rows)} vendors)", help=help_))
    by = []
    for d, st in stacks.items():
        row = {"name": names.get(d, d), "domain": d}
        for k, lab, _ in dl.TECH_STACK_CATEGORIES:
            row[k] = ", ".join(st.get(k, []))
        by.append(row)
    keep = [(k, lab, "") for k, lab, _ in dl.TECH_STACK_CATEGORIES if any(b[k] for b in by)]
    out["tables"].append(_table(pd.DataFrame(by), [("name", "Publisher", ""), ("domain", "Domain", "")] + keep,
                                title="Tech stack by publisher", help={**OS_HELP, **dl.TECH_CATEGORY_HELP}))


def _user_ids(out, mod, pubs):
    """OpenSincera › User IDs: the identity providers Newsweek and each peer pass
    to buyers, and the most used Prebid user-ID (UID) modules ecosystem-wide."""
    aud = dl.uid_setup_from_audit(store().get("newsweek_uid_audit"))
    adate, setup = aud if aud else (dl.NEWSWEEK_UID_AUDIT_DATE, dl.NEWSWEEK_UID_SETUP)
    try:
        stale = (today_et() - date.fromisoformat(adate)).days > 14
    except ValueError:
        stale = True
    out["note"] = ("UID = user ID. Identity providers add an identifier to bid requests so buyers can recognise "
                   "the user without third-party cookies. Two different sources for Newsweek: "
                   "\"OpenSincera saw\" = what OpenSincera's crawler detected on newsweek.com (a narrow list: vendor "
                   "scripts it recognises; peers are measured the same way, so their lists are likely incomplete too). "
                   f"\"Our Prebid\" = what our Prebid is really configured with (weekly user-ID audit, latest {adate}): "
                   "\"sent\" = the ID went on bid requests for a signed-out visitor; \"configured\" = set up, "
                   "but the ID only resolves for some users (email-based IDs such as UID2 and RampID need a signed-in "
                   "or known reader). Highlighted rows = in our Prebid.")
    ns = len(setup)
    nsent = sum(setup.values())
    out["alerts"].append({"sev": "info", "text": (
        f"OpenSincera vs reality: our Prebid is configured with {ns} user-ID modules ({nsent} sent to bidders for a "
        f"signed-out visitor in the {adate} audit); OpenSincera detects only a few of them on "
        "newsweek.com. Use \"Our Prebid\" for what we really run, \"OpenSincera saw\" only to compare with peers.")})
    if stale:
        out["alerts"].append({"sev": "amber", "text": (
            f"The user-ID audit is from {adate}, more than two weeks old: the weekly audit "
            "(uid_audit.yml) may be failing, so \"Our Prebid\" may be out of date.")})
    ours: list[str] = []
    if not pubs.empty and "tech_stack" in pubs:
        v, stacks, nwd = _stacks(pubs)
        ids = {d: st.get("identity_providers", []) for d, st in stacks.items()}
        ours = list(ids.get(nwd, []))
        if any(ids.values()):
            peers = [d for d in ids if d != nwd]
            m = dl.tech_stack_matrix({d: {"identity_providers": x} for d, x in ids.items()}, nwd)
            nw_ids = ids.get(nwd, [])
            med = pd.Series([len(ids[d]) for d in peers], dtype=float).median() if peers else None
            out["metrics"].append({"label": "Our Prebid user IDs", "value": f"{ns} configured", "fmt": "text",
                                   "sub": f"{nsent} sent · audit {adate}", "help": OS_HELP["uid_real"]})
            out["metrics"].append({"label": "OpenSincera saw on Newsweek", "value": ", ".join(nw_ids) or "none",
                                   "fmt": "text", "sub": f"{len(nw_ids)} vs peer median {med:.0f}" if med is not None and pd.notna(med) else None,
                                   "help": OS_HELP["uid_list"]})
            if m:
                out["metrics"].append({"label": "Most used by peers", "value": m[0]["vendor"], "fmt": "text",
                                       "sub": f"{m[0]['peers']} of {len(peers)} peers"})
                real = {r["vendor"]: dl.our_uid_status(r["vendor"], setup) for r in m}
                out["charts"].append(_hbar(pd.Series({r["vendor"]: float(r["peers"]) for r in m}).sort_values(),
                                           f"Identity providers: peers using (of {len(peers)}) · bold = in our Prebid",
                                           fmt="int", highlight=[k for k, x in real.items() if x], help=OS_HELP["uid_peers"]))
                vt = pd.DataFrame([{"vendor": r["vendor"], "peers": r["peers"],
                                    "uid_real": dl.our_uid_label(real[r["vendor"]]),
                                    "uid_os": "✓" if r["focus"] else "—", "_hl": bool(real[r["vendor"]])} for r in m])
                vt = vt.sort_values(["_hl", "peers"], ascending=[False, False])
                out["tables"].append(_table(vt, [("vendor", "Identity provider", ""), ("uid_real", "Our Prebid", ""),
                                                 ("uid_os", "OpenSincera saw", ""), ("peers", "Peers using", "int")],
                                            title="Identity providers OpenSincera detects (ours first)", help=OS_HELP, hl_col="_hl"))
            names = dict(zip(v["domain"].astype(str), v.get("name", v["domain"]).astype(str)))
            rows = [{"name": names.get(d, d), "domain": d, "uid_count": len(x), "uid_list": ", ".join(x)} for d, x in ids.items()]
            out["tables"].append(_table(pd.DataFrame(rows), [("name", "Publisher", ""), ("domain", "Domain", ""),
                                                             ("uid_count", "Providers", "int"), ("uid_list", "Identity providers", "")],
                                        title="Identity providers by publisher (Newsweek first)", help=OS_HELP))
    if not mod.empty and "module_name" in mod:
        u = mod[[dl.is_user_id_module(n, c) for n, c in zip(mod["module_name"], mod.get("module_category", [None] * len(mod)))]].copy()
        if len(u):
            u["uid_module"] = u["module_name"].map(dl.uid_label)
            u["uid_vendor"] = u["module_name"].map(lambda n: dl.uid_module_vendor(n) or "")
            u["uid_pubs"] = pd.to_numeric(u.get("detected_count"), errors="coerce")
            st_ = [dl.our_uid_status(n, setup) for n in u["module_name"]]
            u["uid_real"] = [dl.our_uid_label(x) for x in st_]
            u["uid_os"] = ["✓" if dl.works_with(n, ours) else "—" for n in u["module_name"]]
            u["_hl"] = [bool(x) for x in st_]
            u = u.sort_values("uid_pubs", ascending=False)
            top = u.dropna(subset=["uid_pubs"])
            if len(top):
                out["metrics"].append({"label": "Most used UID module (market)", "value": str(top.iloc[0]["uid_module"]),
                                       "fmt": "text", "sub": f"{int(top.iloc[0]['uid_pubs']):,} publishers",
                                       "help": OS_HELP["uid_module"]})
                t20 = top.head(20)
                out["charts"].append(_hbar(t20.set_index("uid_module")["uid_pubs"].astype(float).sort_values(),
                                           "Most used Prebid user-ID modules, ecosystem-wide · bold = in our Prebid", fmt="int",
                                           highlight=t20.loc[t20["_hl"], "uid_module"].astype(str).tolist(),
                                           help=OS_HELP["uid_pubs"]))
            u = u.sort_values(["_hl", "uid_pubs"], ascending=[False, False])
            out["tables"].append(_table(u, [("uid_module", "UID module", ""), ("uid_vendor", "Company", ""),
                                            ("uid_real", "Our Prebid", ""), ("uid_os", "OpenSincera saw", ""),
                                            ("module_name", "Prebid module", ""),
                                            ("uid_pubs", "Publishers (90d)", "int")],
                                        title="All Prebid user-ID modules (ecosystem)", help=OS_HELP, hl_col="_hl"))
    if not out["charts"] and not out["tables"]:
        out["tables"].append({"title": "", "columns": [], "rows": [], "total": 0,
                              "note": "No user-ID data from OpenSincera yet."})


DEVICE_COLS = [("avg_ads_to_content_ratio", "A2CR %", "pct1", 100), ("avg_ad_units_in_view", "Ads in view", "num2", 1),
               ("average_refresh_rate", "Refresh (s)", "num1", 1), ("percentage_of_ad_slots_with_refresh", "Slots refreshing %", "pct1", 1)]
DEVICE_PCTL = [("avg_ads_to_content_ratio_percentile", "A2CR pctl"), ("average_refresh_rate_percentile", "Refresh pctl"),
               ("avg_ad_units_in_view_percentile", "Ads-in-view pctl")]


def _device(out, v):
    """OpenSincera › Mobile vs desktop: device-level A2CR, ads in view and refresh,
    with OpenSincera's percentile among all publishers."""
    import json
    out["note"] = ("Per device, from OpenSincera's page crawls. Percentile (pctl) = where the site ranks among all "
                   "publishers OpenSincera measures: 90 means a higher value than 90% of them. For A2CR and ads in "
                   "view a high percentile means a heavier ad load; for refresh, slower refresh.")
    v = v.assign(_nw=_is_nw(v)).sort_values(["_nw", "domain"], ascending=[False, True])
    rows = []
    for _, p in v.iterrows():
        try:
            d = json.loads(p.get("device_level_metrics") or "{}")
        except (TypeError, ValueError):
            d = {}
        if not isinstance(d, dict):
            d = {}
        row = {"name": p.get("name"), "domain": p.get("domain"), "_nw": bool(p["_nw"])}
        for dev in ("mobile", "desktop"):
            m = d.get(dev) if isinstance(d.get(dev), dict) else {}
            pc = m.get("percentile") if isinstance(m.get("percentile"), dict) else {}
            for k, _, _, mul in DEVICE_COLS:
                x = pd.to_numeric(m.get(k), errors="coerce")
                row[f"{dev}_{k}"] = x * mul if pd.notna(x) else None
            for k, _ in DEVICE_PCTL:
                row[f"{dev}_{k}"] = pd.to_numeric(pc.get(k), errors="coerce")
        rows.append(row)
    df = pd.DataFrame(rows)
    if df.empty or df.filter(like="mobile_").isna().all().all():
        out["tables"].append({"title": "", "columns": [], "rows": [], "total": 0,
                              "note": "OpenSincera has no device-level metrics for these sites yet."})
        return
    nw = df[df["_nw"]]
    if len(nw):
        n = nw.iloc[0]
        for dev in ("mobile", "desktop"):
            for k, lab, fmt, _ in DEVICE_COLS[:3]:
                pk = {"avg_ads_to_content_ratio": "avg_ads_to_content_ratio_percentile",
                      "avg_ad_units_in_view": "avg_ad_units_in_view_percentile",
                      "average_refresh_rate": "average_refresh_rate_percentile"}[k]
                x, pc = n.get(f"{dev}_{k}"), n.get(f"{dev}_{pk}")
                out["metrics"].append({"label": f"{dev.title()} {lab}", "fmt": "text",
                                       "value": None if pd.isna(x) else (f"{x:.1f}%" if fmt == "pct1" else f"{x:.2f}" if fmt == "num2" else f"{x:.0f}"),
                                       "sub": None if pd.isna(pc) else f"{int(pc)}th percentile",
                                       "help": OS_HELP.get(f"dev_{k}")})
    cols = [("name", "Publisher", ""), ("domain", "Domain", "")]
    for dev in ("mobile", "desktop"):
        cols += [(f"{dev}_{k}", f"{dev[0].upper()} {lab}", fmt) for k, lab, fmt, _ in DEVICE_COLS]
        cols += [(f"{dev}_{k}", f"{dev[0].upper()} {lab}", "int") for k, lab in DEVICE_PCTL]
    help_ = {**OS_HELP}
    for dev in ("mobile", "desktop"):
        for k, _, _, _ in DEVICE_COLS:
            help_[f"{dev}_{k}"] = f"{dev.title()}: " + OS_HELP.get(f"dev_{k}", "")
        for k, lab in DEVICE_PCTL:
            help_[f"{dev}_{k}"] = f"{dev.title()} percentile (pctl) among all publishers OpenSincera measures (0-100)."
    out["tables"].append(_table(df, cols, title="Mobile (M) and desktop (D) by publisher", help=help_))
    for dev in ("mobile",):
        s_ = df.dropna(subset=[f"{dev}_avg_ads_to_content_ratio"]).set_index("domain")[f"{dev}_avg_ads_to_content_ratio"].astype(float).sort_values()
        if len(s_):
            out["charts"].append(_hbar(s_, "Mobile A2CR % (lower is better)", fmt="num1",
                                       highlight=df.loc[df["_nw"], "domain"].astype(str).tolist(),
                                       help=OS_HELP["dev_avg_ads_to_content_ratio"]))


# ── Magnite: one tab, three views of the same source ─────────────────────
MAGNITE_SUBS = [["deals", "Deals"], ["dsp", "DSPs"], ["site", "Sites & sizes"]]
MAGNITE_NOTES = {
    "deals": "Magnite DV+ deal report: every deal plus Open Market, by DSP and format.",
    "dsp": "Magnite DV+ DSP report: all Magnite demand by DSP partner and site.",
    "site": "Magnite DV+ site report: all Magnite inventory by site, size and device.",
}


def magnite_all(q: Q, cfg):
    """The Magnite tab. All three views read Magnite's API; each is a separate
    Magnite report, so their totals can differ a little."""
    s = q.get("sub", "deals")
    s = s if s in MAGNITE_NOTES else "deals"
    out = {"deals": magnite, "dsp": dsp, "site": site}[s](q, cfg)
    out.update({"subtabs": MAGNITE_SUBS, "sub": s,
                "note": MAGNITE_NOTES[s] + " The three Magnite reports are pulled separately, so totals can differ slightly."})
    return out


TABS = {"site": site, "dsp": dsp, "magnite": magnite_all, "pubmatic": pubmatic, "opensincera": opensincera}


def _run(name: str, req: Request):
    fn = TABS.get(name)
    if not fn:
        return {"empty": f"Unknown tab {name}"}
    out = fn(Q(req), settings(store()))
    out["charts"] = [c for c in out.get("charts", []) if c]
    return out


@router.get("/api/tab/{name}.csv")
def tab_csv(name: str, request: Request):
    """The full first table of the tab (no row cap), as CSV."""
    tok = _LIMIT.set(10**9)
    try:
        out = _run(name, request)
    finally:
        _LIMIT.reset(tok)
    t = (out.get("tables") or [{}])[0]
    df = pd.DataFrame(t.get("rows", []), columns=[c["key"] for c in t.get("columns", [])])
    df.columns = [c["label"] for c in t.get("columns", [])]
    buf = io.StringIO()
    df.to_csv(buf, index=False)
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv",
                             headers={"Content-Disposition": f'attachment; filename="{name}.csv"'})


@router.get("/api/tab/{name}")
def tab(name: str, request: Request):
    return _clean(_run(name, request))
