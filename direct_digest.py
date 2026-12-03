#!/usr/bin/env python3
"""Daily email to adops@: the Direct campaigns that need a look today.

One email a day, after the morning sweep, listing every in-flight Direct line
item with a problem: no delivery, not set to deliver (paused, needs creatives),
behind pace or set to miss its goal, viewability / CTR /
video completion below benchmark or dropping sharply yesterday, high invalid
traffic, and lines running well ahead of pace.

It grades lines exactly as the dashboard's Campaigns view does: the rows come
from ``next/api/campaigns._build`` (same benchmarks, bands, DV joins and
settings), and the decision of what counts as an issue is
``dashboard_logic.direct_line_issues`` (tested in tests/test_direct_digest.py).

Schedule: Azure Logic App ``la-sched-yield-direct-digest`` every day at 09:00 ET, with an
11:00 ET backup run that only sends if the 09:00 one didn't
(docs/azure_scheduler.md). The first run whose GAM data reaches yesterday
sends; later runs that day are quiet (``direct_digest_log``). The 09:00 run
sends even if yesterday's GAM data hasn't landed, and says how old it is.

Env: DATABASE_URL; MAIL_WEBHOOK_URL (adops@ flow) or AGENTMAIL_API_KEY +
AGENTMAIL_INBOX_ID; DIRECT_DIGEST_TO / DIRECT_DIGEST_CC (comma lists; To defaults to
Roger only).

  python direct_digest.py --dry-run      # print the email, send nothing
  python direct_digest.py --html out.html --dry-run
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import logging
import math
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import sqlalchemy as sa

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import dashboard_logic as dl  # noqa: E402

log = logging.getLogger("direct_digest")
ET = ZoneInfo("America/New_York")
DEFAULT_TO = "roger.hirano@newsweek.com"
DASHBOARD_URL = os.environ.get("DASHBOARD_URL") or "https://adops.azurewebsites.net"
# Runs at or after this ET hour are the day's last attempt: they send even if
# yesterday's GAM data is missing (and say so).
FINAL_HOUR_ET = int(os.environ.get("DIRECT_DIGEST_FINAL_HOUR_ET") or 9)
TABLES = ("gam_campaigns", "dv_attention", "dv_ivt", "dashboard_settings")
GAM_NETWORK_ID = "22541732127"  # Newsweek's GAM network; secret GAM_NETWORK_ID wins
SEVERITY = {"critical": "Act today", "watch": "Watch"}


# ── data ────────────────────────────────────────────────────────────────
def load_lines(engine) -> tuple[pd.DataFrame, dict]:
    """The Campaigns view's prepared Direct frame and the dashboard settings."""
    from next.api import campaigns
    from next.api.data import TABLES as API_TABLES, Snapshot, settings

    frames = {}
    with engine.connect() as c:
        for t in TABLES:
            cols = API_TABLES.get(t) or "*"
            try:
                frames[t] = pd.read_sql(sa.text(f'SELECT {cols} FROM "{t}"'), c)
            except Exception:  # noqa: BLE001 — a missing DV table must not stop the email
                c.rollback()
                log.warning("table %s unavailable", t)
                frames[t] = pd.DataFrame()
    snap = Snapshot(engine, frames, 1)
    df = campaigns._build(snap)
    if not df.empty:
        df["ivt_monitored"] = ivt_volume(frames.get("dv_ivt"), df, campaigns._dv(snap)["ivt_col"], campaigns._key)
    return df, settings(snap)


def ivt_volume(ivt: pd.DataFrame | None, df: pd.DataFrame, col: str, key) -> list:
    """DV monitored ads on each line's latest DV day: the sample behind its
    SIVT share (a 100% share on 5 ads is noise)."""
    if ivt is None or ivt.empty or "monitored_ads" not in ivt:
        return [None] * len(df)
    v = ivt.copy()
    v["line_item_id"] = v["line_item_id"].astype("string").str.replace(r"\.0$", "", regex=True)
    v["monitored_ads"] = pd.to_numeric(v["monitored_ads"], errors="coerce").fillna(0)
    v["date"] = pd.to_datetime(v["date"], errors="coerce")
    if col == "line_item_name":
        v[col] = v[col].astype(str).str.replace(r"^#\d+\s+", "", regex=True)
    last = v.groupby(col)["date"].transform("max")
    vol = v[v["date"] == last].groupby(col)["monitored_ads"].sum().to_dict()
    return [vol.get(key(r, col)) for r in df.to_dict("records")]


def data_day(df: pd.DataFrame, today: date) -> date:
    """Latest full day in the GAM pull (its report_end), else yesterday."""
    if "report_end" in df and df["report_end"].notna().any():
        d = pd.to_datetime(df["report_end"].astype(str).str[:10], format="%Y-%m-%d", errors="coerce").max()
        if pd.notna(d):
            return d.date()
    return today - timedelta(days=1)


# ── paid social (Meta + LinkedIn) ──────────────────────────────────────
def load_social(engine, day: date, rules: dict | None = None) -> dict | None:
    """The social section: campaigns with issues as of ``day``, how many were
    checked, and a note per platform whose data doesn't reach ``day`` (those
    platforms are not graded — never flag on stale numbers). None when the
    social tables don't exist yet (the section is left out)."""
    try:
        with engine.connect() as c:
            status = pd.read_sql(sa.text("SELECT platform, report_date FROM social_feed_status"), c)
            camps = pd.read_sql(sa.text("SELECT * FROM social_campaigns"), c)
            daily = pd.read_sql(sa.text(
                "SELECT platform, campaign_id, date, spend FROM social_campaign_daily WHERE date <= :d"),
                c, params={"d": day})
    except Exception as exc:  # noqa: BLE001 — no social tables yet, or the read failed
        log.warning("social tables unavailable (%s)", str(exc)[:200])
        return None
    notes, fresh = [], set()
    for r in status.to_dict("records"):
        rd = dl._d(r["report_date"])
        label = dl.SOCIAL_PLATFORM_LABEL.get(r["platform"], r["platform"])
        if rd is not None and rd >= day:
            fresh.add(r["platform"])
        else:
            notes.append(f"{label} data only reaches {rd:%a %b} {rd.day}, so its campaigns weren't checked today."
                         if rd else f"No {label} data loaded, so its campaigns weren't checked today.")
    by_id: dict = {}
    for r in daily.to_dict("records"):
        by_id.setdefault((r["platform"], str(r["campaign_id"])), []).append(r)
    found, checked = [], 0
    for c in camps.to_dict("records"):
        if c["platform"] not in fresh:
            continue
        rows = by_id.get((c["platform"], str(c["campaign_id"])), [])
        issues = dl.social_campaign_issues(c, rows, day, rules)
        start, end = dl._d(c.get("start_date")), dl._d(c.get("end_date"))
        if issues:
            found.append({"row": c, "issues": issues,
                          "severity": "critical" if any(i["severity"] == "critical" for i in issues) else "watch",
                          "spent": sum(float(x.get("spend") or 0) for x in rows)})
        if start and start <= day and (end is None or end > day) and dl.social_in_scope(c, rules):
            checked += 1
    found.sort(key=lambda f: (f["severity"] != "critical", -(float(f["row"].get("budget") or 0))))
    return {"found": found, "checked": checked, "notes": notes}


