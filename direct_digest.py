#!/usr/bin/env python3
"""Daily email to adops@: the Direct campaigns that need a look today.

One email a day, after the morning sweep, listing every in-flight Direct line
item with a problem: no delivery, not set to deliver (paused, needs creatives),
behind pace or set to miss its goal, ended under goal, viewability / CTR /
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
    return campaigns._build(snap), settings(snap)


def data_day(df: pd.DataFrame, today: date) -> date:
    """Latest full day in the GAM pull (its report_end), else yesterday."""
    if "report_end" in df and df["report_end"].notna().any():
        d = pd.to_datetime(df["report_end"].astype(str).str[:10], format="%Y-%m-%d", errors="coerce").max()
        if pd.notna(d):
            return d.date()
    return today - timedelta(days=1)


# ── issues ──────────────────────────────────────────────────────────────
def collect(df: pd.DataFrame, day: date, cfg: dict) -> tuple[list[dict], int]:
    """[{line…, issues}] for every line with at least one issue, and the number
    of Direct lines checked (in flight, starting by tomorrow, or ended on the
    data day)."""
    rules = cfg.get("direct_digest") or {}
    checked, out = 0, []
    for r in df.to_dict("records"):
        start, end = dl._d(r.get("start_date")), dl._d(r.get("end_date"))
        if start is None or start > day + timedelta(days=2) or (end is not None and end < day):
            continue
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


def sections(found: list[dict]) -> list[tuple[str, str, list[tuple[dict, dict]]]]:
    """[(kind, title, [(row, issue)])] in DIGEST_KINDS order; Act-today first,
    then by money at stake."""
    out = []
    for kind, title in dl.DIGEST_KINDS:
        items = [(f["row"], i) for f in found for i in f["issues"] if i["kind"] == kind]
        if items:
            items.sort(key=lambda x: (x[1]["severity"] != "critical", -at_stake(x[0])))
            out.append((kind, title, items))
    return out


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


def render_text(found, checked, day, today, network) -> str:
    secs = sections(found)
    out = [f"Direct campaigns to look at — data through {day:%A %b} {day.day}.",
           f"{checked} Direct line items checked; {len(found)} with something to look at."]
    note = _stale_note(day, today)
    if note:
        out += ["", "⚠ " + note]
    if secs:
        out += ["", "  ".join(f"{t}: {len(items)}" for _, t, items in secs)]
    for _, title, items in secs:
        out += ["", title.upper()]
        for row, i in items:
            out.append(f"  [{SEVERITY[i['severity']]}] {_label(row)} — {i['text']}")
            out.append(f"      {_meta(row)}")
    out += ["", f"Dashboard: {DASHBOARD_URL}",
            "Rules: pacing/quality bands as on the dashboard's Campaigns view; drops compare "
            "yesterday with the line's earlier lifetime."]
    return "\n".join(out)


def render_html(found, checked, day, today, network) -> str:
    e = html.escape
    secs = sections(found)
    font = "font-family:Segoe UI,Arial,Helvetica,sans-serif;"
    chip = {"critical": "background:#fbe9e7;color:#a12a1d;", "watch": "background:#fdf3dc;color:#7a5b0c;"}
    p = [f'<div style="{font}font-size:14px;color:#1d1d1f;max-width:760px">']
    p.append(f'<p style="margin:0 0 4px">Data through <b>{day:%A %b} {day.day}</b>. '
             f'{checked} Direct line items checked; <b>{len(found)}</b> with something to look at.</p>')
    note = _stale_note(day, today)
    if note:
        p.append(f'<p style="margin:8px 0;padding:8px 10px;background:#fdf3dc;color:#7a5b0c">{e(note)}</p>')
    if not secs:
        p.append('<p>Nothing to flag: every in-flight Direct line is delivering, on pace and within benchmarks.</p>')
    else:
        p.append('<p style="margin:8px 0 0;color:#555">' + " &nbsp;·&nbsp; ".join(
            f'{e(t)} <b>{len(items)}</b>' for _, t, items in secs) + "</p>")
    for _, title, items in secs:
        p.append(f'<h3 style="{font}font-size:15px;margin:22px 0 6px;padding-bottom:4px;'
                 f'border-bottom:1px solid #ddd">{e(title)} <span style="color:#888;font-weight:normal">'
                 f'({len(items)})</span></h3>')
        p.append('<table role="presentation" cellpadding="0" cellspacing="0" style="border-collapse:collapse;width:100%">')
        for row, i in items:
            url = _gam_url(row, network)
            name = e(_label(row))
            name = f'<a href="{e(url)}" style="color:#1d1d1f">{name}</a>' if url else name
            p.append(
                '<tr>'
                f'<td width="84" style="{font}vertical-align:top;padding:6px 10px 6px 0;white-space:nowrap;width:84px">'
                f'<span style="{chip[i["severity"]]}font-size:11px;padding:2px 6px;border-radius:3px">'
                f'{SEVERITY[i["severity"]]}</span></td>'
                f'<td style="{font}vertical-align:top;padding:6px 0">'
                f'<div style="font-weight:600">{name}</div>'
                f'<div>{e(i["text"])}</div>'
                f'<div style="color:#888;font-size:12px">{e(_meta(row))}</div></td></tr>')
        p.append("</table>")
    p.append(f'<p style="margin-top:24px;color:#888;font-size:12px">Graded with the same benchmarks as the '
             f'<a href="{e(DASHBOARD_URL)}" style="color:#888">dashboard</a>\'s Campaigns view. '
             'Drops compare yesterday with the line\'s earlier lifetime. One email a day.</p></div>')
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

    found, checked = collect(df, day, cfg)
    network = str(cfg.get("gam_network_id") or os.environ.get("GAM_NETWORK_CODE") or "")
    subj = subject(found, day)
    text = render_text(found, checked, day, today, network)
    body = render_html(found, checked, day, today, network)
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
