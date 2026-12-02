import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import build_tag_ivt_deck as bt  # noqa: E402


def _seed_rows():
    return {m: {"ga4_pageviews": pv, "dv_prebid": dv, "sivt_display": sd, "sivt_video": sv,
                "sivt_overall": bt.SEED_OVERALL_2026[m],
                "dv_display_imps": bt.SEED_DV_IMPS[m][0], "dv_video_imps": bt.SEED_DV_IMPS[m][1]}
            for m, (pv, dv, sd, sv) in bt.SEED_2026.items()}


def test_aggregate_matches_the_deck_as_sent():
    agg = bt.aggregate(_seed_rows(), {})
    assert agg["month_pre"][0] == ["Jan", "88,799,843", "86,029,638", "3.12%"]
    assert agg["month_pre"][9] == ["Oct", "—", "—", "—"]
    assert agg["q_pre"][0] == ["Q1", "244,155,957", "236,564,615", "3.11%"]
    assert agg["q_pre"][2] == ["Q3", "137,249,915", "130,356,279", "5.02%"]
    assert agg["q_pre"][4] == ["YTD", "505,703,853", "485,972,237", "3.90%"]
    assert agg["through"] == 9
    # SIVT = DV Inventory Quality Fraud/SIVT ÷ Monitored, corrected 2026-12-01 (the deck sent
    # through September showed every rate 10x too low, e.g. May display 0.07% instead of 0.65%).
    assert agg["month_sivt"][4][2] == "0.65%"          # May display
    assert agg["month_sivt"][0] == ["Jan", "0.40%", "0.42%", "0.24%"]   # overall weighted by DV imps
    assert agg["month_sivt"][4] == ["May", "0.60%", "0.65%", "0.16%"]
    assert agg["month_sivt"][8] == ["Sep", "0.53%", "0.57%", "0.22%"]
    # DV impressions beat GAM weights, so passing GAM weights changes nothing
    w = {m: (9.0, 1.0) for m in range(1, 13)}
    assert bt.aggregate(_seed_rows(), w)["month_sivt"] == agg["month_sivt"]


def test_dv_impressions_beat_gam_weights():
    rows = {1: {"ga4_pageviews": 10, "dv_prebid": 9, "sivt_display": 0.001, "sivt_video": 0.0,
                "dv_display_imps": 1, "dv_video_imps": 1}}
    assert bt.aggregate(rows, {1: (1000.0, 1.0)})["month_sivt"][0][1] == "0.05%"


def test_missing_months():
    rows = _seed_rows()
    assert bt.missing_months(rows, 2026, date(2026, 11, 2)) == []   # 2 days after
    assert bt.missing_months({}, 2026, date(2026, 2, 3))[0] == "January 2026"
    assert bt.missing_months(rows, 2026, date(2026, 11, 3)) == ["October 2026"]
    assert bt.missing_months(rows, 2026, date(2026, 10, 2)) == []


def test_fill_deck(tmp_path):
    pytest.importorskip("pptx")
    from pptx import Presentation
    rows = _seed_rows()
    rows[10] = {"ga4_pageviews": 50_000_000, "dv_prebid": 48_000_000,
                "sivt_display": 0.0005, "sivt_video": 0.0002}
    out = tmp_path / "deck.pptx"
    bt.fill_deck(bt.aggregate(rows, {}), 2026, out)
    p = Presentation(str(out))
    texts = [sh.text_frame.text for s in p.slides for sh in s.shapes if sh.has_text_frame]
    assert "DATA THROUGH OCTOBER 2026" in texts
    tables = [sh.table for sh in p.slides[3].shapes if sh.has_table]
    assert [c.text for c in tables[0].rows[10].cells] == ["Oct", "50,000,000", "48,000,000", "4.00%"]
    assert any("data through October" in t for t in texts)
    # next year: same deck, year swapped, empty tables
    out2 = tmp_path / "deck27.pptx"
    bt.fill_deck(bt.aggregate({}, {}), 2027, out2)
    t2 = [sh.text_frame.text for s in Presentation(str(out2)).slides for sh in s.shapes if sh.has_text_frame]
    assert any("Newsweek IVT 2027 Monitoring Report" in t for t in t2)


