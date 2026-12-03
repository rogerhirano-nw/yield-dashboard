"""One-off, READ-ONLY profile of the cache tables for the BI doc (2026-12-03).

Prints row counts, date ranges, key-uniqueness checks and currency values.
The session is forced read-only (default_transaction_read_only); it writes nothing.
Aggregates only: no row-level data is printed.
"""
import os
import psycopg2

conn = psycopg2.connect(os.environ["DATABASE_URL"])
conn.set_session(readonly=True, autocommit=True)
cur = conn.cursor()


def q(sql, args=None):
    try:
        cur.execute(sql, args)
        return cur.fetchall()
    except Exception as e:  # noqa: BLE001
        return [("ERROR", str(e).splitlines()[0])]


tables = [r[0] for r in q("SELECT table_name FROM information_schema.tables WHERE table_schema='public' ORDER BY 1")]
print("## Tables in public schema:", len(tables))
print(", ".join(tables))

cols = {}
for t, c, typ in q("SELECT table_name, column_name, data_type FROM information_schema.columns WHERE table_schema='public'"):
    cols.setdefault(t, {})[c] = typ

print("\n## Per table: rows, date range, distinct dates, _pulled_at range")
for t in tables:
    c = cols.get(t, {})
    n = q(f'SELECT count(*) FROM "{t}"')[0][0]
    line = f"- {t}: rows={n}"
    for dc in ("date", "report_start", "report_end", "week_start", "last_seen_date"):
        if dc in c:
            r = q(f'SELECT min("{dc}"::text), max("{dc}"::text), count(DISTINCT "{dc}") FROM "{t}"')[0]
            line += f" | {dc}: {r[0]}..{r[1]} ({r[2]} distinct)"
    if "_pulled_at" in c:
        r = q(f'SELECT min(_pulled_at::text), max(_pulled_at::text) FROM "{t}"')[0]
        line += f" | _pulled_at: {r[0]}..{r[1]}"
    print(line)

print("\n## Key checks")
checks = {
    "gam_campaigns": ["line_item_id", "line_item_id, report_start", "line_item_id, report_start, report_end", "line_item_id, _pulled_at"],
    "gam_campaigns_hourly": ["line_item_id, date, hour"],
    "gam_pmp_deals": ["date, order_name, programmatic_deal_name, dsp, ad_format, programmatic_channel_name"],
    "gam_deal_bid_daily": ["date, programmatic_deal_name"],
    "magnite_deal_daily": ["date, deal_id"],
    "magnite_site_daily": ["date, site, size, device_type_name_v1"],
    "magnite_dsp_daily": ["date, partner, site"],
    "pubmatic_deals": ["date, deal_meta_id, dsp_id, ad_format_id", "date, deal_meta_id, dsp_id, ad_format_id, deal_type_id, deal_source_id"],
    "dv_attention": ["date, line_item_id", "date, line_item_name"],
    "dv_ivt": ["date, line_item_id, traffic_validity", "date, line_item_name, traffic_validity"],
    "ttd_chumba": ["date, campaign, ad_group, deal_id, creative"],
    "pmp_last_bid_date": ["ssp, deal_key"],
    "opensincera_ecosystem": ["date"],
}
for t, keys in checks.items():
    if t not in tables:
        print(f"- {t}: (table absent)")
        continue
    n = q(f'SELECT count(*) FROM "{t}"')[0][0]
    for k in keys:
        d = q(f'SELECT count(*) FROM (SELECT DISTINCT {k} FROM "{t}") s')[0][0]
        print(f"- {t} [{k}]: rows={n} distinct={d} {'UNIQUE' if d == n else 'NOT unique'}")

print("\n## gam_campaigns windows")
for r in q('SELECT report_start, report_end, count(*), min(_pulled_at::text), max(_pulled_at::text) FROM gam_campaigns GROUP BY 1,2 ORDER BY 1 DESC LIMIT 15'):
    print("-", r)
for r in q("SELECT source, campaign_type, count(*) FROM gam_campaigns GROUP BY 1,2"):
    print("- source/type:", r)

print("\n## Hourly table hours/dates")
for r in q('SELECT date::text, count(DISTINCT hour), count(*) FROM gam_campaigns_hourly GROUP BY 1 ORDER BY 1 DESC LIMIT 10'):
    print("-", r)

print("\n## Currency-like columns and values")
for t, c in cols.items():
    for name in c:
        if "currency" in name.lower():
            vals = q(f'SELECT "{name}"::text, count(*) FROM "{t}" GROUP BY 1 ORDER BY 2 DESC LIMIT 5')
            print(f"- {t}.{name}: {vals}")

print("\n## Magnite missing days since 2026-11-02")
for t in ("magnite_deal_daily", "magnite_site_daily", "magnite_dsp_daily"):
    if t in tables:
        r = q(f"""SELECT string_agg(d::date::text, ', ') FROM generate_series('2026-11-02'::date, current_date - 1, '1 day') d
                  WHERE d::date NOT IN (SELECT DISTINCT date::date FROM "{t}")""")
        print(f"- {t}: {r[0][0] or 'none'}")

print("\n## Small tables: columns")
for t in ("tracked_line_items", "supermetrics_campaign_daily", "gam_li_delivery_indicator", "gam_campaigns_weekly") + tuple(x for x in tables if x.startswith("social_")):
    if t in tables:
        print(f"- {t}: {', '.join(cols.get(t, {}))}")
conn.close()
