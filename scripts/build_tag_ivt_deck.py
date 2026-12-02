#!/usr/bin/env python3
"""Rebuild the TAG IVT Monitoring Report deck from this year's monthly numbers.

The deck (`templates/tag_ivt_deck_template.pptx`, the 2026 deck as sent
through September) is filled, never redesigned: the slide 4 pre-bid tables,
the slide 9 SIVT tables, and the headline figures that repeat them (cover
"DATA THROUGH …", slide 2 "SIVT x% across <year> to date", slide 5 "% of GA4
pageviews screened", the footnotes' "data through …").

Inputs per month live in Postgres `tag_ivt_months` — typed into the
dashboard's Tools → TAG IVT tab, because neither number has an API here:
GA4 web pageviews and DoubleVerify pre-bid requests (slide 4), and DV
post-bid SIVT rate for display and video (slide 9). Overall / quarterly /
YTD SIVT is weighted by DV post-bid impressions when they're entered, else by
GAM's gross count for the same ad unit (`tag_ivt_gam_pull.pull`; GAM and DV
gross agree within a few %, which can't move a 2-decimal rate).

Run monthly by `tag_ivt_monthly.yml` (Logic App la-sched-yield-tag-ivt, the
4th at 09:00 ET — DV needs ~3 days after month end) and on demand from the
Tools tab. Stores the deck in `campaign_reports` (kind `tag`), writes the GAM
columns CSV for the DV-GAM workbook, and lists any closed month still missing
its DV / GA4 numbers (the workflow emails that list to adops@).

Usage: python scripts/build_tag_ivt_deck.py [--year 2026] [--out DIR] [--no-gam] [--no-store]
"""
from __future__ import annotations

import argparse
import calendar
import json
import os
import sys
from copy import deepcopy
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "scripts"))
TEMPLATE = REPO / "templates" / "tag_ivt_deck_template.pptx"
TEMPLATE_YEAR = 2026
ET = ZoneInfo("America/New_York")
MONTHS = [calendar.month_abbr[m] for m in range(1, 13)]
DASH = "—"

DDL = """
CREATE TABLE IF NOT EXISTS tag_ivt_months (
    month            DATE PRIMARY KEY,      -- first of the month
    ga4_pageviews    BIGINT,
    dv_prebid        BIGINT,
    sivt_display     DOUBLE PRECISION,      -- fraction: 0.0004 means 0.04 percent
    sivt_video       DOUBLE PRECISION,
    sivt_overall     DOUBLE PRECISION,      -- optional: DV's own overall rate; else weighted
    dv_display_imps  BIGINT,                -- optional: DV post-bid gross, for weighting
    dv_video_imps    BIGINT,
    note             TEXT,
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
)
"""

# The 2026 starting rows (data through September), used only when tag_ivt_months is empty.
# Pageviews and DV pre-bid are the deck as sent. SIVT is DV Inventory Quality's exact
# Fraud/SIVT ÷ Monitored per media type, read 2026-12-01: the deck sent through September
# carried every SIVT rate 10x too low (e.g. Sep display 0.06% vs 0.57%), corrected here.
# SEED_DV_IMPS = DV monitored impressions (display, video), which weight the overall rate.
SEED_2026 = {
    1: (88_799_843, 86_029_638, 1548738/368664647, 98288/40866448),
    2: (76_449_175, 73_990_594, 1269007/315183989, 96311/36763484),
    3: (78_906_939, 76_544_383, 1189471/318200666, 107071/40385376),
    4: (44_598_903, 43_771_981, 533193/180336104, 52202/21454918),
    5: (40_298_053, 36_840_158, 1034029/158740796, 33143/20537936),
    6: (39_401_025, 38_439_204, 785434/183194931, 32729/24230099),
    7: (41_820_559, 39_544_135, 799682/193303004, 36781/25482161),
    8: (42_787_009, 40_292_568, 860491/194517888, 47024/23052878),
    9: (52_642_347, 50_519_576, 1368554/241814861, 62767/29126606),
}
SEED_DV_IMPS = {
    1: (368_664_647, 40_866_448),
    2: (315_183_989, 36_763_484),
    3: (318_200_666, 40_385_376),
    4: (180_336_104, 21_454_918),
    5: (158_740_796, 20_537_936),
    6: (183_194_931, 24_230_099),
    7: (193_303_004, 25_482_161),
    8: (194_517_888, 23_052_878),
    9: (241_814_861, 29_126_606),
}
SEED_OVERALL_2026 = {m: None for m in SEED_2026}   # weighted from SEED_DV_IMPS


