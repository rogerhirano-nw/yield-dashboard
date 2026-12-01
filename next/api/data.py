"""In-memory copy of the cache tables, kept fresh in the background.

The whole cache DB is ~70 MB, and data only changes when a refresh writes
(~20 times a day). So instead of querying per request (the Streamlit app's
~30 serial reads, ~20 s cold), the API holds each table as a DataFrame and a
background thread checks Postgres' per-table write counters every
``POLL_SECONDS``; only tables that changed are re-read, in parallel. A request
never waits on the database except on the very first boot.

Anything derived from the tables (``derived()``) is memoized per data version,
so each view's heavy prep runs once per refresh, not once per click.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

import pandas as pd
import sqlalchemy as sa

log = logging.getLogger("next.data")
POLL_SECONDS = int(os.environ.get("DATA_POLL_SECONDS", "60"))

# Tables the views read. Column projections keep the big DV tables small.
TABLES: dict[str, str | None] = {
    "gam_campaigns": None,
    "gam_pmp_deals": None,
    "gam_deal_bid_daily": None,
    "gam_pa_metadata": None,
    "magnite_deal_daily": None,
    "magnite_site_daily": None,
    "magnite_dsp_daily": None,
    "magnite_deal_demand": None,
    "pubmatic_deals": None,
    "pmp_last_bid_date": None,
    "ttd_chumba": None,
    "dv_attention": "line_item_id, line_item_name, order_name, attention_index, date",
    "dv_ivt": "line_item_id, line_item_name, order_name, date, traffic_validity, monitored_ads",
    "opensincera_ecosystem": None,
    "opensincera_publishers": None,
    "opensincera_adsystems": None,
    "opensincera_modules": None,
    "dashboard_settings": None,
    "newsweek_uid_audit": None,   # weekly user-ID audit (scripts/uid_audit.py)
}


# Connections this app holds open; table reads run this many at a time.
DB_POOL = int(os.environ.get("DB_POOL_SIZE", "4"))


def _url() -> str:
    url = os.environ.get("DATABASE_URL", "")
    if not url:
        raise RuntimeError("DATABASE_URL is not set")
    return url


class Snapshot:
    """One complete, immutable set of tables + everything prepared from them.
    Requests read the published snapshot; a refresh builds the next one off
    to the side and swaps it in only when it's fully prepared."""

    def __init__(self, engine, frames: dict[str, pd.DataFrame], version: int):
        self.engine = engine
        self.frames = frames
        self.version = version
        self._derived: dict[str, object] = {}
        self.responses: dict[str, tuple[int, bytes, str]] = {}  # main.py response cache, per snapshot
        self._locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()

    def get(self, table: str) -> pd.DataFrame:
        return self.frames.get(table, pd.DataFrame())

    def derived(self, key: str, build: Callable[["Snapshot"], object]):
        """``build(self)`` once per snapshot. Concurrent callers of the same key
        wait for the first one instead of computing it again."""
        if key in self._derived:
            return self._derived[key]
        with self._guard:
            lock = self._locks.setdefault(key, threading.Lock())
        with lock:
            if key not in self._derived:
                self._derived[key] = build(self)
        return self._derived[key]


