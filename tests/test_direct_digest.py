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


def by_kind(r, **kw):
    return {i["kind"]: i for i in dl.direct_line_issues(r, DAY, kw or None)}


def test_healthy_line_has_no_issues():
    assert dl.direct_line_issues(line(), DAY) == []


def test_zero_run_and_recent_rate():
    r = line(impressions_1d=0, impressions_2d=0, impressions_3d=None, impressions_4d=500)
    assert dl.zero_delivery_run(r, DAY) == 3
    assert dl.zero_delivery_run(r, DAY, start=DAY - timedelta(days=1)) == 2
    assert dl.recent_daily_rate(line(impressions_1d=3_000, impressions_2d=6_000, impressions_3d=9_000), DAY) == 6_000
    assert dl.recent_daily_rate(line(), DAY, start=DAY) == 10_000  # first day: just that day


# ── Fix in GAM today ────────────────────────────────────────────────────
def test_no_delivery_severity_and_section():
    one = by_kind(line(impressions_1d=0))["no_delivery"]
    assert one["severity"] == "watch" and one["section"] == "fix"
    assert by_kind(line(impressions_1d=0, impressions_2d=0))["no_delivery"]["severity"] == "critical"
    never = line(start_date=DAY - timedelta(days=2), lifetime_impressions_delivered=0,
                 **{f"impressions_{n}d": 0 for n in range(1, 8)})
    assert "since it started" in by_kind(never)["no_delivery"]["text"]
    assert "no_delivery" not in by_kind(line(impressions_1d=0, lifetime_impressions_delivered=300_000))


def test_not_live_rules():
    assert by_kind(line(status="Needs creatives"))["not_live"]["severity"] == "critical"
    # paused mid-flight = watch; paused and starting tomorrow = act today
    assert by_kind(line(status="Paused"))["not_live"]["severity"] == "watch"
    start_tmrw = line(status="Paused", start_date=DAY + timedelta(days=1), lifetime_impressions_delivered=0)
    assert by_kind(start_tmrw)["not_live"]["severity"] == "critical"
    # paused all week = parked on purpose
    assert by_kind(line(status="Paused", **{f"impressions_{n}d": 0 for n in range(1, 8)})) == {}


def test_lines_that_ended_on_the_data_day_are_never_listed():
    ended = line(end_date=DAY, pacing_pct=50.0, pace_band="red", impressions_1d=0,
                 viewable_imps_1d=2_000, view_prior=70.0, sivt=9.0, sivt_band="red")
    assert dl.direct_line_issues(ended, DAY) == []


# ── Won't deliver as planned ────────────────────────────────────────────
def test_pace_uses_the_three_day_average():
    slow = by_kind(line(pacing_pct=60.0, pace_band="red", impressions_1d=4_000, impressions_2d=5_000,
                        impressions_3d=6_000, cpm_rate=20.0))["behind"]
    assert slow["severity"] == "critical" and slow["section"] == "goal"
    assert "needs 9.5k/day, averaging 5.0k" in slow["detail"]
    assert slow["usd"] == pytest.approx((190_000 - 5_000 * 20) * 20 / 1000)
    # one big day doesn't count as catching up; three good days do
    spike = line(pacing_pct=60.0, pace_band="red", impressions_1d=30_000, impressions_2d=0, impressions_3d=0)
    assert by_kind(spike)["behind"]["severity"] == "watch"  # 10k avg ≥ 9.5k need
    blip = line(pacing_pct=60.0, pace_band="red", impressions_1d=12_000, impressions_2d=2_000, impressions_3d=2_000)
    assert by_kind(blip)["behind"]["severity"] == "critical"


def test_pace_ignores_sponsorship_no_goal_and_first_day():
    assert by_kind(line(pacing_pct=50.0, pace_band="red", line_item_type="SPONSORSHIP")) == {}
    assert by_kind(line(pacing_pct=50.0, pace_band="red", impressions_goal=None)) == {}
    assert by_kind(line(pacing_pct=50.0, pace_band="red", start_date=DAY)) == {}