# ── pure maths (tested) ──────────────────────────────────────────────────
def _pct(x, dp=2) -> str:
    return DASH if x is None else f"{x * 100:.{dp}f}%"


def _int(x) -> str:
    return DASH if x is None else f"{int(x):,}"


def complete(row: dict | None) -> bool:
    return bool(row) and all(row.get(k) is not None for k in
                             ("ga4_pageviews", "dv_prebid", "sivt_display", "sivt_video"))


def aggregate(rows: dict[int, dict], weights: dict[int, tuple[float, float]]) -> dict:
    """rows: month → inputs (complete months only count). weights: month →
    (display, video) impressions used to weight SIVT. Returns the strings for
    both slides, plus the headline numbers."""
    months = {m: r for m, r in rows.items() if complete(r)}

    def prebid(ms):
        pv = sum(months[m]["ga4_pageviews"] for m in ms)
        dv = sum(months[m]["dv_prebid"] for m in ms)
        return pv, dv, ((pv - dv) / pv if pv else None)

    def sivt(ms):
        d_w = v_w = d_s = v_s = 0.0
        for m in ms:
            r = months[m]
            dw = r.get("dv_display_imps") or weights.get(m, (0, 0))[0]
            vw = r.get("dv_video_imps") or weights.get(m, (0, 0))[1]
            d_w += dw; v_w += vw
            d_s += dw * r["sivt_display"]; v_s += vw * r["sivt_video"]
        disp = d_s / d_w if d_w else (sum(months[m]["sivt_display"] for m in ms) / len(ms))
        vid = v_s / v_w if v_w else (sum(months[m]["sivt_video"] for m in ms) / len(ms))
        tot = (d_s + v_s) / (d_w + v_w) if (d_w + v_w) else (disp + vid) / 2
        return tot, disp, vid

    out = {"month_pre": [], "q_pre": [], "month_sivt": [], "q_sivt": []}
    for m in range(1, 13):
        if m in months:
            pv, dv, disc = prebid([m])
            t, d, v = sivt([m])
            if months[m].get("sivt_overall") is not None:   # DV's own figure wins
                t = months[m]["sivt_overall"]
            out["month_pre"].append([MONTHS[m - 1], _int(pv), _int(dv), _pct(disc)])
            out["month_sivt"].append([MONTHS[m - 1], _pct(t), _pct(d), _pct(v)])
        else:
            out["month_pre"].append([MONTHS[m - 1], DASH, DASH, DASH])
            out["month_sivt"].append([MONTHS[m - 1], DASH, DASH, DASH])
    for q in range(4):
        ms = [m for m in range(3 * q + 1, 3 * q + 4) if m in months]
        if ms:
            pv, dv, disc = prebid(ms)
            t, d, v = sivt(ms)
            out["q_pre"].append([f"Q{q + 1}", _int(pv), _int(dv), _pct(disc)])
            out["q_sivt"].append([f"Q{q + 1}", _pct(t), _pct(d), _pct(v)])
        else:
            out["q_pre"].append([f"Q{q + 1}", DASH, DASH, DASH])
            out["q_sivt"].append([f"Q{q + 1}", DASH, DASH, DASH])
    ms = sorted(months)
    if ms:
        pv, dv, disc = prebid(ms)
        t, d, v = sivt(ms)
        out["q_pre"].append(["YTD", _int(pv), _int(dv), _pct(disc)])
        out["q_sivt"].append(["YTD", _pct(t), _pct(d), _pct(v)])
        out.update(ytd_disc=disc, ytd_sivt=t, through=max(ms),
                   # the 1% claim covers every series on slide 9, not just overall
                   max_month_sivt=max(max(sivt([m])) for m in ms))
    else:
        out["q_pre"].append(["YTD", DASH, DASH, DASH])
        out["q_sivt"].append(["YTD", DASH, DASH, DASH])
        out.update(ytd_disc=None, ytd_sivt=None, through=None, max_month_sivt=None)
    return out