# ── live GAM checks: creatives + delivery forecast ──────────────────────
GAM_V = "v202605"


def _gam_client():
    import tempfile

    from googleads import ad_manager, oauth2
    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
        f.write(os.environ["GAM_SERVICE_ACCOUNT_JSON"])
        key = f.name
    try:
        oc = oauth2.GoogleServiceAccountClient(key, "https://www.googleapis.com/auth/dfp")
        oc.Refresh()
    finally:
        os.unlink(key)
    network = os.environ.get("GAM_NETWORK_ID") or GAM_NETWORK_ID
    return ad_manager.AdManagerClient(oc, "NewsweekDashboard/1.0", network_code=network)


ADMANAGER_REST = "https://admanager.googleapis.com/v1"


def change_log(since: datetime, line_ids: set) -> tuple[dict, dict]:
    """Who changed which line item since ``since``, from GAM's change log
    (Ad Manager REST API v1, networks.changeEvents; the SOAP API has no
    user attribution). Returns ({line_id: [{when, who, op}]}, stats).
    Read-only. Raises if the API refuses — callers treat that as "unknown"."""
    from google.auth.transport.requests import AuthorizedSession
    from google.oauth2 import service_account

    creds = service_account.Credentials.from_service_account_info(
        json.loads(os.environ["GAM_SERVICE_ACCOUNT_JSON"]),
        scopes=["https://www.googleapis.com/auth/admanager"])
    s = AuthorizedSession(creds)
    net = os.environ.get("GAM_NETWORK_ID") or GAM_NETWORK_ID
    # GAM runs this on its Change_History table and only executes a closed
    # time range: both bounds, whole seconds, quoted (probed 2026-12-01).
    t0 = since.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    t1 = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    flt = f'changeTime >= "{t0}" AND changeTime <= "{t1}" AND resourceType = "LINE_ITEM"'
    url = f"{ADMANAGER_REST}/networks/{net}/changeEvents"
    events, token = [], None
    while True:
        params = {"pageSize": 1000, "filter": flt, **({"pageToken": token} if token else {})}
        r = s.get(url, params=params, timeout=60)
        if r.status_code >= 400:
            raise RuntimeError(f"GAM change log HTTP {r.status_code}: {r.text[:200]}")
        j = r.json()
        events += j.get("changeEvents") or []
        token = j.get("nextPageToken")
        if not token or len(events) > 50_000:
            break
    names: dict = {}
    out: dict = {}
    li_events = [e for e in events if str(e.get("resourceType", "LINE_ITEM")) == "LINE_ITEM"]
    for e in li_events:
        lid = str(e.get("entityId"))
        if lid not in line_ids:
            continue
        u = e.get("user")
        if u and u not in names:
            try:
                r = s.get(f"{ADMANAGER_REST}/{u}", timeout=30)
                names[u] = (r.json().get("displayName") if r.status_code < 400 else None) or None
            except Exception:  # noqa: BLE001
                names[u] = None
        out.setdefault(lid, []).append({"when": e.get("changeTime"), "who": names.get(u) if u else None,
                                        "op": e.get("operationType")})
    stats = {"events": len(events), "line_item_events": len(li_events),
             "for_checked_lines": sum(len(v) for v in out.values()),
             "with_user": sum(1 for v in out.values() for e in v if e["who"]),
             "users_seen": len(names), "names_resolved": sum(1 for v in names.values() if v)}
    return out, stats


def _gam_all(svc, method, where):
    """Every result of a PQL statement, paged 500 at a time."""
    from googleads import ad_manager
    sb = ad_manager.StatementBuilder(version=GAM_V).Where(where).Limit(500)
    out = []
    while True:
        page = getattr(svc, method)(sb.ToStatement())
        res = list(getattr(page, "results", None) or [])
        out += res
        if len(res) < 500:
            return out
        sb.offset += 500


def _gam_date(v, with_time: bool = False) -> str | None:
    if v is None or getattr(v, "date", None) is None:
        return None
    d = v.date
    out = f"{d.year:04d}-{d.month:02d}-{d.day:02d}"
    return f"{out} {v.hour:02d}:{v.minute:02d}" if with_time else out


def _tree(node):
    """GAM custom targeting (zeep objects) → plain dict for dashboard_logic."""
    if node is None:
        return None
    if getattr(node, "keyId", None) is not None:
        return {"key": node.keyId, "op": str(node.operator), "vals": list(node.valueIds or [])}
    return {"logic": str(getattr(node, "logicalOperator", "AND")),
            "children": [_tree(c) for c in (getattr(node, "children", None) or [])]}


def _dv_keys(client) -> dict | None:
    """DV's pre-bid keys in GAM: ids (DV Invalid Traffic Avoidance, values 0/1)
    and vlp (DV Viewability Level Prediction, values 0-10). None if missing."""
    ct = client.GetService("CustomTargetingService", version=GAM_V)
    try:
        keys = {k.name: k.id for k in _gam_all(ct, "getCustomTargetingKeysByStatement", "name IN ('ids', 'vlp')")}
        if "ids" not in keys:
            return None
        out = {"ids": keys["ids"], "vlp": keys.get("vlp"), "vlp_names": {}}
        for k in keys.values():
            for v in _gam_all(ct, "getCustomTargetingValuesByStatement", f"customTargetingKeyId = {k}"):
                if k == keys["ids"]:
                    out[f"ids_{v.name}"] = v.id
                else:
                    out["vlp_names"][str(v.id)] = str(v.name)
        return out if "ids_1" in out else None
    except Exception as exc:  # noqa: BLE001 — the DV checks are skipped, nothing else
        log.warning("DV targeting keys unavailable: %s", str(exc)[:200])
        return None