def test_runs_out_early_by_arithmetic_not_by_pace_pct():
    # 200k left at 25k/day = 8 days, flight has 20 left -> reaches goal 12 days early
    fast = line(lifetime_impressions_delivered=100_000, pacing_pct=140.0, pace_band="over",
                **{f"impressions_{n}d": 25_000 for n in range(1, 8)})
    i = by_kind(fast)["runout"]
    assert i["section"] == "goal" and i["value"] == "Dec 8" and "12 days before" in i["text"]
    # GAM paces Evenly / Frontloaded lines itself: never "runs out early"
    for rate in ("FRONTLOADED", "EVENLY"):
        assert "runout" not in by_kind(dict(fast, gam={"delivery_rate": rate}))


def test_asap_setting_is_a_fix_unless_notes_say_so():
    asap = by_kind(line(gam={"delivery_rate": "AS_FAST_AS_POSSIBLE"}))["asap"]
    assert asap["section"] == "fix" and asap["severity"] == "critical"
    assert by_kind(line(gam={"delivery_rate": "AS_FAST_AS_POSSIBLE", "notes": "ASAP per IO"})) == {}
    upcoming = line(start_date=DAY + timedelta(days=4), lifetime_impressions_delivered=0,
                    gam={"delivery_rate": "AS_FAST_AS_POSSIBLE"})
    assert by_kind(upcoming)["asap"]["section"] == "upcoming"


def gam(placeholders=((300, 250), (728, 90)), licas=(("ACTIVE", (300, 250)), ("ACTIVE", (728, 90))),
        forecast=None, **kw):
    g = {"placeholders": [{"w": w, "h": h, "size_type": "PIXEL"} for w, h in placeholders],
         "licas": [{"status": st, "sizes": [sz]} for st, sz in licas],
         "video": False, "skip_inventory_check": False, "forecast": forecast, "delivery_rate": "EVENLY"}
    g.update(kw)
    return g


def test_forecast_thresholds_and_confirmation():
    f = lambda pred, **kw: by_kind(line(cpm_rate=10.0, gam=gam(forecast={"predicted": pred, "delivered": 110_000}),
                                        **kw)).get("overbooked")
    assert f(170_000) is None                                        # 93%: fine mid-flight
    late = f(170_000, end_date=DAY + timedelta(days=8))              # ...but not in the last 10 days
    assert late["value"] == "93%" and late["confirm"]
    low = f(100_000)                                                 # 70%
    assert low["severity"] == "critical" and low["usd"] == pytest.approx(900)
    assert by_kind(line(line_item_type="SPONSORSHIP", gam=gam(forecast={"predicted": 0, "delivered": 0}))) == {}


def test_creative_gaps():
    g = dl.creative_gaps([{"w": 300, "h": 250}, {"w": 728, "h": 90}, {"w": 1, "h": 1}],
                         [{"status": "ACTIVE", "sizes": [(300, 250)]}, {"status": "INACTIVE", "sizes": [(728, 90)]}])
    assert g == {"active": 1, "inactive": 1, "missing": ["728x90"]}


def test_missing_creatives():
    assert by_kind(line(gam=gam())) == {}
    some = by_kind(line(gam=gam(licas=[("ACTIVE", (300, 250))])))["creatives"]
    assert some["severity"] == "watch" and "728x90" in some["text"] and some["section"] == "fix"
    tmrw = line(start_date=DAY + timedelta(days=1), lifetime_impressions_delivered=0,
                gam=gam(licas=[("INACTIVE", (300, 250))]))
    assert by_kind(tmrw)["creatives"]["severity"] == "critical"
    later = line(start_date=DAY + timedelta(days=5), lifetime_impressions_delivered=0, gam=gam(licas=[]))
    i = by_kind(later)["creatives"]
    assert i["severity"] == "watch" and i["section"] == "upcoming"
    assert list(by_kind(line(status="Needs creatives", gam=gam(licas=[])))) == ["not_live"]


# ── Quality drops ───────────────────────────────────────────────────────
def test_quality_rules():
    drop = by_kind(line(viewable_imps_1d=5_000, measurable_imps_1d=10_000, view_prior=72.0))["viewability"]
    assert drop["section"] == "quality" and drop["value"] == "50%"
    assert by_kind(line(viewability=50.0, view_band="red", lifetime_measurable_imps=50_000)) == {}
    assert by_kind(line(viewability=0.0, view_band="red", lifetime_measurable_imps=50_000,
                        ad_format="Interstitial", viewable_imps_1d=0)) == {}
    assert "ctr" in by_kind(line(clicks_1d=10, impressions_1d=20_000, ctr_prior=0.2))
    assert by_kind(line(ctr=0.05, ctr_band="red")) == {}
    assert by_kind(line(sivt=4.2, sivt_band="red", ivt_monitored=50_000))["ivt"]["severity"] == "watch"
    assert by_kind(line(sivt=12.0, sivt_band="red", ivt_monitored=50_000))["ivt"]["severity"] == "critical"
    assert by_kind(line(sivt=100.0, sivt_band="red", ivt_monitored=12)) == {}


