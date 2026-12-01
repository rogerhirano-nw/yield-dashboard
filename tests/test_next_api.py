"""End-to-end tests of the dashboard API (next/api) on a production-shaped
SQLite database (tests/next_fixture.py). They catch crashes, broken routes and
broken invariants between views — not exact numbers, which the
dashboard_logic tests own."""
from __future__ import annotations

import importlib
import json
import os
import time
from pathlib import Path

import pytest
import sqlalchemy as sa

from tests import next_fixture

TABS = ["site", "dsp", "magnite", "pubmatic", "opensincera"]


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    db = next_fixture.build(tmp_path_factory.mktemp("next") / "next.db")
    old = {k: os.environ.get(k) for k in ("DATABASE_URL", "APPLICATIONINSIGHTS_CONNECTION_STRING")}
    os.environ["DATABASE_URL"] = f"sqlite:///{db}"
    os.environ.pop("APPLICATIONINSIGHTS_CONNECTION_STRING", None)
    from fastapi.testclient import TestClient
    data = importlib.import_module("next.api.data")
    data._store = None
    main = importlib.reload(importlib.import_module("next.api.main"))
    with TestClient(main.app) as c:
        st = data.store()
        for _ in range(240):
            if st.version:
                break
            time.sleep(0.25)
        assert st.version, "data never loaded"
        c.db = db
        yield c
    for k, v in old.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


def test_fixture_matches_prod_schema(client):
    """If prod gains a column the app starts reading, refresh the snapshot
    (python tests/next_fixture.py --refresh-schema) so these tests see it."""
    insp = sa.inspect(sa.create_engine(f"sqlite:///{client.db}"))
    for table, cols in json.loads(next_fixture.SCHEMA.read_text()).items():
        have = {c["name"] for c in insp.get_columns(table)}
        assert {c for c, _ in cols} <= have, table


def test_health(client):
    r = client.get("/api/health")
    assert r.status_code == 200 and r.json()["ok"]


def test_campaigns_shape(client):
    d = client.get("/api/campaigns").json()
    assert d["shown"] == len(d["rows"]) > 0
    assert [k["key"] for k in d["kpis"]] == ["revenue", "pacing", "impressions", "viewability", "attention",
                                             "sivt", "givt", "vcr", "ctr"]
    assert set(d["triage"]) == {"underpacing", "overpacing", "viewability", "ending", "flagged"}


@pytest.mark.parametrize("key", ["underpacing", "overpacing", "viewability", "ending"])
def test_triage_pill_count_matches_its_filter(client, key):
    """A pill's count is exactly the number of lines it filters the table to."""
    n = client.get("/api/campaigns").json()["triage"][key]
    if n:
        assert client.get(f"/api/campaigns?triage={key}").json()["shown"] == n


def test_flagged_is_the_union(client):
    t = client.get("/api/campaigns").json()["triage"]
    parts = [t[k] for k in ("underpacing", "overpacing", "viewability", "ending")]
    assert max(parts) <= t["flagged"] <= sum(parts)


def test_filters_only_narrow(client):
    d = client.get("/api/campaigns").json()
    for seller in d["options"]["seller"][1:4]:
        assert client.get("/api/campaigns", params={"seller": seller}).json()["shown"] <= d["shown"]


def test_campaign_drawer(client):
    li = client.get("/api/campaigns").json()["rows"][0]["line_item_id"]
    assert client.get(f"/api/campaigns/{li}").status_code == 200


def test_pmp_and_deal_drawer(client):
    p = client.get("/api/pmp").json()
    assert p["has_data"] and p["rows"] and len(p["kpis"]) == 8
    r = p["rows"][0]
    assert client.get("/api/pmp/deal", params={"ssp": r["SSP"], "deal": r["Deal"]}).status_code == 200


@pytest.mark.parametrize("tab", TABS)
def test_tabs_render(client, tab):
    d = client.get(f"/api/tab/{tab}").json()
    assert "empty" not in d, d.get("empty")
    assert d.get("tables") or d.get("charts")


@pytest.mark.parametrize("sub", ["deals", "dsp", "site"])
def test_magnite_tab_has_all_three_views(client, sub):
    d = client.get(f"/api/tab/magnite?sub={sub}").json()
    assert d["sub"] == sub and [k for k, _ in d["subtabs"]] == ["deals", "dsp", "site"]
    assert "empty" not in d and (d.get("tables") or d.get("charts")) and "Magnite DV+" in d["note"]


