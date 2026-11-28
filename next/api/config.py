"""Configure tab — the dashboard settings editor.

Settings live in Postgres `dashboard_settings` (key 'main', a JSON document),
exactly where dashboard.py's Configure form saved them, so both apps read the
same values. The editor is generic: each key is edited according to its
shape (map / list / scalar / nested JSON), grouped and labelled by SECTIONS.
Every save keeps the previous document as key 'main_prev_<timestamp>' (last
10 kept), so a bad edit can be undone with /api/settings/restore.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

import sqlalchemy as sa
from fastapi import APIRouter, Body, Depends, HTTPException

from .data import settings, store
from .tools import same_origin

router = APIRouter()

# (key, label, help) per section; keys not listed land in "Other".
SECTIONS: list[tuple[str, list[tuple[str, str, str]]]] = [
    ("Direct campaigns", [
        ("included_order_patterns", "Included order patterns", "GAM order-name prefixes the Direct table shows (`%` = anything)."),
        ("default_statuses", "Default statuses", "Status filter applied when the page opens."),
        ("pacing_target_pct", "Pacing target %", "Pace bands: red < 75%, amber < 90%, over > 110% of this."),
        ("ttd_cpa_goal", "TTD CPA goal ($)", "Priority flights are graded against this CPA."),
        ("landing_window_days", "Ending-soon window (days)", "Lines ending within this many days are checked for landing under goal."),
        ("landing_threshold_pct", "Ending-soon threshold %", "Projected delivery below this % of goal flags the line."),
        ("benchmarks_by_format", "Benchmarks by format", "Targets and red lines per format (viewability, CTR, VCR)."),
        ("long_preroll_lines", "Long pre-roll lines", "Rules that grade a line as Video Preroll >30s."),
        ("line_item_warnings", "Line-item warnings", "Banners shown in a line's drawer when its name matches."),
        ("gam_network_id", "GAM network id", "Used for the Open-in-GAM links."),
        ("direct_sources", "Direct sources", "GAM column mapping for the Direct table."),
    ]),
    ("People", [
        ("ae_names", "AE names", "Name-token → full name (all spellings of a seller)."),
        ("account_managers", "Account managers", "AE code → account manager (for the Manager filter)."),
        ("team_names", "Team names", "Team token → label."),
        ("seller_colors", "Seller colors", ""),
    ]),
    ("PMP & SSPs", [
        ("ssps", "SSPs", "Per-SSP table, deal types, column mapping, deal-source default, enabled."),
        ("pmp_floors_by_deal_type", "Floors by deal type ($)", "Fallback floor when a deal name carries none."),
        ("deal_type_codes", "Deal type codes", "Name token → deal type."),
        ("deal_type_aliases", "Deal type aliases", "Source label → canonical deal type."),
        ("dsp_aliases", "DSP aliases", ""),
        ("format_aliases", "Format aliases", "Re-route any raw format to a canonical one."),
        ("deal_source_aliases", "Deal source aliases", ""),
        ("stale_seen_window_days", "Stale deals: seen within (days)", "A stale deal must still be seen within this window."),
    ]),
    ("AirTable tickets", [
        ("airtable_base_id", "Base id", ""), ("airtable_form_id", "Form id", ""),
        ("airtable_reporter", "Reporter", ""), ("airtable_field_names", "Field names", ""),
        ("airtable_request_type_routing", "Request-type routing", ""),
    ]),
    ("Display", [("status_colors", "Status colors", "")]),
]


def _kind(v) -> str:
    if isinstance(v, dict) and all(not isinstance(x, (dict, list)) for x in v.values()):
        return "map"
    if isinstance(v, list) and v and all(not isinstance(x, (dict, list)) for x in v):
        return "list"  # an empty list may hold rules (e.g. long_preroll_lines) → JSON
    if isinstance(v, (dict, list)):
        return "json"
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, (int, float)):
        return "number"
    return "text"


def _raw(c) -> dict:
    r = c.execute(sa.text("SELECT value FROM dashboard_settings WHERE key = 'main'")).first()
    return json.loads(r[0]) if r else {}


@router.get("/api/settings")
def get_settings():
    st = store()
    cur = settings(st)  # effective values (defaults merged), what the views use
    with st.engine.connect() as c:
        saved = _raw(c)
        hist = [r[0] for r in c.execute(sa.text(
            "SELECT key FROM dashboard_settings WHERE key LIKE 'main_prev_%' ORDER BY key DESC LIMIT 10"))]
        upd = c.execute(sa.text("SELECT updated_at FROM dashboard_settings WHERE key = 'main'")).first()
    seen, sections = set(), []
    for title, keys in SECTIONS:
        items = []
        for k, label, help_ in keys:
            if k in cur:
                seen.add(k)
                items.append({"key": k, "label": label, "help": help_, "kind": _kind(cur[k]), "value": cur[k],
                              "saved": k in saved})
        sections.append({"title": title, "items": items})
    rest = [{"key": k, "label": k, "help": "", "kind": _kind(v), "value": v, "saved": k in saved}
            for k, v in sorted(cur.items()) if k not in seen]
    if rest:
        sections.append({"title": "Other", "items": rest})
    return {"sections": sections, "updated_at": upd[0] if upd else None, "history": hist}


@router.put("/api/settings", dependencies=[Depends(same_origin)])
def put_settings(changes: dict = Body(...), replace: bool = False):
    """Merge `changes` (key → new value) into the saved document; `replace`
    swaps the whole document (used by restore)."""
    st = store()
    now = datetime.now(timezone.utc)
    with st.engine.begin() as c:
        c.exec_driver_sql("CREATE TABLE IF NOT EXISTS dashboard_settings "
                          "(key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL)")
        cur = _raw(c)
        if cur:
            c.execute(sa.text("INSERT INTO dashboard_settings (key, value, updated_at) VALUES (:k, :v, :t)"),
                      {"k": f"main_prev_{now:%Y%m%dT%H%M%S}", "v": json.dumps(cur), "t": now.isoformat()})
            old = [r[0] for r in c.execute(sa.text(
                "SELECT key FROM dashboard_settings WHERE key LIKE 'main_prev_%' ORDER BY key DESC OFFSET 10"))]
            for k in old:
                c.execute(sa.text("DELETE FROM dashboard_settings WHERE key = :k"), {"k": k})
        new = dict(changes) if replace else {**cur, **changes}
        c.execute(sa.text("DELETE FROM dashboard_settings WHERE key = 'main'"))
        c.execute(sa.text("INSERT INTO dashboard_settings (key, value, updated_at) VALUES ('main', :v, :t)"),
                  {"v": json.dumps(new, indent=2), "t": now.isoformat()})
    st.refresh(force=True)  # every view re-prepares with the new settings
    return {"saved": sorted(changes)}


@router.post("/api/settings/restore/{key}", dependencies=[Depends(same_origin)])
def restore(key: str):
    if not key.startswith("main_prev_"):
        raise HTTPException(400, "not a backup key")
    st = store()
    with st.engine.begin() as c:
        r = c.execute(sa.text("SELECT value FROM dashboard_settings WHERE key = :k"), {"k": key}).first()
        if not r:
            raise HTTPException(404, "no such backup")
    return put_settings(json.loads(r[0]), replace=True)


@router.post("/api/reload", dependencies=[Depends(same_origin)])
def reload_data():
    """Re-read every table now (the old 'Clear cache + re-query')."""
    return {"reloaded": store().refresh(force=True)}
