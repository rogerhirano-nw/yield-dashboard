import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import screenshots_auto_spec as sas  # noqa: E402


def test_build_spec(tmp_path):
    (tmp_path / "manifest.json").write_text(json.dumps({
        "order_id": "4204198540", "line_item_id": "7440274079",
        "order_name": "Newsweek_Direct_Health_NA_NA_NA_NA_Elevance-Health_AI-Health-Summit_US_"
                      "Display_SO01150_Team-USA_AShah",
        "article_url": "https://www.newsweek.com/some-article-123?x=1", "captured": "23 Sep 2026"}))
    for n in ("7440274079_1_300x250_mobile_context_framed.png",
              "7440274079_1_970x250_desktop_context_framed.png",
              "7440274079_1_970x250_desktop_context.png",
              "7440274079_1_970x250_desktop_crop.png"):
        (tmp_path / n).write_bytes(b"")
    s = sas.build_spec(tmp_path, {"AShah": "Amit Shah"})
    assert s["advertiser"] == "Elevance Health" and s["campaign"] == "AI Health Summit"
    assert s["seller"] == "Amit Shah" and s["page_url"] == "newsweek.com/some-article-123"
    assert [x["file"] for x in s["shots"]] == ["7440274079_1_970x250_desktop_context_framed.png",
                                              "7440274079_1_300x250_mobile_context_framed.png"]
    assert s["shots"][0]["title"] == "Billboard on desktop"


def test_tech_vertical_accepts_the_tags_the_tech_section_uses():
    # 2026-11-28: every /tech article read cat=nwus-news, nwus-business or nwus-ai
    from capture_screenshots import accepted_cats
    cats = accepted_cats(["technology"])
    assert {"nwus-technology", "nwus-ai", "nwus-news", "nwus-business"} <= set(cats)
    assert accepted_cats(["health"]) == ["nwus-health"]   # other verticals unchanged


def test_build_spec_ignores_second_frames(tmp_path):
    # interstitial mode also leaves "..._t2_context_framed.png"; sorting them
    # crashed the spec (bool vs None) — 2026-11-28, line 7496324356
    import json
    (tmp_path / "manifest.json").write_text(json.dumps({
        "order_name": "Newsweek_PG_Tech_ADX_DV360_Omnicom_OMD_Apple-Siri-AI-Q127_US_Interstitial_$16_Team-USA_ILee",
        "line_item_id": "7496324356", "order_id": "4257718205", "article_url": "https://www.newsweek.com/x-1234567"}))
    for n in ("7496324356_1_2x1_mobile", "7496324356_1_2x1_desktop", "7496324356_1_2x1_desktop_t2"):
        (tmp_path / f"{n}_context_framed.png").write_bytes(b"")
    spec = sas.build_spec(tmp_path, {})
    assert [s["device"] for s in spec["shots"]] == ["Desktop", "Mobile"]
    assert spec["shots"][0]["title"] == "Interstitial on desktop"


def test_seller_found_on_13_part_order_names(tmp_path):
    # 2026-11-29: the 12-12-12 interstitial deck had no seller slide because its
    # order name has 13 parts and the seller was only read from 14-part names
    (tmp_path / "manifest.json").write_text(json.dumps({
        "order_id": "4239239952", "line_item_id": "7472702553",
        "order_name": "Newsweek_PG_Entertainment_ADX_DV360_Omnicom_OMD_AppleTv-12-12-12-Q127_US_"
                      "Interstitial_$16_Team-USA_ILee",
        "article_url": "https://www.newsweek.com/a-1", "captured": "28 Nov 2026"}))
    (tmp_path / "7472702553_1_1x1_mobile_context_framed.png").write_bytes(b"")
    s = sas.build_spec(tmp_path, {"ILee": "Ivy Lee"})
    assert s["seller"] == "Ivy Lee"
    assert (s["advertiser"], s["campaign"]) == ("AppleTv", "12 12 12 Q127")  # not "… Q127" / "US"


def test_find_seller():
    ae = {"ILee": "Ivy Lee", "AShah": "Amit Shah"}
    assert sas.find_seller(["Newsweek_Direct_x_Team-USA_AShah_extra"], ae) == "Amit Shah"
    assert sas.find_seller(["no_seller_here", "Newsweek_PG_y_ILee"], ae) == "Ivy Lee"
    assert sas.find_seller(["Newsweek_PG_y_Nobody", ""], ae) == ""