def gam_checks(line_ids: list[str]) -> dict[str, dict]:
    """{line_item_id: {placeholders, licas, video, skip_inventory_check,
    forecast}} from GAM for these lines. Read-only."""
    if not line_ids:
        return {}
    client = _gam_client()
    li_svc = client.GetService("LineItemService", version=GAM_V)
    lica_svc = client.GetService("LineItemCreativeAssociationService", version=GAM_V)
    cr_svc = client.GetService("CreativeService", version=GAM_V)
    fc_svc = client.GetService("ForecastService", version=GAM_V)
    ids = [int(x) for x in line_ids]
    out: dict[str, dict] = {}
    dv = _dv_keys(client)
    for i in range(0, len(ids), 300):
        chunk = ",".join(map(str, ids[i:i + 300]))
        for li in _gam_all(li_svc, "getLineItemsByStatement", f"id IN ({chunk})"):
            goal = getattr(getattr(li, "primaryGoal", None), "units", None)
            out[str(li.id)] = {
                "placeholders": [{"w": p.size.width, "h": p.size.height, "size_type": p.creativeSizeType}
                                 for p in (li.creativePlaceholders or [])],
                "licas": [], "video": str(li.environmentType) == "VIDEO_PLAYER",
                "skip_inventory_check": bool(getattr(li, "skipInventoryCheck", False)),
                "forecast": None,
                # For the ASAP rule and the day-to-day change report.
                "delivery_rate": str(getattr(li, "deliveryRateType", "") or ""),
                "notes": str(getattr(li, "notes", "") or ""),
                "status": str(getattr(li, "status", "") or ""),
                "start": _gam_date(getattr(li, "startDateTime", None)),
                "end": None if getattr(li, "unlimitedEndDateTime", False) else _gam_date(getattr(li, "endDateTime", None)),
                "goal": int(goal) if goal not in (None, -1) else None,
                "priority": getattr(li, "priority", None),
                "targeting_hash": hashlib.sha1(str(getattr(li, "targeting", "")).encode()).hexdigest()[:12],
                "modified": _gam_date(getattr(li, "lastModifiedDateTime", None), with_time=True),
            }
            if dv:
                tree = _tree(getattr(getattr(li, "targeting", None), "customTargeting", None))
                out[str(li.id)]["ivt_avoidance"] = dl.ids_excluded(tree, dv["ids"], dv["ids_1"], dv.get("ids_0"))
                out[str(li.id)]["vlp_floor"] = dl.vlp_floor(tree, dv["vlp"], dv["vlp_names"]) if dv.get("vlp") else None
    # LICAs in small batches, retried: GAM answers a long lineItemId IN (...)
    # with a bare SERVER_ERROR now and then.
    for i in range(0, len(ids), 25):
        chunk = ",".join(map(str, ids[i:i + 25]))
        for attempt in range(3):
            try:
                rows = _gam_all(lica_svc, "getLineItemCreativeAssociationsByStatement",
                                f"lineItemId IN ({chunk})")
                break
            except Exception:  # noqa: BLE001
                if attempt == 2:
                    raise
                time.sleep(3 * (attempt + 1))
        for la in rows:
            if str(la.lineItemId) in out and str(la.status) != "DELETED":
                out[str(la.lineItemId)]["licas"].append({
                    "creative_id": la.creativeId, "status": str(la.status),
                    "sizes": [(z.width, z.height) for z in (getattr(la, "sizes", None) or [])]})
    # Creative sizes for LICAs without an override.
    need = sorted({la["creative_id"] for g in out.values() for la in g["licas"] if not la["sizes"]})
    size = {}
    for i in range(0, len(need), 300):
        for c in _gam_all(cr_svc, "getCreativesByStatement", f"id IN ({','.join(map(str, need[i:i + 300]))})"):
            if getattr(c, "size", None) is not None:
                size[c.id] = (c.size.width, c.size.height)
    for g in out.values():
        for la in g["licas"]:
            if not la["sizes"] and la["creative_id"] in size:
                la["sizes"] = [size[la["creative_id"]]]
    # Delivery forecast, one line at a time: one bad line fails a whole batch.
    for lid, g in out.items():
        if g["skip_inventory_check"]:
            continue
        try:
            fc = fc_svc.getDeliveryForecastByIds([int(lid)], {"ignoredLineItemIds": []})
            for f in (getattr(fc, "lineItemDeliveryForecasts", None) or []):
                g["forecast"] = {"predicted": f.predictedDeliveryUnits, "delivered": f.deliveredUnits}
        except Exception as exc:  # noqa: BLE001 — paused/not-forecastable lines error out
            log.info("no GAM forecast for %s: %s", lid, str(exc)[:120])
    return out


# ── issues ──────────────────────────────────────────────────────────────
def collect(df: pd.DataFrame, day: date, cfg: dict, gam: dict | None = None) -> tuple[list[dict], int]:
    """[{line…, issues}] for every line with at least one issue, and the number
    of Direct lines checked (in flight past the data day, or starting within
    ``gam_window_days``). Lines whose last day was the data day are over and
    skipped. ``gam``: live GAM reads by line id (gam_checks)."""
    rules = cfg.get("direct_digest") or {}
    window = int({**dl.DIGEST_DEFAULTS, **rules}["gam_window_days"])
    checked, out = 0, []
    for r in df.to_dict("records"):
        start, end = dl._d(r.get("start_date")), dl._d(r.get("end_date"))
        if start is None or start > day + timedelta(days=window) or (end is not None and end <= day):
            continue
        if gam is not None:
            r["gam"] = gam.get(str(r.get("line_item_id")))
        checked += 1
        issues = dl.direct_line_issues(r, day, rules)
        if issues:
            out.append({"row": r, "issues": issues})
    return out, checked


# ── rendering ───────────────────────────────────────────────────────────
def _label(row: dict) -> str:
    name = row.get("display_name") or row.get("line_item_name") or row.get("line_item_id")
    bits = [str(name)]
    if row.get("ordinal") and not pd.isna(row.get("ordinal")):
        bits[0] += f" #{int(row['ordinal'])}"
    return bits[0]


def _meta(row: dict) -> str:
    bits = [str(x) for x in (row.get("ad_format"), row.get("seller_ae")) if x and not pd.isna(x)]
    bits.append(f"LI {row.get('line_item_id')}")
    return " · ".join(bits)


def _gam_url(row: dict, network: str) -> str | None:
    if not network:
        return None
    return (f"https://admanager.google.com/{network}#delivery/line_item/detail/"
            f"line_item_id={row.get('line_item_id')}")


