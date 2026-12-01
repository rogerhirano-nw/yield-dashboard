"""Tools tab: name builder, final reports, screenshot decks, TAG IVT.

Ported from the Streamlit tools tab (removed 2026-11-28). Same backends: `dl.taxonomy_name` for
names, Postgres `campaign_reports` / `tag_ivt_months` for the libraries, and
the read-only GitHub workflows (through `gh_actions`, token = app setting
GITHUB_DISPATCH_TOKEN, a Key Vault reference) for anything built on demand.
Only the workflows in WORKFLOWS can be started from here.
"""
from __future__ import annotations

import calendar
import re
import sys
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import sqlalchemy as sa
from fastapi import APIRouter, Body, Depends, Header, HTTPException, Query
from fastapi.responses import Response

from .campaigns import _clean, dl, today_et
from .data import settings, store

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
import gh_actions as gha  # noqa: E402

router = APIRouter()


def same_origin(x_requested_with: str | None = Header(None)):
    """Writes need this header. A browser only sends a custom header
    cross-site after a CORS preflight, which this app never allows — so a
    signed-in user's cookie can't be used by another site (CSRF)."""
    if x_requested_with != "adops":
        raise HTTPException(403, "missing X-Requested-With")
WORKFLOWS = {
    "final": "final_campaign_report.yml",
    "plan": "pull_screenshots_source.yml",
    "capture": "capture_screenshots.yml",
    "auto": "campaign_reports.yml",
    "tag_gam": "tag_ivt_gam_pull.yml",
    "tag_deck": "tag_ivt_monthly.yml",
}
WANTED = {"final": (".xlsx", ".md"), "plan": (".md",), "capture": (".pptx",), "auto": (),
          "tag_gam": (".csv",), "tag_deck": (".pptx", ".csv")}
TAG_FIELDS = ["ga4_pageviews", "dv_prebid", "sivt_display", "sivt_video", "sivt_overall",
              "dv_display_imps", "dv_video_imps"]
PCT = {"sivt_display", "sivt_video", "sivt_overall"}


# ── name builder ─────────────────────────────────────────────────────────
@router.get("/api/tools/name/options")
def name_options():
    ae = settings(store()).get("ae_names", {}) or {}
    sellers = sorted({k for k, v in ae.items() if v != "House" and k[:1].isupper() and k[1:2].isupper()})
    return {"fields": list(dl.TAXONOMY_FIELDS), "sites": dl.TAXONOMY_SITES, "deal_types": dl.TAXONOMY_DEAL_TYPES,
            "media_types": dl.TAXONOMY_MEDIA_TYPES, "teams": dl.TAXONOMY_TEAMS, "sellers": sellers,
            "verticals": ["Auto", "Finance", "Health", "Retail", "Tech", "Travel", "Entertainment", "Gambling",
                          "Education", "Politics", "CPG", "Multi-Category"],
            "ssps": ["NA", "Magnite", "PubMatic", "Index", "AdX", "Xandr", "OpenPath", "Meta", "TikTok",
                     "LinkedIn", "X", "YouTube"],
            "dsps": ["NA", "DV360", "TTD", "Adobe", "Amazon", "Yahoo", "Xandr"]}


@router.post("/api/tools/name")
def build_name(values: dict = Body(...), line_item: bool = False):
    name, problems = dl.taxonomy_name(values, line_item=line_item)
    return {"name": name, "problems": problems}


