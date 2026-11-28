"""Campaigns view — PMP deals (GAM + Magnite + Pubmatic), signals, drawer.

Ported from dashboard.py's PMP section (lines ~6185–7930 of the Streamlit
app; spec in docs/next_app.md). The quirks below are kept on purpose so the
numbers match the old view exactly:
- With no Deal Type selected, Pubmatic has no type restriction; GAM and
  Magnite fall back to their configured types.
- Pubmatic is windowed to its last 7 dates *before* the filters; GAM and
  Magnite after (anchored on the filtered frame's own max date).
- A deal's eCPM is the mean of its daily eCPMs; the KPI eCPM is weighted.
- Signals ignore every filter.

Split by cost, as campaigns.py: per-SSP labelled rows + signals + drawer
series are built once per data version; filters/window/grouping per request.
"""
from __future__ import annotations

import re
from datetime import timedelta
from functools import lru_cache

import numpy as np
import pandas as pd
from fastapi import APIRouter, Query

from . import campaigns as cmp
from .campaigns import _clean, dl, today_et
from .data import Store, settings, store

router = APIRouter()
KNOWN_FORMATS = {"Display", "Native", "Video", "CTV", "OLV", "Banner"}
PA_PD = {"Private Auction", "Preferred Deal", "PA", "PD"}
DEFAULT_TYPES = ["Private Auction", "Preferred Deal", "Private Marketplace"]
LOW_REV = 700.0  # $100/day × 7
PAGE_FIELDS = ["SSP", "Deal", "Deal Type", "Format", "DSP", "Seller", "Deal Source", "Team",
               "Paid Impressions", "Revenue", "eCPM", "Win Rate %", "Total Requests", "Bid Responses"]


def _parser(cfg: dict):
    names = cfg.get("deal_type_codes") or {}

    @lru_cache(maxsize=None)
    def parse(deal) -> tuple:
        """(deal_type_label, revenue_source, dsp, ad_format, floor) — dashboard.py _parse_deal."""
        if not isinstance(deal, str) or deal.strip() in ("", "NA", "0"):
            return (None, "Open Market", None, None, None)
        p = deal.split("_")
        dt = names.get(p[1]) if len(p) > 1 else None
        src = "Magnite" if len(p) > 3 and p[3].lower() == "magnite" else "Publisher"
        dsp = p[4] if len(p) > 4 else None
        fmt = next((x for x in p if x in KNOWN_FORMATS), None)
        fl = next((x for x in p if x.startswith("$")), None)
        return (dt, src, dsp, fmt, fl)
    return parse


def _ae(series: pd.Series, ae: dict) -> pd.Series:
    return series.astype("string").str.extract(dl.AE_TOKEN_RE, expand=False).map(ae)


