import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import campaign_reports_auto as cra  # noqa: E402


def test_default_window():
    assert cra.default_window("final", date(2026, 11, 28)) == (date(2026, 11, 27), date(2026, 11, 27))
    assert cra.default_window("deck", date(2026, 11, 28)) == (date(2026, 11, 26), date(2026, 11, 28))


def test_filters():
    assert cra.is_report_order("1", "Newsweek_Direct_Health_x")
    assert cra.is_report_order("1", "Newsweek_PG_Gambling_x")
    assert not cra.is_report_order("1", "Newsweek_PD_x")
    assert not cra.is_report_order("4082002976", "Newsweek_Direct_Test")
    assert cra.is_on_site_line("Newsweek_Direct_Tech_x_Display_SO1")
    assert not cra.is_on_site_line("Newsweek_Direct_Tech_x_Apple-News_SO1")
    assert not cra.is_on_site_line("Newsweek_Direct_x_Newsletter-Bulletin_SO1")


def test_name_parts():
    n = "Newsweek_Direct_Health_NA_NA_NA_NA_Elevance-Health_AI--Health-Summit_US_Display_SO1_Team-USA_AShah"
    assert cra.name_parts(n) == ("Elevance Health", "AI Health Summit")
    assert cra.name_parts("short") == ("", "short")


def test_failure_note_is_one_readable_line():
    from campaign_reports_auto import failure_note
    out = ("  page finder: x\n  ABORTING — no recent article in the vertical passed both page tests; pick one by hand\n")
    assert failure_note(out) == "no recent article in the vertical passed both page tests; pick one by hand"
    fault = ("  !! getPreviewUrl(1,2): Error summary: {'faultMessage': '[CreativePreviewError."
             "CANNOT_GENERATE_PREVIEW_URL_FOR_NATIVE_CREATIVES @ ]', 'requestId': 'abc'}\n0 shot(s) -> /tmp/x")
    assert failure_note(fault).startswith("native creative: GAM can't make preview links")
    assert "requestId" not in failure_note(fault)
    assert failure_note("") == "failed"


def test_capture_mode_from_the_line_name():
    from campaign_reports_auto import capture_mode
    assert capture_mode("Newsweek_PG_Tech_ADX_DV360_Omnicom_OMD_Apple-Siri-AI-Q127_US_Interstitial_$16_Team-USA_ILee") == "interstitial"
    assert capture_mode("Newsweek_Direct_Auto_NA_NA_NA_NA_Jeep_Wagoneer_US_Video-Pre-roll_$20_Team-USA_ILee") == "video"
    assert capture_mode("Newsweek_Direct_Health_NA_NA_NA_NA_Bayer_Campaign_US_Display_$15_Team-USA_BKaretny") == "article"


def test_apple_news_lines_route_to_the_renderer():
    from types import SimpleNamespace as N
    ph = lambda *wh: N(creativePlaceholders=[N(size=N(width=w, height=h)) for w, h in wh])
    assert cra.is_apple_news_line("Newsweek_Direct_Health_x_eClinicalWorks_Conf_US_AppleNews_IO1_Team-USA_BK")
    assert cra.is_apple_news_line("x_Display_SO1", ph((1242, 699), (1242, 2208)))
    assert not cra.is_apple_news_line("x_Display_SO1", ph((300, 250), (970, 250)))
    assert cra.is_deck_line("x_AppleNews_SO1") and not cra.is_deck_line("x_Newsletter-Bulletin_SO1")


def test_apple_news_sizes_are_off_site():
    from types import SimpleNamespace as N
    ph = lambda *wh: N(creativePlaceholders=[N(size=N(width=w, height=h)) for w, h in wh])
    name = "Newsweek_Direct_Health_x_PepsiCo-Foundation_US_Display_SO1"
    assert not cra.is_on_site_line(name, ph((1242, 699)))
    assert not cra.is_on_site_line(name, ph((1242, 699), (111, 111)))
    assert cra.is_on_site_line(name, ph((1242, 699), (300, 250)))  # mixed: shoot the web sizes
    assert cra.is_on_site_line(name, ph())
    assert cra.is_on_site_line(name)