def missing_months(rows: dict[int, dict], year: int, today: date) -> list[str]:
    """Closed months (3+ days past month end, as the runbook says) without all four inputs."""
    out = []
    for m in range(1, 13):
        last = date(year, m, calendar.monthrange(year, m)[1])
        if (today - last).days >= 3 and not complete(rows.get(m)):
            out.append(f"{calendar.month_name[m]} {year}")
    return out


# ── pptx filling ─────────────────────────────────────────────────────────
def _set(tf, text: str) -> None:
    """Replace a text frame's / cell's text, keeping the first run's styling."""
    paras = tf.paragraphs
    runs = paras[0].runs
    if runs:
        runs[0].text = text
        for r in runs[1:]:
            r.text = ""
    else:
        paras[0].text = text
    for p in paras[1:]:
        for r in p.runs:
            r.text = ""


def _fill_table(tbl, rows: list[list[str]]) -> None:
    for i, vals in enumerate(rows, start=1):
        for j, v in enumerate(vals):
            _set(tbl.cell(i, j).text_frame, v)


def fill_deck(agg: dict, year: int, out: Path, template: Path = TEMPLATE) -> None:
    from pptx import Presentation
    prs = Presentation(str(template))
    through = (f"{calendar.month_name[agg['through']]}" if agg["through"] else "")
    ty = str(TEMPLATE_YEAR)

    def walk(slide):
        for sh in slide.shapes:
            yield sh

    for idx, slide in enumerate(prs.slides, start=1):
        tables = [sh for sh in walk(slide) if sh.has_table]
        if idx == 4 and len(tables) >= 2:
            _fill_table(tables[0].table, agg["month_pre"])
            _fill_table(tables[1].table, agg["q_pre"])
        if idx == 9 and len(tables) >= 2:
            _fill_table(tables[0].table, agg["month_sivt"])
            _fill_table(tables[1].table, agg["q_sivt"])
        for sh in walk(slide):
            if not sh.has_text_frame:
                continue
            t = sh.text_frame.text
            new = t
            if t.startswith("DATA THROUGH"):
                new = f"DATA THROUGH {through.upper()} {year}"
            elif t.startswith("SIVT ") and "to date" in t and agg["ytd_sivt"] is not None:
                new = f"SIVT {_pct(agg['ytd_sivt'])} across {year} to date"
            elif t.startswith("DV pre-bid screens") and agg["ytd_disc"] is not None:
                new = f"DV pre-bid screens {round((1 - agg['ytd_disc']) * 100)}% of GA4 pageviews"
            elif "YTD discrepancy vs GA4" in t and agg["ytd_disc"] is not None:
                new = (f"DoubleVerify evaluates each page before any ad is requested. "
                       f"{year} YTD discrepancy vs GA4: {_pct(agg['ytd_disc'])}.")
            elif idx == 5 and t.strip().endswith("%") and len(t.strip()) <= 6 and t.strip() != "100%" \
                    and agg["ytd_disc"] is not None:
                new = _pct(1 - agg["ytd_disc"], 1)
            elif "data through" in t and through:
                import re
                new = re.sub(r"data through \w+", f"data through {through}", t)
            elif "below the 1% goal" in t and agg["max_month_sivt"] is not None:   # slide 9
                new = (f"Sophisticated invalid traffic stays below the 1% goal, every month of {year}."
                       if agg["max_month_sivt"] < 0.01 else
                       f"Sophisticated invalid traffic is measured against the 1% goal, month by month, {year}.")
            elif "stays far below 1%" in t and agg["max_month_sivt"] is not None:   # slide 2
                new = t.replace("stays far below 1%", "stays below 1%" if agg["max_month_sivt"] < 0.01
                                else "is measured against the 1% goal")
            if str(year) != ty:
                new = new.replace(ty, str(year))
            if new != t:
                _set(sh.text_frame, new)
    prs.save(str(out))