# ── libraries (campaign_reports) ─────────────────────────────────────────
@router.get("/api/tools/library")
def library(kind: str = Query(..., pattern="^(final|deck)$"), start: date | None = None, end: date | None = None):
    t = today_et()
    start, end = start or t - timedelta(days=30), end or t
    col = "end_date" if kind == "final" else "start_date"
    try:
        with store().engine.connect() as c:
            df = pd.read_sql(sa.text(
                "SELECT id, kind, order_id, line_item_id, order_name, advertiser, campaign, start_date, end_date, "
                f"file_name, status, note, run_url, created_at FROM campaign_reports WHERE kind = :k AND {col} "
                f"BETWEEN :s AND :e ORDER BY {col} DESC, advertiser"), c, params={"k": kind, "s": start, "e": end})
    except Exception:  # noqa: BLE001 — table not created yet
        df = pd.DataFrame()
    if len(df):
        # Rows stored before the order-name fix carry GAM's billing entity
        # ("[nw] ADX") as advertiser and the order id as campaign.
        import final_report_workbook as frw
        bad = df["advertiser"].fillna("").str.startswith("[nw]") | (df["campaign"].astype(str) == df["order_id"].astype(str))
        for i in df.index[bad]:
            a = frw.derive({"order": {}, "line_items": []}, {}, df.at[i, "order_name"])
            df.at[i, "advertiser"], df.at[i, "campaign"] = a["advertiser"], a["campaign"]
    rows = df.to_dict("records")
    if rows:
        import campaign_reports_auto as cra
        for r in rows:  # older rows stored the raw script output
            if r.get("status") != "ok" and r.get("note"):
                r["note"] = cra.failure_note(str(r["note"]))
        if kind == "deck":
            rows = _latest_decks(rows)
    return _clean({"start": start, "end": end, "rows": rows})


def _latest_decks(rows: list[dict]) -> list[dict]:
    """Hide deck rows a newer row already covers: a line re-shot (or folded
    into a per-campaign deck) shows once, as its newest result."""
    seen: set[tuple[str, str]] = set()
    keep = []
    for r in sorted(rows, key=lambda x: str(x.get("created_at") or ""), reverse=True):
        lines = {(str(r["order_id"]), x) for x in str(r.get("line_item_id") or "").split(",") if x}
        if lines and lines <= seen:
            continue
        seen |= lines
        keep.append(r)
    col = "start_date"
    return sorted(keep, key=lambda x: (str(x.get(col) or ""), str(x.get("advertiser") or "")), reverse=True)


@router.get("/api/tools/file/{rid}")
def file(rid: int):
    with store().engine.connect() as c:
        r = c.execute(sa.text("SELECT file_name, file_bytes FROM campaign_reports WHERE id = :i"), {"i": rid}).first()
    if not r or r[1] is None:
        raise HTTPException(404, "no file")
    return Response(bytes(r[1]), media_type="application/octet-stream",
                    headers={"Content-Disposition": f'attachment; filename="{r[0]}"'})


# ── GitHub workflows ─────────────────────────────────────────────────────
@router.post("/api/tools/dispatch/{key}", dependencies=[Depends(same_origin)])
def dispatch(key: str, inputs: dict = Body(default={})):
    if key not in WORKFLOWS:
        raise HTTPException(400, "unknown workflow")
    if not gha.configured():
        raise HTTPException(503, "GITHUB_DISPATCH_TOKEN is not set on this app")
    try:
        gha.dispatch(WORKFLOWS[key], inputs)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, str(e)) from e
    return {"ok": True}


@router.get("/api/tools/runs/{key}")
def runs(key: str):
    if key not in WORKFLOWS:
        raise HTTPException(400, "unknown workflow")
    if not gha.configured():
        return {"configured": False, "runs": []}
    try:
        # Runs someone (or the schedule) started; pushes that touched the
        # workflow file are code changes, not reports.
        rs = [r for r in gha.recent_runs(WORKFLOWS[key], n=15) if r.get("event") != "push"][:6]
    except Exception as e:  # noqa: BLE001
        return {"configured": True, "runs": [], "error": "No runs yet." if "404" in str(e) else str(e)}
    return {"configured": True, "runs": [{**r, "label": gha.run_label(r)} for r in rs]}


