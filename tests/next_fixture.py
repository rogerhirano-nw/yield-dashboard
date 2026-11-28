"""A throwaway SQLite database shaped exactly like production, for the next/ API tests.

Every table the API reads gets every column production has (`fixtures/
next_prod_schema.json` — names and types only, no data; refresh it with
`python tests/next_fixture.py --refresh-schema` against prod). Rows start from
`scripts/seed_local_demo.py` where it has a builder (its names follow the
Newsweek naming convention, which the parsing depends on); every other column,
and the tables the seed doesn't cover, are filled with deterministic fake
values chosen by column name and type. Nothing here is real data.
"""
from __future__ import annotations

import json
import random
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import sqlalchemy as sa

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = Path(__file__).parent / "fixtures" / "next_prod_schema.json"
N_DAYS = 14


def _schema() -> dict[str, list[list[str]]]:
    return json.loads(SCHEMA.read_text())


def _fill(col: str, typ: str, n: int, rng: random.Random, ctx: dict) -> list:
    c, today = col.lower(), date.today()
    days = [(today - timedelta(days=1 + (i % N_DAYS))) for i in range(n)]
    if c == "_pulled_at":
        return [datetime.now(timezone.utc).isoformat()] * n
    if c == "line_item_id":
        ids = ctx.get("li_ids") or [str(7_000_000_000 + i) for i in range(5)]
        return [ids[i % len(ids)] for i in range(n)]
    if c == "order_name" and ctx.get("orders"):
        return [ctx["orders"][i % len(ctx["orders"])] for i in range(n)]
    if c == "line_item_name" and ctx.get("li_names"):
        return [ctx["li_names"][i % len(ctx["li_names"])] for i in range(n)]
    if c == "traffic_validity":
        return [("Valid Traffic", "Fraud/SIVT", "Fraud/GIVT")[i % 3] for i in range(n)]
    if c in ("date", "day") or typ == "DATE" or c.endswith("_date"):
        return [d.isoformat() for d in days]
    if "time" in c and typ == "TEXT":
        return [f"{d.isoformat()}T12:00:00" for d in days]
    if c == "attention_index":
        return [round(rng.uniform(80, 120), 1) for _ in range(n)]
    if typ == "BOOLEAN":
        return [False] * n
    if typ == "BIGINT":
        return [rng.randint(100, 100_000) for _ in range(n)]
    if typ == "DOUBLE PRECISION":
        if any(k in c for k in ("rate", "pct", "share", "ratio")):
            return [round(rng.uniform(0, 1), 4) for _ in range(n)]
        return [round(rng.uniform(1, 5_000), 2) for _ in range(n)]
    return [f"{col}_{i % 4}" for i in range(n)]


def build(path: Path) -> Path:
    sys.path.insert(0, str(ROOT / "scripts"))
    import seed_local_demo as seed

    rng = random.Random(20261128)
    eng = sa.create_engine(f"sqlite:///{path}")
    frames: dict[str, pd.DataFrame] = {t: b() for t, b in seed._BUILDERS.items()}
    gam = frames.get("gam_campaigns", pd.DataFrame())
    ctx = {"li_ids": [str(x) for x in gam.get("line_item_id", [])][:8],
           "orders": list(dict.fromkeys(gam.get("order_name", [])))[:5],
           "li_names": list(gam.get("line_item_name", []))[:8]}
    for table, cols in _schema().items():
        df = frames.get(table)
        if df is None or df.empty:
            n = 3 if table == "dashboard_settings" else 3 * N_DAYS
            df = pd.DataFrame(index=range(n))
        for col, typ in cols:
            if col not in df:
                df[col] = _fill(col, typ, len(df), rng, ctx)
        df.to_sql(table, eng, if_exists="replace", index=False)
    return path


def _refresh_schema() -> None:  # run by hand with DATABASE_URL = prod
    import os
    sys.path.insert(0, str(ROOT))
    from next.api.data import TABLES
    insp = sa.inspect(sa.create_engine(os.environ["DATABASE_URL"]))
    out = {t: [[c["name"], str(c["type"]).split("(")[0]] for c in insp.get_columns(t)]
           for t in TABLES if insp.has_table(t)}
    SCHEMA.write_text(json.dumps(out, indent=1))
    print({t: len(v) for t, v in out.items()})


if __name__ == "__main__":
    if "--refresh-schema" in sys.argv:
        _refresh_schema()
    else:
        print(build(Path(sys.argv[1] if len(sys.argv) > 1 else "next_test.db")))