# ── IO ───────────────────────────────────────────────────────────────────
def ensure_table(c) -> None:
    """Create tag_ivt_months and, when empty, fill it with the 2026 deck as sent.
    ``c`` is a connection inside a transaction (the dashboard calls this too)."""
    import sqlalchemy as sa
    c.exec_driver_sql(DDL)
    if c.exec_driver_sql("SELECT count(*) FROM tag_ivt_months").scalar():
        return
    for m, (pv, dv, sd, sv) in SEED_2026.items():
        c.execute(sa.text(
            "INSERT INTO tag_ivt_months (month, ga4_pageviews, dv_prebid, sivt_display, "
            "sivt_video, sivt_overall, dv_display_imps, dv_video_imps, note) "
            "VALUES (:m, :pv, :dv, :sd, :sv, :so, :di, :vi, :n)"),
            {"m": date(2026, m, 1), "pv": pv, "dv": dv, "sd": sd, "sv": sv,
             "so": SEED_OVERALL_2026[m], "di": SEED_DV_IMPS[m][0], "vi": SEED_DV_IMPS[m][1],
             "n": "2026 deck through September; SIVT corrected 2026-12-01 from DV exact counts"})


def engine():
    import sqlalchemy as sa
    e = sa.create_engine(os.environ["DATABASE_URL"], pool_pre_ping=True)
    with e.begin() as c:
        ensure_table(c)
    return e


def load_rows(e, year: int) -> dict[int, dict]:
    import pandas as pd
    import sqlalchemy as sa
    with e.connect() as c:
        df = pd.read_sql(sa.text("SELECT * FROM tag_ivt_months WHERE month >= :a AND month <= :b"),
                         c, params={"a": date(year, 1, 1), "b": date(year, 12, 1)})
    out = {}
    for r in df.to_dict("records"):
        m = pd.Timestamp(r["month"]).month
        out[m] = {k: (None if pd.isna(v) else v) for k, v in r.items()}
    return out


def gam_weights(year: int, through: int):
    import tag_ivt_gam_pull as tg
    df = tg.pull(date(year, 1, 1), date(year, through, calendar.monthrange(year, through)[1]))
    w: dict[int, list[float]] = {}
    for r in df.to_dict("records"):
        m = int(r["month"].split("-")[1])
        tot = r["gam_total"] if r["ad_unit"] != tg.AD_UNITS["video"] else \
            r["ad_exchange"] + r["pmp_pa"] + r["ad_server"]
        slot = 0 if r["ad_unit"] == tg.AD_UNITS["display"] else 1
        w.setdefault(m, [0.0, 0.0])[slot] = float(tot)
    return {m: tuple(v) for m, v in w.items()}, df


GA_TEMPLATE = REPO / "templates" / "tag_dv_ga_template.xlsx"
GAM_TEMPLATE = REPO / "templates" / "tag_dv_gam_template.xlsx"
TEMPLATE_YEAR = 2026          # the year the two workbook templates were saved with
GA_FIRST, GAM_FIRST = 6, 8    # first month row on Y<year> and on the DV-GAM month sheets