def _date(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    return df


# ── per data version: labelled rows per SSP ──────────────────────────────
def _base(st: Store) -> dict:
    return st.derived("pmp_base", _build_base)


def _build_base(st: Store) -> dict:
    cfg = settings(st)
    ae = cfg.get("ae_names", {})
    aliases = cfg.get("deal_type_aliases") or {}
    parse = _parser(cfg)
    ssps = {s["name"]: s for s in cfg.get("ssps", [])}
    out = {}

    # Pubmatic: window first (dashboard.py 6443)
    p = st.get("pubmatic_deals")
    if ssps.get("Pubmatic", {}).get("enabled", True) and not p.empty:
        p = dl.window_last_n_days(_date(p), n=7)
        p = p.copy()
        p["deal_label"] = p["deal"].fillna(p.get("publisher_deal_id")).fillna(p.get("deal_meta_id").astype(str))
        p["ssp"] = "Pubmatic"
        p["seller_ae"] = _ae(p["deal"], ae)
        dt = p["deal"].map(lambda d: parse(d)[0])
        p["deal_type_label"] = dt.fillna(p["deal_type"].map(lambda v: aliases.get(v, v)) if "deal_type" in p else None)
        out["Pubmatic"] = p

    # GAM: label now, window after filters (6506)
    g = st.get("gam_pmp_deals")
    if ssps.get("GAM", {}).get("enabled", True) and not g.empty:
        g = _date(g)
        dcol = next((c for c in g.columns if "deal_name" in c or c == "deal"), None)
        if dcol:
            g = g.rename(columns={dcol: "deal_name"})
            ch = next((c for c in g.columns if "channel" in c), None)
            canon = {v: v for v in (cfg.get("deal_type_codes") or {}).values()} | aliases
            parsed_dt = g["deal_name"].map(lambda d: parse(d)[0])
            g["deal_type_label"] = (g[ch].map(canon).fillna(parsed_dt) if ch else parsed_dt)
            cm = ssps.get("GAM", {}).get("columns", {}) or {}

            def fb(col_cfg, idx):
                parsed = g["deal_name"].map(lambda d: parse(d)[idx])
                if col_cfg in ("[auto]", "N/A", "", None) or col_cfg not in g:
                    return parsed
                v = g[col_cfg].astype("string").str.strip().replace("", pd.NA)
                return v.fillna(parsed)
            g["ad_format"] = fb(cm.get("Format", "[auto]"), 3)
            g["dsp"] = fb(cm.get("DSP", ""), 2)
            scol = cm.get("Seller")
            if scol and scol in g:
                g["seller_ae"] = g[scol].map(ae)
            else:
                gc = st.get("gam_campaigns")
                sp = {}
                if not gc.empty and "salesperson" in gc:
                    sp = (gc.dropna(subset=["order_name"]).drop_duplicates("order_name")
                          .set_index("order_name")["salesperson"].map(dl.parse_gam_salesperson).to_dict())
                api = g["order_name"].map(sp) if "order_name" in g else pd.Series(pd.NA, index=g.index)
                regex = _ae(g["deal_name"], ae)
                if "order_name" in g:
                    regex = regex.fillna(_ae(g["order_name"], ae))
                g["seller_ae"] = api.where((g["deal_type_label"] != "Private Auction") & api.notna(), regex)
            rcol = next(c for c in [cm.get("Revenue"), "ad_server_cpm_and_cpc_revenue", "revenue"] if c and c in g)
            icol = next(c for c in [cm.get("Paid Impressions"), "ad_server_impressions", "impressions"] if c and c in g)
            ecol = next(c for c in [cm.get("eCPM"), "ad_server_average_ecpm", "ecpm"] if c and c in g)
            for src, dst in ((rcol, "_rev"), (icol, "_imp"), (ecol, "_ecpm")):
                g[dst] = pd.to_numeric(g[src], errors="coerce")
            out["GAM"] = g

    # Magnite (6628)
    m = st.get("magnite_deal_daily")
    if ssps.get("Magnite", {}).get("enabled", True) and not m.empty:
        m = _date(m)
        dem = st.get("magnite_deal_demand")
        dem_cols = [c for c in ("demand_type_ad_resp", "revenue_source") if c in dem]
        if not dem.empty and "deal_id" in dem and "deal_id" in m and dem_cols:  # optional lookup
            m = m.merge(dem[["deal_id", *dem_cols]].drop_duplicates("deal_id"),
                        on="deal_id", how="left", suffixes=("", "_dem"))
            if "revenue_source_dem" in m:
                m["revenue_source"] = m.get("revenue_source", pd.Series(pd.NA, index=m.index)).fillna(m["revenue_source_dem"])
        if "revenue_source" not in m:
            m["revenue_source"] = pd.NA
        m["revenue_source"] = m["revenue_source"].fillna("Publisher Deals")
        dem_t = m.get("demand_type_ad_resp", pd.Series(pd.NA, index=m.index)).replace({"": pd.NA, "-N/A-": pd.NA})
        m["deal_type_label"] = m["deal"].map(lambda d: parse(d)[0]).fillna(dem_t.map(lambda v: aliases.get(v, v)))
        m["ssp"] = "Magnite"
        m["seller_ae"] = _ae(m["deal"], ae)
        if "ad_format" not in m:
            m["ad_format"] = m["deal"].map(lambda d: parse(d)[3])
        if "partner" not in m:
            m["partner"] = m["deal"].map(lambda d: parse(d)[2])
        out["Magnite"] = m
    return out


# ── combined frame for the current filters ───────────────────────────────
def _combined(st: Store, cfg: dict, types: list[str], seller: str, am_ok) -> pd.DataFrame:
    base = _base(st)
    ssps = {s["name"]: s for s in cfg.get("ssps", [])}
    parts = []

    def people(df, col="seller_ae"):
        if seller and seller != "All":
            df = df[df[col] == seller]
        return am_ok(df, col)

    p = base.get("Pubmatic")
    if p is not None:
        p = people(p)
        if types:
            p = p[p["deal_type_label"].isin(types)]
        keys = ["ssp", "deal_label", "deal_type_label", "ad_format", "dsp", "seller_ae"] + (["deal_source"] if "deal_source" in p else [])
        a = p.groupby(keys, dropna=False, as_index=False).agg(
            imp=("paid_impressions", "sum"), rev=("revenue", "sum"), ecpm=("ecpm", "mean"),
            win=("win_rate", "mean"), req=("total_requests", "sum"), resp=("non_zero_bid_responses", "sum"))
        a = a.rename(columns={"ssp": "SSP", "deal_label": "Deal", "deal_type_label": "Deal Type", "ad_format": "Format",
                              "dsp": "DSP", "seller_ae": "Seller", "deal_source": "Deal Source", "imp": "Paid Impressions",
                              "rev": "Revenue", "ecpm": "eCPM", "win": "Win Rate %", "req": "Total Requests",
                              "resp": "Bid Responses"})
        parts.append(a)

    g = base.get("GAM")
    if g is not None:
        allowed = [t for t in (types or ssps["GAM"].get("deal_types", [])) if t in ssps["GAM"].get("deal_types", [])]
        if allowed:
            g = g[g["deal_type_label"].isin(allowed)]
            g = people(g)
            if types:
                g = g[g["deal_type_label"].isin(types)]
            g = dl.window_last_n_days(g, n=7)
            a = g.groupby(["deal_name", "deal_type_label", "ad_format", "dsp", "seller_ae"], dropna=False,
                          as_index=False).agg(imp=("_imp", "sum"), rev=("_rev", "sum"), ecpm=("_ecpm", "mean"))
            a = a.rename(columns={"deal_name": "Deal", "deal_type_label": "Deal Type", "ad_format": "Format", "dsp": "DSP",
                                  "seller_ae": "Seller", "imp": "Paid Impressions", "rev": "Revenue", "ecpm": "eCPM"})
            a["SSP"] = "GAM"
            for c in ("Win Rate %", "Total Requests", "Bid Responses"):
                a[c] = None
            parts.append(a)

    m = base.get("Magnite")
    if m is not None:
        allowed = [t for t in (types or ssps["Magnite"].get("deal_types", [])) if t in ssps["Magnite"].get("deal_types", [])]
        m = m[m["deal_type_label"].isin(allowed)]
        m = people(m)
        m = dl.window_last_n_days(m, n=7)
        keys = ["ssp", "deal", "deal_type_label", "ad_format", "partner", "seller_ae", "revenue_source"]
        for k in keys:
            if k not in m:
                m[k] = "Magnite" if k == "ssp" else pd.NA
        a = m.groupby(keys, dropna=False, as_index=False).agg(
            imp=("paid_impression", "sum"), rev=("publisher_gross_revenue", "sum"), ecpm=("ecpm", "mean"),
            req=("bid_requests", "sum"), resp=("bid_responses", "sum"))
        a["win"] = (a["imp"] / a["req"] * 100).where(a["req"] > 0)
        a = a.rename(columns={"ssp": "SSP", "deal": "Deal", "deal_type_label": "Deal Type", "ad_format": "Format",
                              "partner": "DSP", "seller_ae": "Seller", "revenue_source": "Deal Source",
                              "imp": "Paid Impressions", "rev": "Revenue", "ecpm": "eCPM", "win": "Win Rate %",
                              "req": "Total Requests", "resp": "Bid Responses"})
        parts.append(a)

    parts = [x for x in parts if not x.empty]
    if not parts:
        return pd.DataFrame(columns=PAGE_FIELDS)
    df = pd.concat(parts, ignore_index=True).sort_values("Revenue", ascending=False, kind="stable")
    df["DSP"] = df["DSP"].replace(cfg.get("dsp_aliases") or {})
    fa = cfg.get("format_aliases") or {}
    df["Format"] = df["Format"].map(lambda f: dl.canonicalize_format(f, fa))
    if "Deal Source" not in df:
        df["Deal Source"] = pd.NA
    df["Deal Source"] = df["Deal Source"].replace(cfg.get("deal_source_aliases") or {})
    blank = df["Deal Source"].isna() | (df["Deal Source"].astype("string").str.strip() == "")
    df.loc[blank, "Deal Source"] = df.loc[blank, "SSP"].map(
        {s["name"]: s.get("deal_source_default") for s in cfg.get("ssps", [])})
    df["Team"] = df["Deal"].astype("string").str.extract(r"_Team-(USA|INTL)_", expand=False).map(
        cfg.get("team_names", {"USA": "USA", "INTL": "International"}))
    return df.reset_index(drop=True)


def _floor(cfg: dict):
    by_type = cfg.get("pmp_floors_by_deal_type") or {}

    def f(deal, dtype):
        v = dl.pmp_deal_floor(deal)
        if v is None:
            v = by_type.get(dtype) if isinstance(dtype, str) else None
        return float(v) if v is not None else None
    return f


# ── signals (filter-independent) + drawer series, per data version ───────
def _signals(st: Store) -> dict:
    return st.derived("pmp_signals", _build_signals)


def _build_signals(st: Store) -> dict:
    cfg = settings(st)
    ae = cfg.get("ae_names", {})
    aliases = cfg.get("deal_type_aliases") or {}
    parse = _parser(cfg)
    today = today_et()
    out = {"momentum": [], "momentum_counts": [0, 0], "no_delivery": [], "stale": []}

    # spend momentum (6231)
    frames = []
    g = st.get("gam_pmp_deals")
    if not g.empty and "date" in g and "ad_server_cpm_and_cpc_revenue" in g:
        g = g.copy()
        ch = next((c for c in g.columns if "channel" in c), None)
        if ch:
            g = g[g[ch].isin(PA_PD)]
        dcol = next((c for c in g.columns if "deal_name" in c), "order_name")
        frames.append(pd.DataFrame({"deal": g[dcol], "_date": g["date"], "_rev": g["ad_server_cpm_and_cpc_revenue"]}).dropna(subset=["deal"]))
    m = st.get("magnite_deal_daily")
    if not m.empty:
        mm = m[m["deal"].map(lambda d: parse(d)[0]).isin(PA_PD)]
        frames.append(pd.DataFrame({"deal": mm["deal"], "_date": mm["date"], "_rev": mm["publisher_gross_revenue"]}))
    p = st.get("pubmatic_deals")
    if not p.empty:
        p = p.copy()
        p["deal_label"] = p["deal"].fillna(p.get("publisher_deal_id"))
        t = p["deal_type"].map(lambda v: aliases.get(v, v)) if "deal_type" in p else pd.Series(pd.NA, index=p.index)
        t = t.where(t.isin(PA_PD), p["deal"].map(lambda d: parse(d)[0]))
        pp = p[t.isin(PA_PD)]
        frames.append(pd.DataFrame({"deal": pp["deal_label"], "_date": pp["date"], "_rev": pp["revenue"]}))
    if frames:
        allm = pd.concat(frames, ignore_index=True)
        allm["_date"] = pd.to_datetime(allm["_date"], errors="coerce")
        allm["_rev"] = pd.to_numeric(allm["_rev"], errors="coerce")
        res = dl.spend_momentum(allm, "deal", "_rev")
        mdf = res[0] if isinstance(res, tuple) else res
        if mdf is not None and len(mdf):
            out["momentum"] = [{"deal": r["deal"], "name": dl.pmp_deal_display_name(r["deal"])[0],
                                "prior": r.get("_prior_rev"), "recent": r.get("_recent_rev"),
                                "delta": r.get("_delta"), "pct": r.get("_pct")} for r in mdf.to_dict("records")]
            d = pd.to_numeric(mdf["_delta"], errors="coerce")
            out["momentum_counts"] = [int((d > 0).sum()), int((d < -0.5).sum())]

    # no delivery (6986)
    pa = st.get("gam_pa_metadata")
    lbd = st.get("pmp_last_bid_date")
    last_bid = dict(zip(lbd["deal_key"].astype(str), lbd["last_bid_date"].astype(str))) if not lbd.empty else {}
    if not pa.empty:
        g = st.get("gam_pmp_deals")
        delivering = set()
        if not g.empty:
            dcol = next((c for c in g.columns if "deal_name" in c), None)
            icol = next((c for c in g.columns if "impression" in c), None)
            if dcol and icol:
                s = g.groupby(dcol)[icol].apply(lambda x: pd.to_numeric(x, errors="coerce").sum())
                delivering = set(s[s > 0].index)
            elif dcol:
                delivering = set(g[dcol].dropna())
        nd = pa[~pa["auction_name"].isin(delivering)]
        nd = nd[nd["deal_status"].astype(str).str.upper() != "CANCELED"]
        tok = nd["auction_name"].astype("string").str.extract(dl.AE_TOKEN_RE, expand=False)
        nd = nd[tok != "OpenAuction"]
        for r in nd.to_dict("records"):
            t = re.search(dl.AE_TOKEN_RE, str(r["auction_name"]))
            code = t.group(1) if t else None
            lb = last_bid.get(str(r["auction_name"]))
            lb = None if lb in (None, "None", "nan", "") else lb
            idle = dl.idle_days(lb, str(r.get("create_time") or "")[:10] or None, today)
            parts = str(r["auction_name"]).split("_")
            out["no_delivery"].append({
                "deal": r["auction_name"], "name": dl.pmp_deal_display_name(r["auction_name"])[0],
                "seller": ae.get(code, code) if code else "Unassigned",
                "type": (cfg.get("deal_type_codes") or {}).get(parts[1]) if len(parts) > 1 else None,
                "status": str(r.get("deal_status") or ""), "floor": r.get("floor_price_usd"),
                "idle": idle, "band": dl.inactivity_band(idle), "created": str(r.get("create_time") or "")[:10]})

    # stale (7256)
    if not lbd.empty:
        s = lbd.copy().replace({"None": pd.NA, "nan": pd.NA, "": pd.NA})
        stale_cut = (today - timedelta(days=90)).isoformat()
        seen_cut = (today - timedelta(days=int(cfg.get("stale_seen_window_days") or 7))).isoformat()
        s = s[dl.stale_deal_mask(s, stale_cut) & dl.recently_seen_mask(s, seen_cut)]
        rows = []
        for r in s.to_dict("records"):
            idle = dl.idle_days(r.get("last_bid_date"), r.get("first_seen_date"), today)
            rows.append({"deal": r["deal_key"], "name": dl.pmp_deal_display_name(r["deal_key"])[0], "ssp": r.get("ssp"),
                         "last_bid": r.get("last_bid_date"), "first_seen": r.get("first_seen_date"),
                         "idle": idle, "band": dl.idle_band(idle)})
        out["stale"] = sorted(rows, key=lambda x: -(x["idle"] or 0))
    return _clean(out)


def _daily(st: Store) -> dict:
    return st.derived("pmp_daily", _build_daily)


def _build_daily(st: Store) -> dict:
    parts = []
    g = st.get("gam_pmp_deals")
    if not g.empty:
        dcol = next((c for c in g.columns if "deal_name" in c or c == "deal"), None)
        if dcol:
            parts.append(pd.DataFrame({"ssp": "GAM", "deal": g[dcol].astype(str), "date": g["date"],
                                       "revenue": g.get("ad_server_cpm_and_cpc_revenue")}))
    b = st.get("gam_deal_bid_daily")
    if not b.empty and "programmatic_deal_name" in b:
        parts.append(pd.DataFrame({"ssp": "GAM", "deal": b["programmatic_deal_name"].astype(str), "date": b["date"],
                                   "total_requests": b.get("deals_bid_requests"), "bid_responses": b.get("deals_bids")}))
    m = st.get("magnite_deal_daily")
    if not m.empty:
        parts.append(pd.DataFrame({"ssp": "Magnite", "deal": m["deal"], "date": m["date"],
                                   "revenue": m.get("publisher_gross_revenue"),
                                   "total_requests": m.get("bid_requests"), "bid_responses": m.get("bid_responses")}))
    p = st.get("pubmatic_deals")
    if not p.empty:
        lab = p["deal"].fillna(p.get("publisher_deal_id")).fillna(p.get("deal_meta_id").astype(str)).astype(str)
        parts.append(pd.DataFrame({"ssp": "Pubmatic", "deal": lab, "date": p["date"], "revenue": p.get("revenue"),
                                   "total_requests": p.get("total_requests"),
                                   "bid_responses": p.get("non_zero_bid_responses")}))
    if not parts:
        return {}
    d = pd.concat(parts, ignore_index=True)
    out = {}
    for col in ("revenue", "total_requests", "bid_responses"):
        if col not in d:
            continue
        series, dates = dl.daily_series_by_deal(d, col)
        out[col] = series
        out[f"{col}_dates"] = [pd.Timestamp(x).date().isoformat() for x in dates]
    return out


# ── routes ───────────────────────────────────────────────────────────────
def _am_filter(cfg: dict, manager: list[str]):
    ae, am = cfg.get("ae_names", {}), cfg.get("account_managers", {}) or {}
    by_name = {ae.get(c, c): a for c, a in am.items() if a}

    def f(df, col="seller_ae"):
        if not manager or df is None or df.empty or col not in df:
            return df
        return df[df[col].fillna("").map(by_name).fillna("Unassigned").replace("", "Unassigned").isin(manager)]
    return f


@router.get("/api/pmp")
def pmp(seller: str = "All", manager: list[str] = Query([]), deal_type: list[str] | None = Query(None),
        ssp: list[str] = Query([]), dsp: list[str] = Query([]), format: list[str] = Query([]),
        source: list[str] = Query([]), team: list[str] = Query([]), low_rev: bool = False,
        advertiser: list[str] = Query([]), status: list[str] | None = Query(None)):
    st = store()
    cfg = settings(st)
    type_opts = sorted({t for s in cfg.get("ssps", []) if s.get("enabled", True) for t in s.get("deal_types", [])})
    if deal_type is None:
        deal_type = [t for t in DEFAULT_TYPES if t in type_opts]
    deal_type = [t for t in deal_type if t]
    df = _combined(st, cfg, deal_type, seller, _am_filter(cfg, manager))
    options = {"deal_type": type_opts, "deal_type_default": [t for t in DEFAULT_TYPES if t in type_opts],
               "ssp": [s["name"] for s in cfg.get("ssps", []) if s.get("enabled", True)]}
    for col, key in (("DSP", "dsp"), ("Format", "format"), ("Deal Source", "source"), ("Team", "team")):
        options[key] = sorted(x for x in df[col].dropna().unique()) if col in df else []
    prefilter = df
    for col, sel in (("SSP", ssp), ("DSP", dsp), ("Format", format), ("Deal Source", source), ("Team", team)):
        if sel:
            df = df[df[col].isin(sel)]

    floor = _floor(cfg)
    df = df.copy()
    df["floor"] = [floor(d, t) for d, t in zip(df["Deal"], df["Deal Type"])] if len(df) else []
    df["band"] = [dl.ecpm_floor_band(e, f) for e, f in zip(df["eCPM"], df["floor"])] if len(df) else []

    # KPIs (6939) — Direct comparison uses the Direct view under the same filters
    rev, imp = float(df["Revenue"].sum()), float(df["Paid Impressions"].sum())
    direct = cmp.filtered_direct(seller, advertiser, [], status, [], manager)
    d_rev = float(direct["ad_server_cpm_and_cpc_revenue"].sum()) if len(direct) else None
    d_imp = float(direct["lifetime_impressions_delivered"].sum()) if len(direct) else None
    d_ecpm = (d_rev / d_imp * 1000) if d_rev and d_imp else None
    summ = dl.floor_breach_summary(
        [{"deal": d, "type": t, "ecpm": e, "floor": f, "impressions": i} for d, t, e, f, i in zip(
            df["Deal"], df["Deal Type"], df["eCPM"], df["floor"], df["Paid Impressions"])])
    mix = df["Deal Type"].map({v: k for k, v in (cfg.get("deal_type_codes") or {}).items()}).value_counts()
    kpis = {"revenue": rev, "impressions": imp, "ecpm": (rev / imp * 1000) if imp else None, "count": int(len(df)),
            "direct_rev": d_rev, "direct_ecpm": d_ecpm, "below_floor": summ["n"] if summ else 0,
            "mix": {k: int(mix.get(k, 0)) for k in ("PG", "PD", "PA", "PMP") if mix.get(k, 0)}}
    banner = None
    if summ:
        w = summ["worst"]
        code = {v: k for k, v in (cfg.get("deal_type_codes") or {}).items()}.get(w["type"], "")
        banner = {"n": summ["n"], "left": summ["left"], "code": code,
                  "name": dl.pmp_deal_display_name(w["deal"])[0], "ecpm": w["ecpm"], "floor": w["floor"],
                  "impressions": w["impressions"], "worst_left": w["left"]}

    dv = cmp._dv(st)
    table = df if low_rev else df[df["Revenue"].fillna(0) >= LOW_REV]
    rows = []
    for r in table.to_dict("records"):
        prim, sub = dl.pmp_deal_display_name(r["Deal"])
        rows.append({**{k: r.get(k) for k in PAGE_FIELDS}, "floor": r["floor"], "band": r["band"],
                     "name": prim, "sub": sub,
                     "attention": dv.get("attn_by_order", {}).get(r["Deal"]),
                     "attention_prior": dv.get("attn_prior_by_order", {}).get(r["Deal"]),
                     "sivt": dv.get("sivt_by_order", {}).get(r["Deal"]),
                     "sivt_prior": dv.get("sivt_prior_by_order", {}).get(r["Deal"]),
                     "givt": dv.get("givt_by_order", {}).get(r["Deal"]),
                     "givt_prior": dv.get("givt_prior_by_order", {}).get(r["Deal"])})
    for r in rows:
        r["attention_band"] = dl.attention_band(r["attention"]) if r["attention"] is not None else None
        for k in ("sivt", "givt"):
            r[f"{k}_band"] = dl.ivt_band(r[k]) if r[k] is not None else None
    daily = _daily(st)
    spark = daily.get("revenue", {})
    for r in rows:
        r["spark"] = spark.get((str(r["SSP"]), str(r["Deal"])))
    return _clean({"rows": rows, "count": int(len(df)), "hidden": int(len(df) - len(table)), "kpis": kpis,
                   "banner": banner, "options": options, "applied_deal_type": deal_type,
                   "signals": _signals(st), "has_data": bool(len(prefilter))})


@router.get("/api/pmp/deal")
def pmp_deal(ssp: str, deal: str):
    st = store()
    d = _daily(st)
    key = (ssp, deal)
    return _clean({k: {"values": d.get(k, {}).get(key), "dates": d.get(f"{k}_dates")}
                   for k in ("revenue", "total_requests", "bid_responses")})


def warm(st: Store) -> None:
    _base(st), _signals(st), _daily(st)