# Same look as the sellers' Daily Performance Report (seller-comms
# templates/campaign_status.html.j2 + campaign_status/colors.py), so ad ops
# mail reads as one family. Its Outlook rules apply: no margin, border
# longhands, bgcolor + inline background on every colored cell, no CSS
# variables / flex / web fonts, symbols as HTML entities.
C = {"page": "#e5e7eb", "body": "#ffffff", "header": "#0a0a0a", "section": "#fafbfc",
     "divider": "#e5e7eb", "divider_in": "#f3f4f6", "text": "#0a0a0a", "text2": "#6b7280",
     "label": "#9ca3af", "inv": "#ffffff", "inv_muted": "#9ca3af", "link": "#374151",
     "critical": "#dc2626", "watch": "#b45309",
     "att_bg": "#fef3c7", "att_border": "#fde68a", "att_fg": "#78350f",
     "crit_chip_bg": "#fee2e2", "crit_chip_fg": "#991b1b", "watch_chip_bg": "#fef3c7", "watch_chip_fg": "#92400e"}
FONT = "-apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif"


def _s(x) -> str:
    return "" if x is None or (isinstance(x, float) and math.isnan(x)) or x is pd.NA else str(x)


def _owner(row: dict, cfg: dict) -> str:
    am = dl.account_manager_for(row.get("seller_ae"), cfg.get("ae_names") or {}, cfg.get("account_managers") or {})
    return f"AM {am}" if am else "AM unassigned"


def needs_action(dg: dict, social: dict | None = None) -> bool:
    """Anything flagged at all: the email then goes out marked High importance."""
    return bool(dg["sections"] or (social or {}).get("found"))


def subject(dg: dict, day: date, social: dict | None = None) -> str:
    """Leads with what to do, so it stands out in the inbox:
    "🚨 Action needed: 1 to fix in GAM, 3 new, 6 still open, 2 social behind · Direct check Wed Dec 2"."""
    when = f"{day:%a %b} {day.day}"
    secs = {k: rows for k, _, _, rows in dg["sections"]}
    fix = len(secs.get("fix", []))
    soc = len((social or {}).get("found") or [])
    if not needs_action(dg, social):
        return f"✅ Direct check: all clear · {when}"
    bits = [f"{fix} to fix in GAM"] if fix else []
    if dg["sections"]:
        bits.append(f"{dg['new']} new" if not dg["first_run"] else f"{dg['lines']} lines flagged")
    if dg["open"]:
        bits.append(f"{dg['open']} still open")
    if soc:
        bits.append(f"{soc} social behind")
    critical = fix or any(r["severity"] == "critical" for _, _, _, rows in dg["sections"] for r in rows)
    lead = "🚨 Action needed" if critical else "⚠️ Please review"
    return f"{lead}: {', '.join(bits)} · Direct check {when}"


SOCIAL_TITLE = "Social campaigns"
SOCIAL_HELP = ("Paid Meta and LinkedIn campaigns: spend to date against an even share of the platform budget. "
               "Under 90% of even pace is Watch, under 75% is Act today unless the last 3 days are catching up. "
               "Fix it in the platform's ads manager.")


def _social_label(c: dict) -> str:
    return dl.social_display_name(c.get("name")) or str(c.get("campaign_id"))


def _social_meta(c: dict) -> str:
    name = str(c.get("name") or "")
    ae = name.rsplit("_", 1)[-1] if name.count("_") >= 8 else None
    bits = [dl.SOCIAL_PLATFORM_LABEL.get(c.get("platform"), str(c.get("platform"))), dl.social_io(name), ae]
    if c.get("budget"):
        bits.append(f"budget ${float(c['budget']):,.0f}")
    s_, e_ = dl._d(c.get("start_date")), dl._d(c.get("end_date"))
    if s_ and e_:
        bits.append(f"{s_:%b} {s_.day}–{e_:%b} {e_.day}")
    bits.append(f"campaign {c.get('campaign_id')}")
    return " · ".join(str(b) for b in bits if b)


def _stale_note(day: date, today: date) -> str | None:
    if day >= today - timedelta(days=1):
        return None
    return (f"GAM data only reaches {day:%a %b} {day.day} — yesterday's pull hasn't landed, "
            f"so delivery gaps may be the pull, not the campaign. Check the health email.")


def _age(r: dict) -> str:
    if r["streak"] <= 1:
        return "New"
    return f"Day {r['streak']}" + (" — escalated" if r["escalated"] else ", still open")


def render_text(dg, checked, day, today, network, cfg, lookup, notes=(), social=None) -> str:
    out = [f"Direct campaign check — data through {day:%A %b} {day.day}"]
    out.append("First run: from tomorrow each row says whether it's new or still open." if dg["first_run"] else
               f"{dg['new']} new · {dg['open']} still open · {len(dg['fixed'])} fixed since last run · "
               f"{checked} lines checked")
    for note in [_stale_note(day, today), *notes]:
        if note:
            out += ["", "! " + note]
    for key, title, help_, rows in dg["sections"]:
        out += ["", f"{title.upper()} ({len(rows)})", f"  {help_}"]
        for r in rows:
            row = r["row"]
            out.append(f"  [{SEVERITY[r['severity']]} · {_age(r)}] {_label(row)}"
                       + ("  (no charge)" if r["no_charge"] else ""))
            for i in r["issues"]:
                out.append(f"      - {dl.KIND_LABEL[i['kind']]}: {i['text']}")
            if r["changes"]:
                out.append(f"      {' '.join(r['changes'])}")
            url = _gam_url(row, network)
            out.append(f"      {_owner(row, cfg)} · {_meta(row)}" + (f" · {url}" if url else ""))
    if social and (social["found"] or social["notes"]):
        out += ["", f"{SOCIAL_TITLE.upper()} ({len(social['found'])} of {social['checked']} behind or off)",
                f"  {SOCIAL_HELP}"]
        out += [f"  ! {n}" for n in social["notes"]]
        for f in social["found"]:
            out.append(f"  [{SEVERITY[f['severity']]}] {_social_label(f['row'])}")
            for i in f["issues"]:
                out.append(f"      - {i['text']}")
            out.append(f"      {_social_meta(f['row'])}")
    if dg["fixed"]:
        out += ["", f"FIXED SINCE LAST RUN ({len(dg['fixed'])})"]
        for lid in dg["fixed"]:
            row = lookup.get(lid, {"line_item_id": lid})
            ch = dg.get("fixed_changes", {}).get(lid) or []
            out.append(f"  {_label(row)}" + (f" — {'; '.join(ch)}" if ch else ""))
    out += ["", f"Dashboard: {DASHBOARD_URL}"]
    return "\n".join(out).rstrip() + "\n"


def _bg(color: str) -> str:
    return f'bgcolor="{color}" style="background-color:{color};'