# ── Rows, memory, escalation, changes ───────────────────────────────────
def found_for(*rows):
    return [{"row": r, "issues": dl.direct_line_issues(r, DAY)} for r in rows]


def test_rows_merge_issues_per_section():
    r = line(status="Paused", start_date=DAY + timedelta(days=1), lifetime_impressions_delivered=0,
             gam=gam(licas=[]))
    dg = dl.digest_rows(found_for(r), {})
    (key, _, _, rows), = dg["sections"]
    assert key == "fix" and len(rows) == 1
    assert [i["kind"] for i in rows[0]["issues"]] == ["not_live", "creatives"]
    assert dg["first_run"] and dg["new"] == 1


def test_streaks_fixed_and_escalation():
    watch = line(line_item_id="2", viewable_imps_1d=5_000, view_prior=72.0)  # a Watch item
    days = [DAY - timedelta(days=n) for n in range(1, 5)]
    hist = {d: {("2", "viewability"), ("9", "no_delivery")} for d in days}
    dg = dl.digest_rows(found_for(watch), hist, live_ids={"2", "9"})
    row = dg["sections"][0][3][0]
    assert row["streak"] == 5 and row["severity"] == "critical" and row["escalated"]
    assert dg["open"] == 1 and dg["new"] == 0 and dg["fixed"] == ["9"]
    # a line that simply ended isn't "fixed"
    assert dl.digest_rows(found_for(watch), hist, live_ids={"2"})["fixed"] == []
    assert dl.issue_streaks({("2", "ctr")}, hist) == {("2", "ctr"): 1}


def test_forecast_needs_two_runs_in_a_row():
    r = line(cpm_rate=10.0, gam=gam(forecast={"predicted": 100_000, "delivered": 110_000}))
    assert dl.digest_rows(found_for(r), {})["sections"] == []
    dg = dl.digest_rows(found_for(r), {DAY - timedelta(days=1): {("1", "overbooked")}})
    assert dg["sections"][0][0] == "goal"


def test_snapshot_changes_report_everything():
    a = dl.gam_snapshot(gam(licas=[], status="PAUSED", end="2026-12-15", goal=1_380_000, targeting_hash="x",
                            modified="2026-11-29 10:00"))
    b = dl.gam_snapshot(gam(status="DELIVERING", end="2026-12-31", goal=1_200_000, targeting_hash="y",
                            modified="2026-11-30 09:00"))
    ch = dl.snapshot_changes(a, b)
    assert "status Paused → Delivering" in ch and "end date Dec 15 → Dec 31" in ch
    assert "goal 1.38M → 1.20M" in ch and "active creatives 0 → 2" in ch and "targeting edited" in ch
    assert dl.snapshot_changes(a, a) == [] and dl.snapshot_changes(None, b) == []
    touched = dict(a, modified="2026-11-30 11:00")
    assert dl.snapshot_changes(a, touched) == [dl.UNTRACKED_EDIT]
    dg = dl.digest_rows(found_for(line(status="Needs creatives")), {}, changes={"1": ["goal 1M → 2M"]})
    assert dg["sections"][0][3][0]["changes"] == ["goal 1M → 2M"]


def test_account_manager_mapping():
    assert dl.account_manager_for("Ivy Lee", {"ILee": "Ivy Lee"}, {"ILee": "Jane"}) == "Jane"
    assert dl.account_manager_for("Ivy Lee", {"ILee": "Ivy Lee"}, {}) is None
    assert dl.account_manager_for(float("nan"), {}, {}) is None