class Store:
    def __init__(self) -> None:
        # The DB is a Burstable B1ms: max_connections 50, a few reserved by Azure,
        # shared by prod + staging (each doubled for a minute during a deploy)
        # and the sweep jobs. Peak was 44 on 2026-11-28. Keep each app small.
        self.engine = sa.create_engine(_url(), pool_size=DB_POOL, max_overflow=1, pool_pre_ping=True,
                                       pool_recycle=300)
        self.snap = Snapshot(self.engine, {}, 0)
        self.marks: dict[str, int] = {}
        self.loaded_at: float | None = None
        self.warm_seconds: float | None = None
        self.last_check: float | None = None  # last successful poll of Postgres
        self._refresh_lock = threading.Lock()  # background loop vs /api/reload
        self._ready = threading.Event()
        self.warmers: list[Callable[["Snapshot"], object]] = []
        self.on_publish: list[Callable[[], object]] = []  # run in a thread after each swap

    @property
    def frames(self) -> dict[str, pd.DataFrame]:
        return self.snap.frames

    @property
    def version(self) -> int:
        return self.snap.version

    # ── loading ──
    def _marks(self) -> dict[str, int]:
        if self.engine.dialect.name != "postgresql":  # SQLite (tests, local demo): load once
            return {t: 0 for t in TABLES}
        q = sa.text("SELECT relname, n_tup_ins + n_tup_upd + n_tup_del AS w "
                    "FROM pg_stat_user_tables WHERE schemaname = 'public'")
        with self.engine.connect() as c:
            return {r.relname: int(r.w) for r in c.execute(q)}

    def _read(self, table: str) -> pd.DataFrame:
        cols = TABLES.get(table) or "*"
        with self.engine.connect() as c:
            try:
                return pd.read_sql(sa.text(f'SELECT {cols} FROM "{table}"'), c)
            except Exception:  # noqa: BLE001 — projection drifted, or table missing
                c.rollback()
                try:
                    return pd.read_sql(sa.text(f'SELECT * FROM "{table}"'), c)
                except Exception:  # noqa: BLE001
                    log.warning("table %s unavailable", table)
                    return pd.DataFrame()

    def refresh(self, force: bool = False) -> list[str]:
        with self._refresh_lock:
            return self._refresh(force)

    def _refresh(self, force: bool) -> list[str]:
        marks = self._marks()
        self.last_check = time.time()
        cur = self.snap
        stale = [t for t in TABLES if force or t not in cur.frames
                 or marks.get(t, -1) != self.marks.get(t, -2)]
        if not stale:
            return []
        t0 = time.time()
        with ThreadPoolExecutor(max_workers=DB_POOL) as ex:
            got = dict(zip(stale, ex.map(self._read, stale)))
        nxt = Snapshot(self.engine, {**cur.frames, **got}, cur.version + 1)
        log.info("reloaded %d table(s) in %.1fs: %s", len(stale), time.time() - t0, ", ".join(stale))
        # Prepare every view on the new snapshot while requests keep using the
        # published one; nothing is half-built when it goes live.
        for w in self.warmers:
            tw = time.time()
            try:
                w(nxt)
            except Exception:  # noqa: BLE001
                log.exception("warmer %s failed", getattr(w, "__name__", w))
            log.info("  warmer %s: %.1fs", getattr(w, "__module__", "") + "." + getattr(w, "__name__", "?"), time.time() - tw)
        self.snap = nxt  # atomic swap
        self.marks.update({t: marks.get(t, -1) for t in stale})
        self.loaded_at = time.time()
        self.warm_seconds = round(time.time() - t0, 1)
        log.info("published version %d, warm in %.1fs", nxt.version, self.warm_seconds)
        self._ready.set()
        for f in self.on_publish:
            threading.Thread(target=f, daemon=True, name="on-publish").start()
        return stale

    def start(self) -> None:
        def loop():
            while True:
                try:
                    self.refresh()
                except Exception:  # noqa: BLE001
                    log.exception("refresh failed")
                time.sleep(POLL_SECONDS)
        threading.Thread(target=loop, name="data-refresh", daemon=True).start()

    # ── access (always the published snapshot) ──
    def get(self, table: str) -> pd.DataFrame:
        self._ready.wait(timeout=180)
        return self.snap.get(table)

    def derived(self, key: str, build: Callable[["Snapshot"], object]):
        self._ready.wait(timeout=180)
        return self.snap.derived(key, build)


def settings(st) -> dict:
    """Dashboard settings for the current data version (dashboard_settings 'main')."""
    from .settings import load_settings

    def build(s):
        df = s.get("dashboard_settings")
        row = df[df["key"] == "main"]["value"] if not df.empty and "key" in df else []
        return load_settings(row.iloc[0] if len(row) else None)
    return st.derived("settings", build)


_store: Store | None = None


def store() -> Store:
    global _store
    if _store is None:
        _store = Store()
        _store.start()
    return _store
