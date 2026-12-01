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

Schedule: Azure Logic App ``la-sched-yield-direct-digest`` at 07:15 and 10:15 ET
(docs/azure_scheduler.md). The first run whose GAM data reaches yesterday
sends; later runs that day are quiet (``direct_digest_log``). If yesterday's
GAM data hasn't landed, an early run waits for the next one; the last run sends
anyway and says how old the data is.

Env: DATABASE_URL; MAIL_WEBHOOK_URL (adops@ flow) or AGENTMAIL_API_KEY +
AGENTMAIL_INBOX_ID; DIRECT_DIGEST_TO (comma list; default Roger only).

  python direct_digest.py --dry-run      # print the email, send nothing
  python direct_digest.py --html out.html --dry-run
"""
from __future__ import annotations

import argparse
import html
import json
import logging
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
FINAL_HOUR_ET = int(os.environ.get("DIRECT_DIGEST_FINAL_HOUR_ET") or 10)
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
    for i in range(0, len(ids), 300):
        chunk = ",".join(map(str, ids[i:i + 300]))
        for li in _gam_all(li_svc, "getLineItemsByStatement", f"id IN ({chunk})"):
            out[str(li.id)] = {
                "placeholders": [{"w": p.size.width, "h": p.size.height, "size_type": p.creativeSizeType}
                                 for p in (li.creativePlaceholders or [])],
                "licas": [], "video": str(li.environmentType) == "VIDEO_PLAYER",
                "skip_inventory_check": bool(getattr(li, "skipInventoryCheck", False)),
                "forecast": None,
            }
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


def at_stake(row: dict) -> float:
    """Dollars of undelivered goal (sorts the biggest problems first)."""
    g, lt, cpm = (dl._num(row.get(k)) for k in ("impressions_goal", "lifetime_impressions_delivered", "cpm_rate"))
    if any(pd.isna(x) for x in (g, lt, cpm)):
        rev = dl._num(row.get("revenue"))
        return 0.0 if pd.isna(rev) else rev / 1000
    return max(g - lt, 0) * cpm / 1000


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


def subject(found: list[dict], day: date) -> str:
    crit = sum(any(i["severity"] == "critical" for i in f["issues"]) for f in found)
    when = f"{day:%a %b} {day.day}"
    if not found:
        return f"Direct campaigns — ✅ nothing to flag ({when})"
    lines = f"{len(found)} line{'s' if len(found) != 1 else ''}"
    tail = f", {crit} to act on today" if crit else ""
    return f"Direct campaigns — {lines} to look at{tail} ({when})"


def _stale_note(day: date, today: date) -> str | None:
    if day >= today - timedelta(days=1):
        return None
    return (f"GAM data only reaches {day:%a %b} {day.day} — yesterday's pull hasn't landed, "
            f"so delivery gaps may be the pull, not the campaign. Check the health email.")


# Paper tokens (next/web/src/index.css), flattened to solid hex: Outlook
# ignores rgba() and CSS variables.
C = {"page": "#fefcf6", "card": "#ffffff", "tint": "#f6f2e6", "border": "#e7e0c9",
     "text": "#1f1e19", "text2": "#57564f", "muted": "#8c887b", "brand": "#e91d0c",
     "critical": "#c41608", "critical_bg": "#fde8e6", "warning": "#8a6d00", "warning_bg": "#f8efcc"}
SANS = "'Franklin Gothic Book','Libre Franklin','Helvetica Neue',Helvetica,Arial,sans-serif"
SERIF = "Georgia,'Times New Roman',serif"
SHORT_TILE = {"Behind pace / won't hit goal": "Behind pace", "Overbooked (GAM forecast)": "Overbooked",
              "Missing creatives": "Creatives", "Not set to deliver": "Not live",
              "Video completion": "Completion", "Invalid traffic": "Invalid traffic"}
SHORT = {"no_delivery": "No delivery", "not_live": "Not live", "creatives": "Creatives",
         "overbooked": "Overbooked", "behind": "Pace", "viewability": "Viewability", "ctr": "CTR", "vcr": "Completion", "ivt": "IVT", "ahead": "Ahead"}


def by_priority(found: list[dict]) -> list[tuple[str, list[dict]]]:
    """[("critical", lines), ("watch", lines)]: each line once, in the group of
    its worst issue; inside a group, the most issues-weighted money first."""
    groups = {"critical": [], "watch": []}
    for f in found:
        groups["critical" if any(i["severity"] == "critical" for i in f["issues"]) else "watch"].append(f)
    rank = {k: n for n, (k, _) in enumerate(dl.DIGEST_KINDS)}
    for g in groups.values():
        g.sort(key=lambda f: (min(rank[i["kind"]] for i in f["issues"]), -at_stake(f["row"])))
    return [(k, v) for k, v in groups.items() if v]


def counts(found: list[dict]) -> list[tuple[str, int]]:
    return [(title, n) for kind, title in dl.DIGEST_KINDS
            if (n := sum(any(i["kind"] == kind for i in f["issues"]) for f in found))]


def _button(url: str) -> str:
    """Outlook-safe ("bulletproof") button: a filled table cell around the link."""
    return ('<table role="presentation" cellpadding="0" cellspacing="0" border="0" align="right"><tr>'
            f'<td bgcolor="{C["card"]}" style="background:{C["card"]};border:1px solid {C["text"]};border-radius:4px">'
            f'<a href="{html.escape(url)}" target="_blank" style="display:inline-block;padding:6px 11px;'
            f'font-family:{SANS};font-size:12px;font-weight:bold;line-height:14px;color:{C["text"]};'
            'text-decoration:none;white-space:nowrap">Open in GAM&nbsp;&rarr;</a></td></tr></table>')


def render_text(found, checked, day, today, network, notes=()) -> str:
    out = [f"Direct campaigns — data through {day:%A %b} {day.day}",
           f"{len(found)} of {checked} Direct line items need a look."]
    for note in [_stale_note(day, today), *notes]:
        if note:
            out += ["", "! " + note]
    if found:
        out += ["", " · ".join(f"{t} {n}" for t, n in counts(found))]
    for sev, lines in by_priority(found):
        out += ["", SEVERITY[sev].upper(), ""]
        for f in lines:
            row = f["row"]
            out.append(f"{_label(row)}  ({_meta(row)})")
            for i in f["issues"]:
                out.append(f"   - {i['text']}")
            url = _gam_url(row, network)
            if url:
                out.append(f"     Open in GAM: {url}")
            out.append("")
    out += [f"Dashboard: {DASHBOARD_URL}"]
    return "\n".join(out).rstrip() + "\n"


def render_html(found, checked, day, today, network, notes=()) -> str:
    e = html.escape
    n_crit = sum(any(i["severity"] == "critical" for i in f["issues"]) for f in found)
    t = f"font-family:{SANS};"
    p = [f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
         f'bgcolor="{C["page"]}" style="background:{C["page"]}"><tr><td align="center" style="padding:24px 12px">',
         f'<table role="presentation" width="680" cellpadding="0" cellspacing="0" border="0" '
         f'style="width:100%;max-width:680px;{t}color:{C["text"]}">']

    # Masthead: brand red only as chrome (the eyebrow tick).
    p.append(
        f'<tr><td style="padding:0 0 4px;{t}font-size:11px;font-weight:bold;letter-spacing:1px;'
        f'text-transform:uppercase;color:{C["text2"]}">'
        f'<span style="display:inline-block;width:7px;height:7px;background:{C["brand"]};margin-right:6px">'
        f'</span>Ad Ops · Direct campaigns · {day:%a %b} {day.day}</td></tr>')
    head = (f"{len(found)} line item{'s' if len(found) != 1 else ''} need{'s' if len(found) == 1 else ''} a look"
            if found else "Nothing to flag today")
    sub = (f"{n_crit} to act on today · " if n_crit else "") + f"{checked} Direct lines checked"
    p.append(f'<tr><td style="padding:2px 0 2px;font-family:{SERIF};font-size:28px;line-height:34px;'
             f'color:{C["text"]}">{e(head)}</td></tr>')
    p.append(f'<tr><td style="padding:0 0 18px;{t}font-size:13px;color:{C["text2"]}">{e(sub)}</td></tr>')

    for note in [_stale_note(day, today), *notes]:
        if not note:
            continue
        p.append(f'<tr><td style="padding:10px 12px;background:{C["warning_bg"]};{t}font-size:13px;'
                 f'color:{C["warning"]}">{e(note)}</td></tr><tr><td height="14"></td></tr>')

    # Summary tiles: what kinds of problem, how many lines each.
    cs = counts(found)
    if cs:
        p.append('<tr><td><table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"><tr>')
        for idx, (title, n) in enumerate(cs):
            title = SHORT_TILE.get(title, title)
            if idx and idx % 4 == 0:
                p.append('</tr><tr><td colspan="4" height="8"></td></tr><tr>')
            p.append(f'<td width="25%" valign="top" style="padding:0 8px 0 0"><table role="presentation" width="100%" '
                     f'cellpadding="0" cellspacing="0" border="0" style="background:{C["card"]};border:1px solid {C["border"]}">'
                     f'<tr><td height="52" valign="top" style="padding:8px 10px"><div style="font-family:{SERIF};font-size:24px;line-height:28px">{n}</div>'
                     f'<div style="{t}font-size:10px;font-weight:bold;letter-spacing:.8px;text-transform:uppercase;'
                     f'color:{C["text2"]}">{e(title)}</div></td></tr></table></td>')
        for _ in range((4 - len(cs) % 4) % 4):
            p.append('<td width="25%"></td>')
        p.append('</tr></table></td></tr><tr><td height="22"></td></tr>')

    # One block per line item, grouped Act today / Watch.
    for sev, lines in by_priority(found):
        col = C["critical"] if sev == "critical" else C["warning"]
        p.append(f'<tr><td style="padding:6px 0 8px;border-bottom:2px solid {C["text"]};{t}font-size:12px;'
                 f'font-weight:bold;letter-spacing:1px;text-transform:uppercase;color:{C["text"]}">'
                 f'<span style="display:inline-block;width:8px;height:8px;border-radius:4px;background:{col};'
                 f'margin-right:6px"></span>{SEVERITY[sev]} <span style="color:{C["muted"]};font-weight:normal">'
                 f'· {len(lines)}</span></td></tr>')
        for f in lines:
            row = f["row"]
            url = _gam_url(row, network)
            name = e(_label(row))
            if url:
                name = f'<a href="{e(url)}" style="color:{C["text"]};text-decoration:none">{name}</a>'
            p.append(f'<tr><td style="padding:12px 0 10px;border-bottom:1px solid {C["border"]}">'
                     '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"><tr>'
                     f'<td valign="top"><div style="{t}font-size:15px;font-weight:bold;line-height:20px">{name}</div>'
                     f'<div style="{t}font-size:12px;color:{C["muted"]};padding:1px 0 6px">{e(_meta(row))}</div></td>'
                     + (f'<td valign="top" align="right" width="120" style="padding:0 0 0 8px">{_button(url)}</td>'
                        if url else "") +
                     '</tr></table>'
                     '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">')
            for i in f["issues"]:
                crit = i["severity"] == "critical"
                ic = C["critical"] if crit else C["text"]
                bg = f'background:{C["critical_bg"]};' if crit else ""
                p.append(
                    '<tr>'
                    f'<td width="82" valign="top" style="padding:5px 8px 5px 0;{t}font-size:10px;font-weight:bold;'
                    f'letter-spacing:.8px;text-transform:uppercase;color:{C["text2"]};white-space:nowrap">'
                    f'{e(SHORT[i["kind"]])}</td>'
                    f'<td width="78" valign="top" style="padding:2px 8px 2px 0;white-space:nowrap">'
                    f'<span style="{bg}color:{ic};font-family:{SERIF};font-size:17px;padding:1px 6px">'
                    f'{e(i.get("value") or "")}</span>'
                    f'<div style="{t}font-size:10.5px;color:{C["muted"]};padding:2px 0 0 6px">{e(i.get("sub") or "")}</div></td>'
                    f'<td valign="top" style="padding:5px 0;{t}font-size:13px;line-height:18px;color:{C["text2"]}">'
                    f'{e(i.get("detail") or i["text"])}</td></tr>')
            p.append('</table></td></tr>')
        p.append('<tr><td height="22"></td></tr>')

    if not found:
        p.append(f'<tr><td style="{t}font-size:14px;color:{C["text2"]}">Every in-flight Direct line is delivering, '
                 'on pace and within benchmarks.</td></tr>')
    p.append(f'<tr><td style="padding:8px 0 0;{t}font-size:11.5px;line-height:17px;color:{C["muted"]}">'
             f'Graded with the benchmarks on the <a href="{e(DASHBOARD_URL)}" style="color:{C["muted"]}">dashboard</a>\'s '
             'Campaigns view. Drops compare yesterday with the line\'s earlier lifetime. Names link to the line in GAM. '
             'One email a day.</td></tr>')
    p.append('</table></td></tr></table>')
    return "\n".join(p)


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


def already_sent(engine, today: date) -> bool:
    try:
        return bool(_log(engine, "SELECT day FROM direct_digest_log WHERE day = :d", d=today))
    except Exception:  # noqa: BLE001
        return False


def send(to: list[str], subj: str, text: str, html_body: str) -> None:
    import adops_mail
    if adops_mail.configured():
        try:
            adops_mail.send(to, subj, text, html_body=html_body)
            log.info("Sent to %s via the AdOps mail flow (from adops@)", to)
            return
        except Exception as exc:  # noqa: BLE001 — fall back to agentmail
            log.warning("AdOps mail flow failed (%s) — falling back to agentmail", exc)
    req = urllib.request.Request(
        f"https://api.agentmail.to/v0/inboxes/{os.environ['AGENTMAIL_INBOX_ID']}/messages/send",
        data=json.dumps({"to": to, "subject": subj, "text": text, "html": html_body}).encode(),
        headers={"Authorization": f"Bearer {os.environ['AGENTMAIL_API_KEY']}",
                 "Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            log.info("Sent to %s via agentmail: %s", to, r.status)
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
    network = str(cfg.get("gam_network_id") or os.environ.get("GAM_NETWORK_ID") or GAM_NETWORK_ID)
    subj = subject(found, day)
    notes = [gam_note] if gam_note else []
    text = render_text(found, checked, day, today, network, notes)
    body = render_html(found, checked, day, today, network, notes)
    print(subj, "\n", text, sep="")
    if a.html:
        a.html.write_text(body)
    if a.dry_run:
        log.info("--dry-run: not sending")
        return 0
    to = [x.strip() for x in (os.environ.get("DIRECT_DIGEST_TO") or DEFAULT_TO).split(",") if x.strip()]
    if not a.force and not claim(engine, today):
        log.info("Another run already sent today's digest")
        return 0
    try:
        send(to, subj, text, body)
    except Exception:
        if not a.force:
            release(engine, today)
        raise
    return 0


if __name__ == "__main__":
    sys.exit(main())