# ── the email ───────────────────────────────────────────────────────────
def test_subject_and_rendering():
    import direct_digest as dd
    rows = [line(display_name="Jeep — Gladiator", impressions_1d=0, impressions_2d=0, cpm_rate=20,
                 ad_format="Display", seller_ae="J Gentile"),
            line(line_item_id="2", display_name="Cartier — Holiday", pacing_pct=60.0, pace_band="red",
                 impressions_1d=1_000, impressions_2d=1_000, impressions_3d=1_000, cpm_rate=0.0)]
    hist = {DAY - timedelta(days=1): {("2", "behind"), ("3", "no_delivery")}}
    dg = dl.digest_rows(found_for(*rows), hist, live_ids={"1", "2", "3"},
                        changes={"2": [dl.describe_change(["end date Dec 15 → Dec 31"], None)]})
    dg["fixed_changes"] = {"3": ["status PAUSED → DELIVERING"]}
    assert dd.subject(dg, DAY) == "🚨 Action needed: 1 to fix in GAM, 1 new, 1 still open · Direct check Mon Nov 30"
    lookup = {"3": line(line_item_id="3", display_name="Bayer — Prostate")}
    cfg = {"ae_names": {"JGentile": "J Gentile"}, "account_managers": {"JGentile": "Alex"}}
    text = dd.render_text(dg, 40, DAY, DAY + timedelta(days=1), "", cfg, lookup)
    assert "FIX IN GAM TODAY (1)" in text and "WON'T DELIVER AS PLANNED (1)" in text
    assert "[Act today · New] Jeep — Gladiator" in text and "AM Alex" in text
    assert "Day 2, still open" in text and "(no charge)" in text
    assert "Edited in GAM since the last email: end date Dec 15 → Dec 31." in text
    assert "FIXED SINCE LAST RUN (1)" in text and "Bayer — Prostate — status PAUSED → DELIVERING" in text
    page = dd.render_html(dg, 40, DAY, DAY + timedelta(days=1), "21809957681", cfg, lookup)
    gam_url = "https://admanager.google.com/21809957681#delivery/line_item/detail/line_item_id=1"
    assert page.count(f'href="{gam_url}"') == 1 and "GAM &rarr;" in page
    assert page.isascii()  # Outlook: every symbol as an entity
    empty = dl.digest_rows([], {})
    assert dd.subject(empty, DAY) == "✅ Direct check: all clear · Mon Nov 30"
    stale = dd.render_text(dg, 40, DAY - timedelta(days=1), DAY + timedelta(days=1), "", cfg, lookup)
    assert "hasn't landed" in stale


@pytest.fixture(scope="module")
def fixture_db(tmp_path_factory):
    from tests.next_fixture import build
    return build(tmp_path_factory.mktemp("dd") / "next.db")


def test_end_to_end_on_production_shaped_db(fixture_db):
    """Load → rules → rows → email, plus the memory round trip."""
    import sqlalchemy as sa

    import direct_digest as dd
    eng = sa.create_engine(f"sqlite:///{fixture_db}")
    df, cfg = dd.load_lines(eng)
    assert not df.empty
    day = dd.data_day(df, date.today())
    found, checked = dd.collect(df, day, cfg)
    assert checked >= len(found)
    dd.save_memory(eng, day - timedelta(days=1), found, {"1": {"status": "PAUSED"}})
    hist, snaps = dd.load_memory(eng, day)
    assert snaps == {"1": {"status": "PAUSED"}} and (not found or hist)
    dg = dl.digest_rows(found, hist)
    assert dd.render_html(dg, checked, day, date.today(), "", cfg, {}).isascii()


def test_describe_change_names_who_and_when():
    from zoneinfo import ZoneInfo
    ev = [{"when": "2026-11-30T21:12:00Z", "who": "Jen K", "op": "UPDATE"},
          {"when": "2026-11-30T15:00:00Z", "who": "Ivy Lee", "op": "UPDATE"}]
    txt = dl.describe_change(["end date Dec 15 → Dec 31"], ev, ZoneInfo("America/New_York"))
    assert txt == "Ivy Lee and Jen K edited this line in GAM on Mon at 4:12 PM (2 edits): end date Dec 15 → Dec 31."
    assert dl.describe_change([], ev[:1], ZoneInfo("America/New_York")) == \
        "Jen K edited this line in GAM on Mon at 4:12 PM. Dates, goal, creatives and targeting are unchanged."
    assert dl.describe_change(["goal 1M → 2M"], None) == "Edited in GAM since the last email: goal 1M → 2M."
    assert dl.describe_change([], None) is None
    team = [{"when": "2026-12-02T19:10:00Z", "who": f"Newsweek - AdOps - {n}"} for n in ("Kael Rabelo", "Gloria Lopez")]
    assert dl.describe_change([dl.UNTRACKED_EDIT], team * 2 + team[:1], ZoneInfo("America/New_York")) == \
        "Kael Rabelo and Gloria Lopez edited this line in GAM on Wed at 2:10 PM (5 edits). " \
        "Dates, goal, creatives and targeting are unchanged."