@router.get("/api/tools/runs/{key}/{run_id}/files")
def run_files(key: str, run_id: int):
    out = []
    for a in gha.run_artifacts(run_id):
        if a["expired"]:
            continue
        for path, data in gha.artifact_files(a["id"]).items():
            if path.endswith(WANTED.get(key, ())):
                out.append({"name": path.split("/")[-1], "artifact": a["id"], "path": path, "size": len(data),
                            "text": data.decode("utf-8", "replace") if path.endswith(".md") else None})
    return {"files": out}


@router.get("/api/tools/artifact/{artifact_id}")
def artifact_file(artifact_id: int, path: str):
    files = gha.artifact_files(artifact_id)
    if path not in files:
        raise HTTPException(404, "not in artifact")
    return Response(files[path], media_type="application/octet-stream",
                    headers={"Content-Disposition": f'attachment; filename="{path.split("/")[-1]}"'})


# ── TAG IVT ──────────────────────────────────────────────────────────────
def _tag_table(c):
    import build_tag_ivt_deck as bt
    bt.ensure_table(c)


@router.get("/api/tools/tag")
def tag(year: int | None = None):
    t = today_et()
    year = year or (t.year if t.month > 1 else t.year - 1)
    with store().engine.begin() as c:
        _tag_table(c)
        df = pd.read_sql(sa.text("SELECT * FROM tag_ivt_months WHERE month BETWEEN :a AND :b"), c,
                         params={"a": date(year, 1, 1), "b": date(year, 12, 1)})
        deck = c.execute(sa.text("SELECT id, file_name, note, created_at FROM campaign_reports "
                                 "WHERE kind='tag' AND order_id=:y AND status='ok'"), {"y": str(year)}).first()
        books = [dict(r._mapping) for r in c.execute(sa.text(
            "SELECT id, kind, file_name, note FROM campaign_reports WHERE kind IN ('tag_ga', 'tag_gam') "
            "AND order_id=:y AND status='ok' ORDER BY kind"), {"y": str(year)})]
        gam = next((b for b in books if b["kind"] == "tag_gam"), None)
    by_m = {pd.Timestamp(r["month"]).month: r for r in df.to_dict("records")}
    months = []
    for m in range(1, 13):
        r = by_m.get(m, {})
        row = {"month": m, "label": f"{calendar.month_abbr[m]} {year}"}
        for k in TAG_FIELDS:
            v = r.get(k)
            v = None if v is None or (isinstance(v, float) and pd.isna(v)) else float(v)
            row[k] = round(v * 100, 4) if (k in PCT and v is not None) else v
        months.append(row)
    return _clean({"year": year, "years": list(range(t.year, 2025, -1)), "months": months,
                   "deck": dict(deck._mapping) if deck else None, "gam": gam, "books": books})


@router.put("/api/tools/tag/{year}", dependencies=[Depends(same_origin)])
def save_tag(year: int, months: list[dict] = Body(...)):
    n = 0
    with store().engine.begin() as c:
        _tag_table(c)
        for row in months:
            m = int(row.get("month", 0))
            if not 1 <= m <= 12:
                continue
            vals = {}
            for k in TAG_FIELDS:
                v = row.get(k)
                if v in (None, ""):
                    vals[k] = None
                    continue
                v = float(re.sub(r"[,\s%]", "", str(v)))
                vals[k] = v / 100 if k in PCT else int(round(v))
            if all(v is None for v in vals.values()):
                continue
            vals["month"] = date(year, m, 1)
            c.execute(sa.text(
                f"INSERT INTO tag_ivt_months (month, {', '.join(TAG_FIELDS)}) VALUES "
                f"(:month, {', '.join(':' + k for k in TAG_FIELDS)}) ON CONFLICT (month) DO UPDATE SET "
                + ", ".join(f"{k}=EXCLUDED.{k}" for k in TAG_FIELDS) + ", updated_at=CURRENT_TIMESTAMP"), vals)
            n += 1
    return {"saved": n}