def _border(sides="top right bottom left", color=None) -> str:
    color = color or C["divider"]
    return " ".join(f"border-{s}-width:1px; border-{s}-style:solid; border-{s}-color:{color};" for s in sides.split())


def _radius(r: int) -> str:
    return (f"border-top-left-radius:{r}px; border-top-right-radius:{r}px; "
            f"border-bottom-left-radius:{r}px; border-bottom-right-radius:{r}px;")


def _tag(label: str, bg: str, fg: str) -> str:
    return (f'<span style="display:inline-block; background-color:{bg}; color:{fg}; font-size:9px; '
            f'font-weight:700; letter-spacing:0.6px; padding-top:2px; padding-right:6px; padding-bottom:2px; '
            f'padding-left:6px; {_radius(3)} text-transform:uppercase; white-space:nowrap;">{label}</span>')


def _button(url: str) -> str:
    """Small outlined table-cell button (Outlook keeps the shape)."""
    return ('<table role="presentation" cellpadding="0" cellspacing="0" border="0" align="right"><tr>'
            f'<td {_bg(C["body"])} {_border(color="#d1d5db")} {_radius(4)}">'
            f'<a href="{html.escape(url)}" target="_blank" style="display:inline-block; padding-top:5px; '
            f'padding-right:9px; padding-bottom:5px; padding-left:9px; font-family:{FONT}; font-size:11px; '
            f'font-weight:600; line-height:13px; color:{C["link"]}; text-decoration:none; white-space:nowrap;">'
            'GAM &rarr;</a></td></tr></table>')


def _row_html(r: dict, network: str, cfg: dict, first: bool) -> str:
    e = html.escape
    row, issues = r["row"], r["issues"]
    col = C["critical"] if r["severity"] == "critical" else C["watch"]
    head = issues[0]
    tags = []
    if r["streak"] <= 1:
        tags.append(_tag("New", "#dbeafe", "#1e40af"))
    else:
        loud = r["escalated"] or r["streak"] >= 3
        tags.append(_tag(f"Day {r['streak']}" + (" &middot; escalated" if r["escalated"] else ""),
                         C["crit_chip_bg"] if loud else "#ececef", C["crit_chip_fg"] if loud else "#5f5f64"))
    if r["no_charge"]:
        tags.append(_tag("No charge", "#dcfce7", "#15803d"))
    lines = []
    for i in issues:
        lines.append(f'<div style="color:{C["text2"]}; font-size:12px; line-height:17px; padding-top:2px;">'
                     f'<strong style="color:{C["link"]};">{e(dl.KIND_LABEL[i["kind"]])}</strong> '
                     f'&middot; {e(i.get("detail") or i["text"])}</div>')
    if r["changes"]:
        lines.append(f'<div style="color:#1e40af; font-size:12px; line-height:17px; padding-top:3px;">'
                     f'&#8635; {e(" ".join(r["changes"]))}</div>')
    meta = " &middot; ".join(x for x in (e(_owner(row, cfg)), e(_s(row.get("seller_ae"))),
                                         e(_s(row.get("ad_format"))), f"LI {e(_s(row.get('line_item_id')))}") if x)
    url = _gam_url(row, network)
    top = "" if first else _border("top", C["divider_in"])
    return (
        f'<tr><td style="padding:0; {top}"><table role="presentation" cellpadding="0" cellspacing="0" border="0" '
        'width="100%" style="table-layout:fixed;"><tr>'
        f'<td valign="top" style="padding-top:11px; padding-right:10px; padding-bottom:11px; padding-left:14px; '
        f'word-wrap:break-word;">'
        f'<div style="color:{C["text"]}; font-size:13px; font-weight:600; line-height:18px;">{e(_label(row))}'
        f'&nbsp; {" ".join(tags)}</div>'
        + "".join(lines)
        + f'<div style="color:{C["label"]}; font-size:10.5px; padding-top:4px;">{meta}</div></td>'
        f'<td valign="top" align="right" width="80" style="padding-top:10px; padding-right:12px; padding-bottom:10px;">'
        f'<div style="color:{col}; font-size:16px; font-weight:700; line-height:20px; white-space:nowrap;">'
        f'{e(head.get("value") or "")}</div>'
        f'<div style="color:{C["label"]}; font-size:10px; white-space:nowrap; padding-bottom:6px;">'
        f'{e(head.get("sub") or "")}</div>'
        + (_button(url) if url else "")
        + '</td></tr></table></td></tr>')


def _social_row_html(f: dict, first: bool) -> str:
    e = html.escape
    c, issues = f["row"], f["issues"]
    col = C["critical"] if f["severity"] == "critical" else C["watch"]
    head = issues[0]
    lines = "".join(
        f'<div style="color:{C["text2"]}; font-size:12px; line-height:17px; padding-top:2px;">'
        f'<strong style="color:{C["link"]};">{e(SOCIAL_KIND_LABEL.get(i["kind"], i["kind"]))}</strong> '
        f'&middot; {e(i["text"])}</div>' for i in issues)
    top = "" if first else _border("top", C["divider_in"])
    chip = _tag(SEVERITY[f["severity"]], C["crit_chip_bg"] if f["severity"] == "critical" else C["watch_chip_bg"],
                C["crit_chip_fg"] if f["severity"] == "critical" else C["watch_chip_fg"])
    return (
        f'<tr><td style="padding:0; {top}"><table role="presentation" cellpadding="0" cellspacing="0" border="0" '
        'width="100%" style="table-layout:fixed;"><tr>'
        f'<td valign="top" style="padding-top:11px; padding-right:10px; padding-bottom:11px; padding-left:14px; '
        f'word-wrap:break-word;">'
        f'<div style="color:{C["text"]}; font-size:13px; font-weight:600; line-height:18px;">'
        f'{e(_social_label(c))}&nbsp; {chip}</div>' + lines
        + f'<div style="color:{C["label"]}; font-size:10.5px; padding-top:4px;">{e(_social_meta(c))}</div></td>'
        f'<td valign="top" align="right" width="80" style="padding-top:10px; padding-right:12px; padding-bottom:10px;">'
        f'<div style="color:{col}; font-size:16px; font-weight:700; line-height:20px; white-space:nowrap;">'
        f'{e(head.get("value") or "")}</div>'
        f'<div style="color:{C["label"]}; font-size:10px; white-space:nowrap;">{e(head.get("sub") or "")}</div>'
        '</td></tr></table></td></tr>')


SOCIAL_KIND_LABEL = {"behind": "Behind pace", "no_spend": "Not spending", "paused": "Not running"}