# ── DV pre-bid targeting: ids ≠ 1 for IVT, vlp for viewability ──────────
IDS, ONE, ZERO, VLP = 14480863, 449117724389, 449117724383, 14515947
VLP_NAMES = {"70": "7", "80": "8", "90": "9", "100": "10"}


def leaf(key, op, *vals):
    return {"key": key, "op": op, "vals": list(vals)}


def test_ids_excluded_needs_every_branch():
    one = {"logic": "OR", "children": [{"logic": "AND", "children": [leaf(IDS, "IS_NOT", ONE), leaf(1, "IS", 5)]}]}
    assert dl.ids_excluded(one, IDS, ONE, ZERO)
    two = {"logic": "OR", "children": [one["children"][0], {"logic": "AND", "children": [leaf(1, "IS", 6)]}]}
    assert not dl.ids_excluded(two, IDS, ONE, ZERO)          # the second branch serves IVT
    assert dl.ids_excluded({"logic": "AND", "children": [leaf(IDS, "IS", ZERO)]}, IDS, ONE, ZERO)
    assert not dl.ids_excluded(None, IDS, ONE, ZERO)


def test_vlp_floor():
    t = {"logic": "OR", "children": [{"logic": "AND", "children": [leaf(VLP, "IS", "80", "90", "100")]},
                                     {"logic": "AND", "children": [leaf(VLP, "IS", "70", "80")]}]}
    assert dl.vlp_floor(t, VLP, VLP_NAMES) == 7
    t["children"].append({"logic": "AND", "children": [leaf(1, "IS", 5)]})
    assert dl.vlp_floor(t, VLP, VLP_NAMES) is None
    assert dl.vlp_floor(None, VLP, VLP_NAMES) is None


def test_ivt_without_ids_targeting_is_a_gam_fix():
    sivt = dict(sivt=4.2, sivt_band="red", ivt_monitored=50_000)
    off = by_kind(line(**sivt, gam={"delivery_rate": "EVENLY", "ivt_avoidance": False, "vlp_floor": None}))["ivt"]
    assert off["section"] == "fix" and off["severity"] == "critical" and "ids ≠ 1" in off["detail"]
    on = by_kind(line(**sivt, gam={"delivery_rate": "EVENLY", "ivt_avoidance": True, "vlp_floor": None}))["ivt"]
    assert on["section"] == "quality" and on["severity"] == "watch" and "already on" in on["detail"]
    # ids doesn't apply to Apple News: no GAM fix, no "already on" note
    an = by_kind(line(**sivt, ad_format="Apple News",
                      gam={"delivery_rate": "EVENLY", "ivt_avoidance": False, "vlp_floor": None}))["ivt"]
    assert an["section"] == "quality" and "ids" not in an["detail"]
    nl = by_kind(line(**sivt, line_item_name="Newsweek_Direct_Health_Zoetis_Sponsored-Content-Newsletter_US_Multi",
                      gam={"delivery_rate": "EVENLY", "ivt_avoidance": False, "vlp_floor": None}))["ivt"]
    assert nl["section"] == "quality" and "ids" not in nl["detail"]
    assert "viewability" not in by_kind(line(line_item_name="X_Newsletter_Y", viewable_imps_1d=0, view_prior=70.0))
    unread = by_kind(line(**sivt))["ivt"]
    assert unread["section"] == "quality" and "couldn't read" in unread["detail"]