def test_write_workbooks_fills_the_sharepoint_templates(tmp_path):
    pytest.importorskip("openpyxl")
    import pandas as pd
    from openpyxl import load_workbook
    rows = _seed_rows()
    gam = pd.DataFrame([{"ad_unit": "newsweek", "month": "2027-01", "ad_exchange": 10, "open_bidding": 2,
                         "pmp_pa": 3, "ad_server": 40, "pmp_pd_pg": 5, "gam_total": 60},
                        {"ad_unit": "vid.newsweek", "month": "2027-01", "ad_exchange": 1, "open_bidding": 0,
                         "pmp_pa": 0, "ad_server": 4, "pmp_pd_pg": 0, "gam_total": 5}])
    ga, gm = bt.write_workbooks(gam, {1: rows[1]}, tmp_path, 2027, 1)
    assert ga.name == "DV-GA_discrepancy_2027.xlsx" and gm.name == "DV-GAM_discrepancy_report.xlsx"
    ws = load_workbook(ga)["Y2027"]                       # sheet renamed for the year
    assert ws["B6"].value == 202701 and ws["D6"].value == 88_799_843 and ws["D7"].value is None
    assert ws["F6"].value.startswith("=IFERROR(")         # the template's formula, untouched
    assert ws["D6"].font.color.rgb == load_workbook(bt.GA_TEMPLATE)["Y2026"]["D6"].font.color.rgb  # its blue
    wb = load_workbook(gm)
    assert wb.sheetnames == ["Quarters", "inpage display 2027", "instream video 2027"]
    d = wb["inpage display 2027"]
    assert [d.cell(8, c).value for c in range(2, 9)] == [10, 2, 3, 40, 5, 60, 368_664_647]
    assert abs(d["J8"].value - 1548738 / 368664647) < 1e-12 and d["B9"].value is None and d["J17"].value is None
    assert wb["instream video 2027"]["G8"].value.startswith("=IF(COUNT(")   # video total stays a formula
    assert "'inpage display 2027'!" in wb["Quarters"]["B7"].value          # roll-up retargeted to the new year


def test_workbooks_store_formula_results(tmp_path):
    """Previews that don't calculate (Protected View, Outlook, Quick Look) still show the discrepancy."""
    pytest.importorskip("pycel")
    import pandas as pd
    from openpyxl import load_workbook
    rows = _seed_rows()
    gam = pd.DataFrame([{"ad_unit": "newsweek", "month": "2026-01", "ad_exchange": 1, "open_bidding": 1,
                         "pmp_pa": 1, "ad_server": 1, "pmp_pd_pg": 1, "gam_total": 400_000_000},
                        {"ad_unit": "vid.newsweek", "month": "2026-01", "ad_exchange": 1, "open_bidding": 0,
                         "pmp_pa": 0, "ad_server": 1, "pmp_pd_pg": 0, "gam_total": 2}])
    ga, gm = bt.write_workbooks(gam, rows, tmp_path, 2026, 1)
    v = load_workbook(ga, data_only=True)["Y2026"]
    assert round(v["F6"].value, 4) == 0.0312 and round(v["G6"].value, 4) == 0.0311   # Jan, Q1 as in the deck
    assert load_workbook(ga)["Y2026"]["F6"].value.startswith("=IFERROR(")              # formula still there
    d = load_workbook(gm, data_only=True)["inpage display 2026"]
    assert round(d["I8"].value, 4) == round(1 - 368_664_647 / 400_000_000, 4)


def test_one_percent_wording(tmp_path):
    """Slides 2 and 9 say 'below 1%' (not 'far below') while every monthly series stays
    under 1%, and drop the claim the month any series reaches it."""
    pytest.importorskip("pptx")
    from pptx import Presentation

    def texts(rows):
        out = tmp_path / "d.pptx"
        bt.fill_deck(bt.aggregate(rows, {}), 2026, out)
        return [sh.text_frame.text for s in Presentation(str(out)).slides
                for sh in s.shapes if sh.has_text_frame]

    t = texts(_seed_rows())
    assert not any("far below" in x for x in t)
    assert any("sophisticated invalid traffic stays below 1%." in x for x in t)               # slide 2
    assert "Sophisticated invalid traffic stays below the 1% goal, every month of 2026." in t  # slide 9
    rows = _seed_rows()
    rows[5]["sivt_display"] = 0.012          # one display month over 1%, overall may still be under
    t = texts(rows)
    assert not any("below 1%" in x or "below the 1% goal" in x for x in t)
    assert any("measured against the 1% goal" in x for x in t)