def _swap_year(wb, year: int) -> None:
    """Rename the template's 2026 sheets and retarget every text cell and formula
    (the Quarters sheet points at 'inpage display 2026'!…)."""
    old = str(TEMPLATE_YEAR)
    for ws in wb.worksheets:
        if old in ws.title:
            ws.title = ws.title.replace(old, str(year))
    if year == TEMPLATE_YEAR:
        return
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for c in row:
                if isinstance(c.value, str) and old in c.value:
                    c.value = c.value.replace(old, str(year))


def _keep_merged_cells(wb) -> None:
    """openpyxl drops the blank inner cells of a merged range (e.g. A7 inside the
    Q1 block A6:A8) when it saves. Excel places cells by address so it doesn't
    mind, but Mac Quick Look / Outlook previews then shift the row left. Give each
    inner cell the top-left cell's style so it is written like the original."""
    from copy import copy

    from openpyxl.cell.cell import MergedCell
    for ws in wb.worksheets:
        for rng in ws.merged_cells.ranges:
            top = ws.cell(rng.min_row, rng.min_col)
            for row in ws.iter_rows(min_row=rng.min_row, max_row=rng.max_row,
                                    min_col=rng.min_col, max_col=rng.max_col):
                for c in row:
                    if isinstance(c, MergedCell) and not c.has_style:
                        c._style = copy(top._style)


def _cache_formula_values(path: Path) -> None:
    """Store each formula's computed result in the file next to the formula.
    openpyxl saves formulas without results, and Excel's Protected View, Outlook
    and SharePoint previews and Quick Look show those cells empty (the
    discrepancy and SIVT roll-ups). pycel computes them; the formulas stay live
    and Excel still recalculates on open."""
    import html
    import re
    import zipfile

    try:
        from pycel import ExcelCompiler
    except ImportError:  # the monthly workflow installs it; Excel still computes on open
        print(f"  pycel not installed: {path.name} keeps formulas without stored results")
        return

    xl = ExcelCompiler(filename=str(path))
    z = zipfile.ZipFile(path)
    files = {n: z.read(n) for n in z.namelist()}
    z.close()
    wbx = files["xl/workbook.xml"].decode()
    rels = files["xl/_rels/workbook.xml.rels"].decode()
    target = {m.group(1): m.group(2) for m in re.finditer(r'<Relationship[^>]*Id="([^"]+)"[^>]*Target="([^"]+)"', rels)}
    target.update({m.group(2): m.group(1) for m in re.finditer(r'<Relationship[^>]*Target="([^"]+)"[^>]*Id="([^"]+)"', rels)})
    cell_re = re.compile(r'<c r="([A-Z]+[0-9]+)"([^>]*)>(<f>.*?</f>)(?:<v>[^<]*</v>|<v/>)?</c>', re.S)
    for m in re.finditer(r'<sheet [^>]*name="([^"]+)"[^>]*r:id="([^"]+)"', wbx):
        name, rid = html.unescape(m.group(1)), m.group(2)
        part = "xl/" + target[rid].lstrip("/").removeprefix("xl/")
        xml = files[part].decode()

        def fill(c, name=name):
            ref, attrs, f = c.group(1), re.sub(r'\s+t="[^"]*"', "", c.group(2)), c.group(3)
            try:
                v = xl.evaluate(f"'{name}'!{ref}")
            except Exception:  # noqa: BLE001 — leave it to Excel
                return c.group(0)
            if isinstance(v, bool):
                return f'<c r="{ref}"{attrs} t="b">{f}<v>{int(v)}</v></c>'
            if isinstance(v, (int, float)):
                return f'<c r="{ref}"{attrs}>{f}<v>{repr(float(v)) if isinstance(v, float) else v}</v></c>'
            if v is None:
                return c.group(0)
            return f'<c r="{ref}"{attrs} t="str">{f}<v>{html.escape(str(v))}</v></c>'
        files[part] = cell_re.sub(fill, xml).encode()
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as out:
        for n, b in files.items():
            out.writestr(n, b)


