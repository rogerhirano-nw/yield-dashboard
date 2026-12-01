"""The daily Direct-campaign digest: which lines get flagged, and the email."""
from __future__ import annotations

from datetime import date, timedelta

import pytest

import dashboard_logic as dl

DAY = date(2026, 11, 30)  # the data day (yesterday)


def line(**kw):
    """An in-flight, healthy, on-pace STANDARD line; override what a test needs."""
    r = {
        "line_item_id": "1", "status": "Delivering", "line_item_type": "STANDARD",
        "start_date": DAY - timedelta(days=10), "end_date": DAY + timedelta(days=20),
        "impressions_goal": 300_000, "lifetime_impressions_delivered": 110_000,
        "pacing_pct": 100.0, "pace_band": "green",
        "viewability": 75.0, "view_band": "green", "view_target": 70.0, "view_prior": 75.0,
        "ctr": 0.3, "ctr_band": "green", "ctr_target": 0.3, "ctr_prior": 0.3,
        "viewable_imps_1d": 7_500, "measurable_imps_1d": 10_000, "clicks_1d": 30,
        "is_video": False, "sivt_band": "green", "sivt": 0.2,
    }
    for n in range(1, 8):
        r[f"impressions_{n}d"] = 10_000
    r.update(kw)
    return r


def kinds(r, **kw):
    return [i["kind"] for i in dl.direct_line_issues(r, DAY, kw or None)]


def test_healthy_line_has_no_issues():
    assert dl.direct_line_issues(line(), DAY) == []


def test_zero_run_counts_back_from_yesterday_within_flight():
    r = line(impressions_1d=0, impressions_2d=0, impressions_3d=None, impressions_4d=500)
    assert dl.zero_delivery_run(r, DAY) == 3
    assert dl.zero_delivery_run(r, DAY, start=DAY - timedelta(days=1)) == 2


def test_no_delivery_one_day_is_watch_two_days_critical():
    one = dl.direct_line_issues(line(impressions_1d=0), DAY)
    assert one[0]["kind"] == "no_delivery" and one[0]["severity"] == "watch"
    assert "yesterday" in one[0]["text"]
    two = dl.direct_line_issues(line(impressions_1d=0, impressions_2d=0), DAY)
    assert two[0]["severity"] == "critical" and "2 days" in two[0]["text"]


def test_never_delivered_since_start():
    r = line(start_date=DAY - timedelta(days=2), lifetime_impressions_delivered=0,
             **{f"impressions_{n}d": 0 for n in range(1, 8)})
    i = dl.direct_line_issues(r, DAY)[0]
    assert i["kind"] == "no_delivery" and i["severity"] == "critical" and "since it started" in i["text"]


def test_no_delivery_skips_goal_met_completed_and_future_lines():
    assert "no_delivery" not in kinds(line(impressions_1d=0, lifetime_impressions_delivered=300_000))
    assert "no_delivery" not in kinds(line(impressions_1d=0, status="Completed"))
    assert "no_delivery" not in kinds(line(impressions_1d=0, start_date=DAY + timedelta(days=1)))


def test_not_live_in_flight_and_starting_soon():
    assert kinds(line(status="Needs creatives")) == ["not_live"]
    i = dl.direct_line_issues(line(status="Needs creatives", start_date=DAY + timedelta(days=2),
                                   lifetime_impressions_delivered=0), DAY)
    assert i[0]["kind"] == "not_live" and "but it starts" in i[0]["text"]
    assert dl.direct_line_issues(line(status="Paused"), DAY)[0]["severity"] == "watch"
    # paused mid-flight with no delivery all week = parked on purpose
    parked = line(status="Paused", **{f"impressions_{n}d": 0 for n in range(1, 8)})
    assert kinds(parked) == []
    # starting next week is not today's problem
    assert kinds(line(status="Needs creatives", start_date=DAY + timedelta(days=7))) == []


def test_behind_pace_bands_and_daily_need():
    red = dl.direct_line_issues(line(pacing_pct=60.0, pace_band="red", impressions_1d=5_000), DAY)[0]
    assert red["kind"] == "behind" and red["severity"] == "critical"
    assert "needs ~9,500/day" in red["text"] and "did 5,000 yesterday" in red["text"]
    assert dl.direct_line_issues(line(pacing_pct=85.0, pace_band="amber"), DAY)[0]["severity"] == "watch"
    # red but delivering more than it needs per day: catching up, so Watch
    up = dl.direct_line_issues(line(pacing_pct=60.0, pace_band="red", impressions_1d=20_000), DAY)[0]
    assert up["severity"] == "watch" and "catching up" in up["text"]


def test_pace_ignores_sponsorship_no_goal_and_first_day():
    assert kinds(line(pacing_pct=50.0, pace_band="red", line_item_type="SPONSORSHIP")) == []
    assert kinds(line(pacing_pct=50.0, pace_band="red", impressions_goal=None)) == []
    assert kinds(line(pacing_pct=50.0, pace_band="red", start_date=DAY)) == []


def test_landing_risk_when_ending_soon():
    r = line(end_date=DAY + timedelta(days=3), lifetime_impressions_delivered=250_000,
             impressions_1d=5_000)
    i = dl.direct_line_issues(r, DAY)
    assert i[0]["kind"] == "behind" and "lands at 88%" in i[0]["text"]