def test_magnite_sub_view_matches_the_old_tab(client):
    old = client.get("/api/tab/dsp").json()
    new = client.get("/api/tab/magnite?sub=dsp").json()
    assert old["metrics"] == new["metrics"] and old["tables"] == new["tables"]


@pytest.mark.parametrize("tab", ["site", "dsp", "magnite", "pubmatic"])
def test_tab_csv(client, tab):
    r = client.get(f"/api/tab/{tab}.csv")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert len(r.text.splitlines()) > 1


def test_cache_replays_identical_body(client):
    a = client.get("/api/campaigns?triage=overpacing")
    b = client.get("/api/campaigns?triage=overpacing")
    assert b.headers.get("x-cache") == "hit" and a.content == b.content


def test_live_routes_are_not_cached(client):
    assert client.get("/api/health").headers.get("x-cache") is None
    assert client.get("/api/settings").headers.get("x-cache") is None


def test_writes_need_the_csrf_header(client):
    assert client.put("/api/settings", json={}).status_code == 403
    assert client.post("/api/reload").status_code == 403
    assert client.post("/api/tools/dispatch/final", json={}).status_code == 403


def test_settings_editor(client):
    s = client.get("/api/settings").json()
    assert any(sec["title"] == "Direct campaigns" for sec in s["sections"])


def test_name_builder(client):
    r = client.post("/api/tools/name", json={}).json()
    assert "name" in r and "problems" in r


def test_unknown_api_route_is_404(client):
    assert client.get("/api/does-not-exist").status_code == 404


def test_deck_library_shows_each_line_once():
    from next.api.tools import _latest_decks
    rows = [
        {"order_id": "1", "line_item_id": "11", "created_at": "2026-11-28T10:00", "status": "ok", "start_date": "2026-11-23"},
        {"order_id": "1", "line_item_id": "12", "created_at": "2026-11-28T10:01", "status": "failed", "start_date": "2026-11-23"},
        {"order_id": "1", "line_item_id": "11,12", "created_at": "2026-11-28T15:00", "status": "ok", "start_date": "2026-11-23"},
        {"order_id": "2", "line_item_id": "21", "created_at": "2026-11-28T09:00", "status": "failed", "start_date": "2026-11-20"},
    ]
    kept = _latest_decks(rows)
    assert [r["line_item_id"] for r in kept] == ["11,12", "21"]


def test_opensincera_acronyms_have_tooltips(client):
    """Every acronym / unit on the OpenSincera publisher view carries hover text."""
    d = client.get("/api/tab/opensincera?sub=pubs").json()
    if d.get("empty") or not d.get("tables"):
        pytest.skip("fixture has no OpenSincera publishers")
    cols = {c["label"]: c.get("help", "") for c in d["tables"][0]["columns"]}
    for label, word in (("A2CR %", "Ads-to-Content"), ("GPIDs", "Global Placement"), ("CPU (s)", "processing unit"),
                        ("Page wt (MB)", "megabytes"), ("ID absorption", "identity")):
        if label in cols:
            assert word in cols[label], label
    for m in d["metrics"]:
        assert m.get("help"), m["label"]


def test_opensincera_user_ids_view(client):
    d = client.get("/api/tab/opensincera?sub=ids").json()
    assert "empty" not in d and d["sub"] == "ids" and "ids" in [k for k, _ in d["subtabs"]]
    assert d.get("tables") or d.get("charts")
    assert "UID = user ID" in d["note"]


@pytest.mark.parametrize("sub", ["stack", "ids", "device", "pubs"])
def test_opensincera_competitor_views(client, sub):
    d = client.get(f"/api/tab/opensincera?sub={sub}").json()
    assert "empty" not in d and d["sub"] == sub
    assert d.get("tables") or d.get("charts")
    assert any(f["key"] == "set" for f in d["filters"])          # peer-set picker
    both = client.get(f"/api/tab/opensincera?sub={sub}&f.set=Our+peer+list&f.set=OpenSincera+similar").json()
    assert "empty" not in both


def test_user_ids_reads_the_weekly_audit(client, monkeypatch):
    """No audit table in the fixture → the dated snapshot; the banner says how many modules."""
    d = client.get("/api/tab/opensincera?sub=ids").json()
    assert any("OpenSincera vs reality" in a["text"] for a in d["alerts"])