def write_workbooks(df, rows: dict[int, dict], out: Path, year: int, through: int) -> tuple[Path, Path]:
    """The two TAG workbooks, filled into copies of the files AdOps keeps on
    SharePoint (templates/tag_dv_ga_template.xlsx, tag_dv_gam_template.xlsx), so
    every colour, number format, merged cell and formula is theirs:

    - ``DV-GA_discrepancy_<year>.xlsx`` (sheet ``Y<year>``): GA4 pageviews and DV
      pre-bid per month; discrepancies are the template's formulas.
    - ``DV-GAM_discrepancy_report.xlsx`` (``inpage display <year>``,
      ``instream video <year>``, ``Quarters``): GAM columns from the GAM pull, DV
      post-bid impressions and SIVT from ``tag_ivt_months``.

    Only input cells are written; a month without data is left blank."""
    from datetime import datetime as _dt

    import pandas as pd
    from openpyxl import load_workbook
    from openpyxl.workbook.properties import CalcProperties
    import tag_ivt_gam_pull as tg

    # ── DV-GA: pre-bid, GA4 pageviews vs DV pre-bid requests ──
    wb = load_workbook(GA_TEMPLATE)
    _swap_year(wb, year)
    ws = wb[f"Y{year}"]
    for m in range(1, 13):
        r, d = GA_FIRST + m - 1, rows.get(m, {})
        ws.cell(r, 2).value = int(f"{year}{m:02d}")
        ws.cell(r, 4).value = d.get("ga4_pageviews")
        ws.cell(r, 5).value = d.get("dv_prebid")
    _keep_merged_cells(wb)
    wb.calculation = CalcProperties(fullCalcOnLoad=True)   # Excel recomputes the formulas on open
    ga = out / f"DV-GA_discrepancy_{year}.xlsx"
    wb.save(ga)
    _cache_formula_values(ga)

    # ── DV-GAM: post-bid, GAM impressions vs DV measured, + SIVT ──
    wb = load_workbook(GAM_TEMPLATE)
    _swap_year(wb, year)
    for sheet, unit, dv_col, sivt_col in (
            ("inpage display", tg.AD_UNITS["display"], "dv_display_imps", "sivt_display"),
            ("instream video", tg.AD_UNITS["video"], "dv_video_imps", "sivt_video")):
        ws = wb[f"{sheet} {year}"]
        part = df[df["ad_unit"] == unit].copy() if df is not None and len(df) else pd.DataFrame()
        by_m = {}
        if len(part):
            part["m"] = pd.to_datetime(part["month"]).dt.month
            by_m = {int(x["m"]): x for x in part.to_dict("records")}
        for m in range(1, 13):
            r, g, d = GAM_FIRST + m - 1, by_m.get(m) if m <= through else None, rows.get(m, {})
            ws.cell(r, 1).value = _dt(year, m, 1)
            for col, key in ((2, "ad_exchange"), (3, "open_bidding"), (4, "pmp_pa"), (5, "ad_server"), (6, "pmp_pd_pg")):
                ws.cell(r, col).value = int(g[key]) if g is not None else None
            if sheet == "inpage display":           # video's G is the template's formula
                ws.cell(r, 7).value = int(g["gam_total"]) if g is not None else None
            ws.cell(r, 8).value = d.get(dv_col)
            ws.cell(r, 10).value = d.get(sivt_col)
    _keep_merged_cells(wb)
    wb.calculation = CalcProperties(fullCalcOnLoad=True)
    gam = out / "DV-GAM_discrepancy_report.xlsx"
    wb.save(gam)
    _cache_formula_values(gam)
    return ga, gam