def test_every_dv_line_needs_ids_targeting():
    g = {"delivery_rate": "EVENLY", "ivt_avoidance": False, "vlp_floor": None}
    i = by_kind(line(gam=g))["dv_ids"]
    assert i["section"] == "fix" and i["severity"] == "critical"
    assert by_kind(line(gam=dict(g, ivt_avoidance=True))) == {}
    assert by_kind(line(ad_format="Apple News", gam=g)) == {}
    assert by_kind(line(line_item_name="X_Newsletter_Y", gam=g)) == {}
    for name in ("Cognizant-Discovery-2026-AppleNews_US_Display", "Genpact-Apple-News_US_Display",
                 "Zoetis_US_AppleNews_Multi", "Foo_Apple_News_Bar"):
        assert by_kind(line(line_item_name=name, ad_format="Display", gam=g)) == {}, name
    assert by_kind(line()) == {}  # GAM not read: say nothing
    up = by_kind(line(start_date=DAY + timedelta(days=4), lifetime_impressions_delivered=0, gam=g))["dv_ids"]
    assert up["section"] == "upcoming"
    # already flagged for SIVT: the IVT row says it, not a second row
    both = by_kind(line(sivt=4.2, sivt_band="red", ivt_monitored=50_000, gam=g))
    assert "dv_ids" not in both and both["ivt"]["section"] == "fix"


def test_low_viewability_checks_vlp():
    drop = dict(viewable_imps_1d=5_000, measurable_imps_1d=10_000, view_prior=72.0)
    no_vlp = by_kind(line(**drop, gam={"delivery_rate": "EVENLY", "ivt_avoidance": True, "vlp_floor": None}))
    assert no_vlp["viewability"]["section"] == "fix" and "no DV viewability targeting" in no_vlp["viewability"]["detail"]
    with_vlp = by_kind(line(**drop, gam={"delivery_rate": "EVENLY", "ivt_avoidance": True, "vlp_floor": 7}))
    assert with_vlp["viewability"]["section"] == "quality" and "vlp ≥ 7" in with_vlp["viewability"]["detail"]


def test_dv_targeting_changes_are_tracked():
    a = dl.gam_snapshot(gam(ivt_avoidance=False, vlp_floor=None))
    b = dl.gam_snapshot(gam(ivt_avoidance=True, vlp_floor=7))
    ch = dl.snapshot_changes(a, b)
    assert "DV IVT avoidance turned on" in ch and "DV viewability targeting added (vlp ≥ 7)" in ch


# ── paid social (Meta + LinkedIn) ────────────────────────────────────────
SOCIAL_NAME = "Newsweek_Direct_Health_NA_NA_NA_NA_Zoetis_Zoetis-2026-Sponsored-Content-Campaign_US_Multi_IO1124-3_Team-USA_BKaretny"


def social(**kw):
    """A 30-day, $300 Meta campaign on day 11 of its flight."""
    c = {"platform": "meta", "campaign_id": "120", "name": SOCIAL_NAME, "status": "ACTIVE",
         "start_date": DAY - timedelta(days=10), "end_date": DAY + timedelta(days=19), "budget": 300}
    c.update(kw)
    return c


def spend(per_day, days=11):
    return [{"date": DAY - timedelta(days=k), "spend": per_day} for k in range(days)]


def soc_kinds(c, daily, **rules):
    return {i["kind"]: i for i in dl.social_campaign_issues(c, daily, DAY, rules or None)}


def test_social_on_pace_is_quiet():
    assert soc_kinds(social(), spend(10)) == {}


def test_social_behind_watch_and_act_today():
    watch = soc_kinds(social(), spend(8.5))["behind"]           # 85% of even pace
    assert watch["severity"] == "watch" and watch["value"] == "85%"
    act = soc_kinds(social(), spend(5))["behind"]               # 50%
    assert act["severity"] == "critical" and "needs $" in act["text"]


def test_social_catching_up_stays_watch():
    daily = spend(2, 11)
    for k in range(3):
        daily[k] = {"date": DAY - timedelta(days=k), "spend": 20}  # last 3 days beat the need
    i = soc_kinds(social(), daily)["behind"]
    assert i["severity"] == "watch" and "catching up" in i["text"]


def test_social_no_spend_yesterday_is_act_today():
    daily = spend(10)
    daily[0]["spend"] = 0
    assert soc_kinds(social(), daily)["no_spend"]["severity"] == "critical"


def test_social_paused_mid_flight_and_completed_on_budget():
    p = soc_kinds(social(status="PAUSED"), spend(5))
    assert set(p) == {"paused"} and "unspent" in p["paused"]["text"]
    assert soc_kinds(social(status="COMPLETED"), spend(30, 10)) == {}