def test_ended_short_and_ahead():
    r = line(end_date=DAY, lifetime_impressions_delivered=270_000, status="Completed")
    assert "ended_short" in kinds(r)
    # a line that just ended is reported once, as ended short, not also as behind pace
    assert kinds(line(end_date=DAY, lifetime_impressions_delivered=150_000, pacing_pct=50.0,
                      pace_band="red")) == ["ended_short"]
    # "lands at 99%" is not worth a line
    assert kinds(line(end_date=DAY + timedelta(days=2), lifetime_impressions_delivered=280_000,
                      impressions_1d=9_000)) == []
    assert "ended_short" not in kinds(line(end_date=DAY, lifetime_impressions_delivered=299_000))
    assert kinds(line(pacing_pct=140.0, pace_band="over")) == ["ahead"]


def test_viewability_drop_beats_band_and_needs_volume():
    drop = line(viewable_imps_1d=5_000, measurable_imps_1d=10_000, view_prior=72.0)
    i = dl.direct_line_issues(drop, DAY)[0]
    assert i["kind"] == "viewability" and "fell to 50%" in i["text"] and "was 72%" in i["text"]
    assert kinds(line(viewable_imps_1d=50, measurable_imps_1d=100, view_prior=72.0)) == []
    low = dl.direct_line_issues(line(viewability=30.0, view_band="red", lifetime_measurable_imps=50_000), DAY)[0]
    assert low["text"] == "Viewability 30% (benchmark 70%)"
    # merely below benchmark is the dashboard's job, not a daily email
    assert kinds(line(viewability=50.0, view_band="red", lifetime_measurable_imps=50_000)) == []
    # interstitials read ~0% in Active View (rendered outside the slot): never graded
    assert kinds(line(viewability=0.0, view_band="red", lifetime_measurable_imps=50_000,
                      ad_format="Interstitial", viewable_imps_1d=0)) == []


def test_ctr_drop_and_band():
    drop = line(clicks_1d=10, impressions_1d=20_000, ctr_prior=0.2)
    assert "CTR fell to 0.05%" in dl.direct_line_issues(drop, DAY)[0]["text"]
    assert kinds(line(clicks_1d=1, impressions_1d=2_000, ctr_prior=0.2)) == []  # too little volume
    assert kinds(line(ctr=0.05, ctr_band="red")) == []  # lifetime CTR: dashboard only


def test_vcr_only_for_video_and_ivt():
    r = line(is_video=True, video_completes_1d=400, video_starts_1d=1_000, vcr_prior=70.0,
             vcr_cell=68.0, vcr_band="green")
    assert kinds(r) == ["vcr"]
    assert kinds(line(video_completes_1d=400, video_starts_1d=1_000, vcr_prior=70.0)) == []
    i = dl.direct_line_issues(line(sivt=4.2, sivt_band="red", ivt_monitored=50_000), DAY)[0]
    assert i["kind"] == "ivt" and i["severity"] == "critical"
    assert kinds(line(sivt=100.0, sivt_band="red", ivt_monitored=12)) == []  # tiny DV sample


def test_issues_come_in_section_order_and_rules_override():
    r = line(sivt=5.0, sivt_band="red", impressions_1d=0, viewable_imps_1d=2_000, view_prior=70.0)
    assert kinds(r) == ["no_delivery", "viewability", "ivt"]
    assert "ahead" not in kinds(line(pacing_pct=140.0, pace_band="over"), ahead_pct=150.0)


# ── the email ───────────────────────────────────────────────────────────
def test_subject_and_rendering():
    import direct_digest as dd
    rows = [line(display_name="Jeep — Gladiator", impressions_1d=0, impressions_2d=0, cpm_rate=20,
                 ad_format="Display", seller_ae="J Gentile"),
            line(line_item_id="2", display_name="Cartier — Holiday", pacing_pct=85.0, pace_band="amber")]
    found = [{"row": r, "issues": dl.direct_line_issues(r, DAY)} for r in rows]
    assert dd.subject(found, DAY) == "Direct campaigns — 2 lines to look at, 1 to act on today (Mon Nov 30)"
    assert dd.subject([], DAY) == "Direct campaigns — ✅ nothing to flag (Mon Nov 30)"
    text = dd.render_text(found, 40, DAY, DAY + timedelta(days=1), "")
    assert "ACT TODAY" in text and "WATCH" in text and text.index("Jeep") < text.index("Cartier")
    assert "No impressions for 2 days" in text
    page = dd.render_html(found, 40, DAY, DAY + timedelta(days=1), "21809957681")
    assert "Act today" in page
    gam = "https://admanager.google.com/21809957681#delivery/line_item/detail/line_item_id=1"
    assert page.count(f'href="{gam}"') == 2  # the name and the "Open in GAM" button
    assert "Open in GAM" in page
    stale = dd.render_text(found, 40, DAY - timedelta(days=1), DAY + timedelta(days=1), "")
    assert "hasn't landed" in stale


@pytest.fixture(scope="module")
def fixture_db(tmp_path_factory):
    from tests.next_fixture import build
    return build(tmp_path_factory.mktemp("dd") / "next.db")


def test_collect_on_production_shaped_db(fixture_db):
    """The digest reads the Campaigns view's own prepared frame end to end."""
    import sqlalchemy as sa

    import direct_digest as dd
    df, cfg = dd.load_lines(sa.create_engine(f"sqlite:///{fixture_db}"))
    assert not df.empty
    day = dd.data_day(df, date.today())
    found, checked = dd.collect(df, day, cfg)
    assert checked >= len(found)
    for f in found:
        assert f["issues"] and all(i["kind"] in dict(dl.DIGEST_KINDS) for i in f["issues"])
    assert dd.render_html(found, checked, day, date.today(), "")