def main() -> int:
    ap = argparse.ArgumentParser()
    today = datetime.now(ET).date()
    ap.add_argument("--year", type=int, default=int(os.environ.get("TAG_YEAR") or
                                                    (today.year if today.month > 1 else today.year - 1)))
    ap.add_argument("--out", default="out")
    ap.add_argument("--no-gam", action="store_true")
    ap.add_argument("--no-store", action="store_true")
    a = ap.parse_args()
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)

    e = engine()
    # DV pre-bid comes from DV's shared Drive folder when the service account can read it
    drive_note = ""
    try:
        import dv_prebid_drive as dpd
        for line in dpd.apply(e, dpd.fetch()):
            print("  DV Drive:", line)
    except Exception as ex:  # noqa: BLE001 — never block the deck on Drive
        drive_note = f"DV pre-bid wasn't read from DV's Drive folder ({ex}); type it in."
        print("  DV Drive:", drive_note)
    (out / "drive.txt").write_text(drive_note)
    rows = load_rows(e, a.year)
    done = [m for m in rows if complete(rows[m])]
    weights, books = {}, None
    last_closed = 12 if a.year < today.year else today.month - 1
    if last_closed >= 1 and not a.no_gam:
        # GAM columns for the DV-GAM workbook, through the last closed month —
        # the same definitions as Roger's saved "TAG:" interactive reports
        # (docs/tag_ivt_monitoring_report.md, step 1); also the SIVT weights.
        weights, gam_df = gam_weights(a.year, last_closed)
        gam_df.to_csv(out / f"tag_ivt_gam_{a.year}.csv", index=False)
        books = write_workbooks(gam_df, rows, out, a.year, last_closed)
    agg = aggregate(rows, weights)
    miss = missing_months(rows, a.year, today)
    deck = out / f"NEWSWEEK_IVT_{a.year}_MONITORING_REPORT.pptx"
    fill_deck(agg, a.year, deck)
    through = f"{a.year}-{agg['through']:02d}" if agg["through"] else f"{a.year}-00"
    summary = (f"Data through {calendar.month_name[agg['through']] if agg['through'] else '—'} {a.year} · "
               f"YTD discrepancy {_pct(agg['ytd_disc'])} · YTD SIVT {_pct(agg['ytd_sivt'])}"
               + (f" · missing: {', '.join(miss)}" if miss else ""))
    (out / "missing.json").write_text(json.dumps(miss))
    print(summary)
    if not a.no_store:
        sys.path.insert(0, str(REPO / "scripts"))
        import campaign_reports_auto as cra
        ce = cra.engine()
        cra.store(ce, {"kind": "tag", "order_id": str(a.year), "line_item_id": "",
                       "order_name": f"TAG IVT {a.year}", "advertiser": "TAG IVT Monitoring Report",
                       "campaign": str(a.year),
                       "start_date": date(a.year, 1, 1),
                       "end_date": date(a.year, agg["through"] or 1,
                                        calendar.monthrange(a.year, agg["through"] or 1)[1]),
                       "file_name": deck.name, "file_bytes": deck.read_bytes(),
                       "summary_md": summary, "note": summary, "status": "ok"})
        print(f"stored {deck.name} (through {through})")
        if books is not None:
            for kind, path, what in (("tag_ga", books[0], "DV-GA workbook (pre-bid)"),
                                     ("tag_gam", books[1], "DV-GAM workbook (post-bid + SIVT)")):
                cra.store(ce, {"kind": kind, "order_id": str(a.year), "line_item_id": "",
                               "order_name": f"TAG IVT {what} {a.year}",
                               "advertiser": what, "campaign": str(a.year),
                               "start_date": date(a.year, 1, 1),
                               "end_date": date(a.year, last_closed,
                                                calendar.monthrange(a.year, last_closed)[1]),
                               "file_name": path.name, "file_bytes": path.read_bytes(),
                               "note": f"Jan–{calendar.month_abbr[last_closed]} {a.year}", "status": "ok"})
                print(f"stored {path.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