def render_html(dg, checked, day, today, network, cfg, lookup, notes=(), social=None) -> str:
    e = html.escape
    pad = "padding-right:28px; padding-left:28px;"
    p = [f'<table role="presentation" cellpadding="0" cellspacing="0" border="0" width="100%" {_bg(C["page"])} '
         f'font-family:{FONT}; color:#1a1a1a;"><tr><td align="center" style="padding-top:24px; padding-right:12px; '
         'padding-bottom:24px; padding-left:12px;">',
         f'<table role="presentation" cellpadding="0" cellspacing="0" border="0" width="640" {_bg(C["body"])} '
         f'max-width:640px; width:100%; {_radius(8)}">']
    p.append(f'<tr><td {_bg(C["header"])} padding-top:20px; padding-bottom:20px; {pad}">'
             '<table role="presentation" cellpadding="0" cellspacing="0" border="0" width="100%"><tr>'
             f'<td style="color:{C["inv"]}; font-size:11px; font-weight:600; letter-spacing:1.5px; '
             'text-transform:uppercase;">Newsweek &middot; Ad Ops</td>'
             f'<td align="right" style="color:{C["inv_muted"]}; font-size:11px; font-weight:500;">'
             f'{today:%a, %b} {today.day}, {today.year}</td></tr></table>'
             f'<div style="color:{C["inv"]}; font-size:20px; font-weight:600; padding-top:10px; line-height:1.3;">'
             'Direct Campaign Check</div>'
             f'<div style="color:{C["inv_muted"]}; font-size:13px; padding-top:4px;">'
             f'Data through {day:%a %b} {day.day} &middot; {checked} running or upcoming line items</div></td></tr>')

    fixed_n = len(dg["fixed"])
    cells = [("New today", dg["new"], C["critical"] if dg["new"] else C["text"], "line items"),
             ("Still open", dg["open"], C["watch"] if dg["open"] else C["text"], "line items"),
             ("Fixed", "&mdash;" if dg["first_run"] else fixed_n,
              "#059669" if fixed_n else C["text"], "from tomorrow" if dg["first_run"] else "since last run")]
    p.append('<tr><td style="padding:0;"><table role="presentation" cellpadding="0" cellspacing="0" border="0" '
             'width="100%"><tr>')
    for k, (label, val, col, sub) in enumerate(cells):
        right = _border("right") if k < 2 else ""
        p.append(f'<td width="{34 if k == 2 else 33}%" align="center" {_bg(C["section"])} padding-top:16px; '
                 f'padding-right:16px; padding-bottom:16px; padding-left:16px; {right} {_border("bottom")}">'
                 f'<div style="color:{C["text2"]}; font-size:10px; font-weight:600; letter-spacing:1px; '
                 f'text-transform:uppercase;">{label}</div>'
                 f'<div style="color:{col}; font-size:22px; font-weight:700; padding-top:4px;">{val}</div>'
                 f'<div style="color:{C["text2"]}; font-size:11px; padding-top:2px;">{sub}</div></td>')
    p.append('</tr></table></td></tr>')

    notes_ = [e(x) for x in [_stale_note(day, today), *notes] if x]
    if notes_:
        p.append(f'<tr><td {_bg(C["att_bg"])} padding-top:12px; padding-bottom:12px; {pad} '
                 f'{_border("bottom", C["att_border"])}">'
                 f'<div style="color:{C["att_fg"]}; font-size:13px; line-height:1.5;">{"<br>".join(notes_)}</div>'
                 '</td></tr>')
    if not dg["sections"] and not (social and social["found"]):
        p.append(f'<tr><td style="padding-top:24px; padding-bottom:24px; {pad} color:{C["text2"]}; font-size:14px;">'
                 'Nothing to flag: every running Direct line is delivering, on pace, has its creatives and '
                 'is within benchmarks.</td></tr>')
    for key, title, help_, rows in dg["sections"]:
        crit = sum(r["severity"] == "critical" for r in rows)
        badge = (f'&nbsp;<span style="color:{C["critical"]}; font-size:12px; font-weight:600;">'
                 f'&middot; {crit} act today</span>' if crit else "")
        p.append(f'<tr><td style="padding-top:22px; padding-bottom:8px; {pad}">'
                 f'<div style="color:{C["text"]}; font-size:15px; font-weight:600;">{e(title)} '
                 f'<span style="color:{C["label"]}; font-weight:400;">{len(rows)}</span>{badge}</div>'
                 f'<div style="color:{C["text2"]}; font-size:12px; line-height:16px; padding-top:3px;">'
                 f'{e(help_)}</div></td></tr>')
        p.append(f'<tr><td style="padding-top:0; padding-bottom:4px; {pad}">'
                 f'<table role="presentation" cellpadding="0" cellspacing="0" border="0" width="100%" '
                 f'{_bg(C["body"])} {_border()} {_radius(6)}">')
        for k, r in enumerate(rows):
            p.append(_row_html(r, network, cfg, k == 0))
        p.append('</table></td></tr>')

    if social and (social["found"] or social["notes"]):
        crit = sum(f["severity"] == "critical" for f in social["found"])
        badge = (f'&nbsp;<span style="color:{C["critical"]}; font-size:12px; font-weight:600;">'
                 f'&middot; {crit} act today</span>' if crit else "")
        p.append(f'<tr><td style="padding-top:22px; padding-bottom:8px; {pad}">'
                 f'<div style="color:{C["text"]}; font-size:15px; font-weight:600;">{SOCIAL_TITLE} '
                 f'<span style="color:{C["label"]}; font-weight:400;">{len(social["found"])} of '
                 f'{social["checked"]}</span>{badge}</div>'
                 f'<div style="color:{C["text2"]}; font-size:12px; line-height:16px; padding-top:3px;">'
                 f'{e(SOCIAL_HELP)}</div>'
                 + "".join(f'<div style="color:{C["att_fg"]}; font-size:12px; line-height:16px; padding-top:4px;">'
                           f'{e(n)}</div>' for n in social["notes"])
                 + '</td></tr>')
        if social["found"]:
            p.append(f'<tr><td style="padding-top:0; padding-bottom:4px; {pad}">'
                     f'<table role="presentation" cellpadding="0" cellspacing="0" border="0" width="100%" '
                     f'{_bg(C["body"])} {_border()} {_radius(6)}">')
            for k, f in enumerate(social["found"]):
                p.append(_social_row_html(f, k == 0))
            p.append('</table></td></tr>')

    if dg["fixed"]:
        items = []
        for lid in dg["fixed"]:
            row = lookup.get(lid, {"line_item_id": lid})
            ch = dg.get("fixed_changes", {}).get(lid) or []
            items.append(f'<div style="padding-top:3px;"><span style="color:#059669;">&#10003;</span> '
                         f'<strong style="color:{C["text"]};">{e(_label(row))}</strong>'
                         + (f' <span style="color:{C["text2"]};">&middot; {e("; ".join(ch))}</span>' if ch else "")
                         + '</div>')
        p.append(f'<tr><td style="padding-top:22px; padding-bottom:4px; {pad}">'
                 f'<div style="color:{C["text"]}; font-size:15px; font-weight:600;">Fixed since last run '
                 f'<span style="color:{C["label"]}; font-weight:400;">{len(dg["fixed"])}</span></div>'
                 f'<div style="color:{C["text2"]}; font-size:12px; line-height:17px; padding-top:4px;">'
                 + "".join(items) + '</div></td></tr>')

    p.append(f'<tr><td style="padding-top:20px;"></td></tr>'
             f'<tr><td {_bg(C["section"])} padding-top:16px; padding-bottom:22px; {pad} {_border("top")}">'
             f'<div style="color:{C["text2"]}; font-size:11px; line-height:1.5;">'
             f'<span style="color:{C["critical"]};">&#9679;</span> act today &nbsp; '
             f'<span style="color:{C["watch"]};">&#9679;</span> watch. A row stays until the problem is gone; '
             'Watch items open 5 runs in a row move to Act today. '
             f'<strong style="color:{C["link"]};">yield-dashboard</strong> &middot; GAM delivery through the data day, '
             'graded with the dashboard&rsquo;s Campaigns benchmarks; creatives, forecasts and settings read live '
             f'from GAM; SIVT from DoubleVerify; paid social from Meta and LinkedIn '
             f'(via Supermetrics). <a href="{e(DASHBOARD_URL)}" style="color:{C["link"]};">'
             'Open the dashboard</a>.</div></td></tr>')
    p.append('</table>'
             '<table role="presentation" cellpadding="0" cellspacing="0" border="0" width="640" '
             'style="max-width:640px; width:100%;"><tr><td align="center" style="padding-top:16px; '
             f'padding-right:12px; padding-bottom:16px; padding-left:12px; color:{C["label"]}; font-size:11px;">'
             'Newsweek Ad Operations &middot; Direct Campaign Check &middot; daily, 9 AM ET</td></tr></table>'
             '</td></tr></table>')
    return "\n".join(p).encode("ascii", "xmlcharrefreplace").decode()