def test_social_scope_and_flight():
    assert soc_kinds(social(name="EnterpriseAI_Boost_11.05.26"), spend(0)) == {}   # not a Direct campaign
    assert soc_kinds(social(end_date=DAY), spend(0)) == {}                          # ended on the data day
    assert soc_kinds(social(start_date=DAY), []) == {}                              # day one: no verdict
    assert set(soc_kinds(social(budget=None), spend(0.0))) == {"no_spend"}          # no budget: no pace


def test_social_names_and_io():
    assert dl.social_display_name(SOCIAL_NAME) == "Zoetis — 2026 Sponsored Content Campaign"
    assert dl.social_io(SOCIAL_NAME) == "IO1124-3"
    assert dl.social_io("x_US_Social_IO1170_3_Team-USA_BKaretny") == "IO1170-3"
    assert dl.social_io("x_Display_SO01149_Team") == "SO01149"


def _social_db(tmp_path, report_dates):
    import sqlalchemy as sa
    eng = sa.create_engine(f"sqlite:///{tmp_path / 's.db'}")
    with eng.begin() as c:
        c.execute(sa.text("CREATE TABLE social_feed_status (platform text, report_date date)"))
        c.execute(sa.text("CREATE TABLE social_campaigns (platform text, campaign_id text, name text, status text,"
                          " start_date date, end_date date, budget numeric, budget_kind text)"))
        c.execute(sa.text("CREATE TABLE social_campaign_daily (platform text, campaign_id text, date date,"
                          " impressions int, clicks int, spend numeric)"))
        for p, rd in report_dates.items():
            c.execute(sa.text("INSERT INTO social_feed_status VALUES (:p, :rd)"), {"p": p, "rd": rd})
        for p, cid, per_day in (("meta", "120", 5), ("linkedin", "900", 5), ("meta", "121", 10)):
            c.execute(sa.text("INSERT INTO social_campaigns VALUES (:p, :cid, :n, 'ACTIVE', :s, :e, 300, 'lifetime')"),
                      {"p": p, "cid": cid, "n": SOCIAL_NAME, "s": DAY - timedelta(days=10),
                       "e": DAY + timedelta(days=19)})
            for k in range(11):
                c.execute(sa.text("INSERT INTO social_campaign_daily VALUES (:p, :cid, :d, 100, 1, :sp)"),
                          {"p": p, "cid": cid, "d": DAY - timedelta(days=k), "sp": per_day})
    return eng


def test_load_social_grades_fresh_platforms_only(tmp_path):
    import direct_digest as dd
    s = dd.load_social(_social_db(tmp_path, {"meta": DAY, "linkedin": DAY - timedelta(days=2)}), DAY)
    assert [f["row"]["campaign_id"] for f in s["found"]] == ["120"]   # 121 on pace; LinkedIn stale
    assert s["checked"] == 2 and s["found"][0]["severity"] == "critical"
    assert len(s["notes"]) == 1 and s["notes"][0].startswith("LinkedIn data only reaches Sat Nov 28")


def test_load_social_without_tables_is_none(tmp_path):
    import sqlalchemy as sa
    import direct_digest as dd
    assert dd.load_social(sa.create_engine(f"sqlite:///{tmp_path / 'e.db'}"), DAY) is None


def test_social_section_rendering(tmp_path):
    import direct_digest as dd
    s = dd.load_social(_social_db(tmp_path, {"meta": DAY, "linkedin": DAY - timedelta(days=2)}), DAY)
    empty = dl.digest_rows([], {})
    assert dd.subject(empty, DAY, s) == "⚠️ Please review: 1 social behind · Direct check Mon Nov 30"
    text = dd.render_text(empty, 0, DAY, DAY + timedelta(days=1), "", {}, {}, (), s)
    assert "SOCIAL CAMPAIGNS (1 of 2 behind or off)" in text
    assert "[Act today] Zoetis — 2026 Sponsored Content Campaign" in text
    assert "Meta · IO1124-3 · BKaretny · budget $300" in text
    assert "! LinkedIn data only reaches" in text
    page = dd.render_html(empty, 0, DAY, DAY + timedelta(days=1), "", {}, {}, (), s)
    assert page.isascii() and "Social campaigns" in page and "Behind pace" in page
    assert "Nothing to flag" not in page
    # no social tables: the email is exactly as before
    assert dd.subject(empty, DAY, None) == "✅ Direct check: all clear · Mon Nov 30"