# ── memory: what each run flagged and saw in GAM ─────────────────────────
MEMORY_DDL = (
    "CREATE TABLE IF NOT EXISTS direct_digest_issues ("
    " run_day date NOT NULL, line_item_id text NOT NULL, kind text NOT NULL, severity text NOT NULL,"
    " PRIMARY KEY (run_day, line_item_id, kind))",
    "CREATE TABLE IF NOT EXISTS direct_digest_snapshots ("
    " run_day date NOT NULL, line_item_id text NOT NULL, snap text NOT NULL,"
    " PRIMARY KEY (run_day, line_item_id))",
)


def load_memory(engine, day: date, days: int = 30) -> tuple[dict, dict]:
    """({run_day: {(line_id, kind)}}, {line_id: snapshot}) from runs before
    ``day`` (the data day). Fails open: no memory = everything reads as new."""
    try:
        with engine.begin() as c:
            for ddl in MEMORY_DDL:
                c.execute(sa.text(ddl))
            hist: dict = {}
            for r in c.execute(sa.text("SELECT run_day, line_item_id, kind FROM direct_digest_issues "
                                       "WHERE run_day < :d AND run_day >= :f"),
                               {"d": day, "f": day - timedelta(days=days)}):
                hist.setdefault(dl._d(r.run_day), set()).add((str(r.line_item_id), r.kind))
            snaps = {str(r.line_item_id): json.loads(r.snap) for r in c.execute(sa.text(
                "SELECT line_item_id, snap FROM direct_digest_snapshots WHERE run_day = "
                "(SELECT max(run_day) FROM direct_digest_snapshots WHERE run_day < :d)"), {"d": day})}
        return hist, snaps
    except Exception as exc:  # noqa: BLE001
        log.warning("Could not read the digest memory (%s) — every issue will read as new", exc)
        return {}, {}


def save_memory(engine, day: date, found: list[dict], snaps: dict) -> None:
    """Record this run (replacing an earlier run for the same data day)."""
    rows = [{"d": day, "l": str(f["row"].get("line_item_id")), "k": i["kind"], "s": i["severity"]}
            for f in found for i in f["issues"]]
    rows = list({(r["l"], r["k"]): r for r in rows}.values())
    try:
        with engine.begin() as c:
            for ddl in MEMORY_DDL:
                c.execute(sa.text(ddl))
            c.execute(sa.text("DELETE FROM direct_digest_issues WHERE run_day = :d"), {"d": day})
            c.execute(sa.text("DELETE FROM direct_digest_snapshots WHERE run_day = :d"), {"d": day})
            if rows:
                c.execute(sa.text("INSERT INTO direct_digest_issues (run_day, line_item_id, kind, severity) "
                                  "VALUES (:d, :l, :k, :s)"), rows)
            if snaps:
                c.execute(sa.text("INSERT INTO direct_digest_snapshots (run_day, line_item_id, snap) "
                                  "VALUES (:d, :l, :j)"),
                          [{"d": day, "l": k, "j": json.dumps(v)} for k, v in snaps.items()])
    except Exception as exc:  # noqa: BLE001
        log.warning("Could not save the digest memory (%s)", exc)


# ── sending ─────────────────────────────────────────────────────────────
def _log(engine, sql: str, **params) -> list:
    with engine.begin() as c:
        c.execute(sa.text("CREATE TABLE IF NOT EXISTS direct_digest_log ("
                          " day date PRIMARY KEY, sent_at timestamptz NOT NULL)"))
        res = c.execute(sa.text(sql), params)
        return list(res) if res.returns_rows else []


def claim(engine, today: date) -> bool:
    """Atomically claim today's one email; fails open (a duplicate beats silence)."""
    try:
        return bool(_log(engine, "INSERT INTO direct_digest_log (day, sent_at) VALUES (:d, now()) "
                                 "ON CONFLICT (day) DO NOTHING RETURNING day", d=today))
    except Exception as exc:  # noqa: BLE001
        log.warning("Could not check today's digest log (%s) — sending anyway", exc)
        return True


def release(engine, today: date) -> None:
    try:
        _log(engine, "DELETE FROM direct_digest_log WHERE day = :d", d=today)
    except Exception as exc:  # noqa: BLE001
        log.warning("Could not release today's claim (%s)", exc)


def last_sent(engine, today: date) -> datetime | None:
    """When the last email before today went out (the change log starts there)."""
    try:
        rows = _log(engine, "SELECT max(sent_at) AS t FROM direct_digest_log WHERE day < :d", d=today)
        t = rows[0].t if rows else None
        return pd.Timestamp(t).to_pydatetime() if t is not None else None
    except Exception:  # noqa: BLE001
        return None


def already_sent(engine, today: date) -> bool:
    try:
        return bool(_log(engine, "SELECT day FROM direct_digest_log WHERE day = :d", d=today))
    except Exception:  # noqa: BLE001
        return False


def send(to: list[str], subj: str, text: str, html_body: str, cc: list[str] | None = None,
         importance: str = "Normal") -> None:
    import adops_mail
    if adops_mail.configured():
        try:
            adops_mail.send(to, subj, text, html_body=html_body, cc=cc, importance=importance)
            log.info("Sent to %s (cc %s) via the AdOps mail flow (from adops@)", to, cc or "—")
            return
        except Exception as exc:  # noqa: BLE001 — fall back to agentmail
            log.warning("AdOps mail flow failed (%s) — falling back to agentmail", exc)
    req = urllib.request.Request(
        f"https://api.agentmail.to/v0/inboxes/{os.environ['AGENTMAIL_INBOX_ID']}/messages/send",
        data=json.dumps({"to": to, **({"cc": cc} if cc else {}), "subject": subj, "text": text,
                         "html": html_body,
                         **({"headers": {"Importance": "high", "X-Priority": "1"}}
                            if importance == "High" else {})}).encode(),
        headers={"Authorization": f"Bearer {os.environ['AGENTMAIL_API_KEY']}",
                 "Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            log.info("Sent to %s (cc %s) via agentmail: %s", to, cc or "—", r.status)
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"agentmail send failed: HTTP {exc.code}") from exc


# ── entry point ─────────────────────────────────────────────────────────
def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="print, don't send")
    ap.add_argument("--html", type=Path, help="also write the HTML body here")
    ap.add_argument("--force", action="store_true", help="send even if today's email already went")
    a = ap.parse_args(argv)

    now = datetime.now(timezone.utc).astimezone(ET)
    today = now.date()
    engine = sa.create_engine(os.environ["DATABASE_URL"], pool_size=1, max_overflow=0)
    if not a.dry_run and not a.force and already_sent(engine, today):
        log.info("Today's Direct digest already went out — nothing to do")
        return 0

    df, cfg = load_lines(engine)
    if df.empty:
        log.error("gam_campaigns is empty — no email")
        return 1
    day = data_day(df, today)
    final = now.hour >= FINAL_HOUR_ET
    if day < today - timedelta(days=1) and not final and not a.dry_run and not a.force:
        log.info("GAM data only reaches %s; a later run today will send", day)
        return 0

    gam, gam_note = None, None
    if os.environ.get("GAM_SERVICE_ACCOUNT_JSON"):
        window = int({**dl.DIGEST_DEFAULTS, **(cfg.get("direct_digest") or {})}["gam_window_days"])
        ids = [str(r["line_item_id"]) for r in df.to_dict("records")
               if (s := dl._d(r.get("start_date"))) and s <= day + timedelta(days=window)
               and ((e := dl._d(r.get("end_date"))) is None or e > day)]
        try:
            gam = gam_checks(ids)
            log.info("GAM checks: %d lines", len(gam))
        except Exception as exc:  # noqa: BLE001 — the rest of the email still goes
            log.warning("GAM checks failed: %s", exc)
            gam_note = "Couldn't reach GAM this morning, so creatives and forecasts weren't checked."
    found, checked = collect(df, day, cfg, gam)
    rules = cfg.get("direct_digest") or {}
    window = int({**dl.DIGEST_DEFAULTS, **rules}["gam_window_days"])
    records = df.to_dict("records")
    lookup = {str(r.get("line_item_id")): r for r in records}
    live = {lid for lid, r in lookup.items()
            if (st := dl._d(r.get("start_date"))) and st <= day + timedelta(days=window)
            and ((en := dl._d(r.get("end_date"))) is None or en > day)}
    hist, prev_snaps = load_memory(engine, day)
    snaps = {lid: dl.gam_snapshot(g) for lid, g in (gam or {}).items()}
    diffs = {lid: ch for lid, snap in snaps.items() if (ch := dl.snapshot_changes(prev_snaps.get(lid), snap))}
    authors: dict = {}
    if gam is not None and prev_snaps:
        try:
            authors, stats = change_log(last_sent(engine, today) or (now - timedelta(hours=26)), set(snaps))
            log.info("GAM change log: %s", stats)  # counts only, no names
        except Exception as exc:  # noqa: BLE001 — "who" is a nice-to-have
            log.warning("GAM change log not available (%s) — changes shown without who made them", str(exc)[:300])
    changes = {lid: [txt] for lid in set(diffs) | set(authors)
               if (txt := dl.describe_change(diffs.get(lid, []), authors.get(lid), ET))}
    dg = dl.digest_rows(found, hist, live, changes, rules)
    dg["fixed_changes"] = {lid: changes.get(lid, []) for lid in dg["fixed"]}
    network = str(cfg.get("gam_network_id") or os.environ.get("GAM_NETWORK_ID") or GAM_NETWORK_ID)
    social = load_social(engine, day, rules)
    if social is not None:
        log.info("social: %d of %d campaigns flagged; %s", len(social["found"]), social["checked"],
                 social["notes"] or "data current")
    subj = subject(dg, day, social)
    notes = [gam_note] if gam_note else []
    text = render_text(dg, checked, day, today, network, cfg, lookup, notes, social)
    body = render_html(dg, checked, day, today, network, cfg, lookup, notes, social)
    print(subj, "\n", text, sep="")
    if a.html:
        a.html.write_text(body)
    if a.dry_run:
        log.info("--dry-run: not sending")
        return 0
    to = [x.strip() for x in (os.environ.get("DIRECT_DIGEST_TO") or DEFAULT_TO).split(",") if x.strip()]
    cc = [x.strip() for x in (os.environ.get("DIRECT_DIGEST_CC") or "").split(",") if x.strip()]
    if not a.force and not claim(engine, today):
        log.info("Another run already sent today's digest")
        return 0
    try:
        send(to, subj, text, body, cc, "High" if needs_action(dg, social) else "Normal")
    except Exception:
        if not a.force:
            release(engine, today)
        raise
    save_memory(engine, day, found, snaps)
    return 0


if __name__ == "__main__":
    sys.exit(main())
