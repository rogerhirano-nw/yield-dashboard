"""Weekly user-ID audit of newsweek.com → Postgres table ``newsweek_uid_audit``.

Loads a few fresh article pages in headless Chromium (mobile + desktop,
signed-out visitor) and records, per Prebid user-ID module: whether any
Prebid build on the page is configured with it (``userSync.userIds``) and
whether its ID was attached to bid requests (EIDs on ``bidRequested``). The
dashboard's OpenSincera › User IDs view reads the latest run ("Our Prebid").

Nothing is written when no Prebid build is seen on any load (site blocked,
layout change), so the last good run stays. Read-only towards the site.
Run: ``python scripts/uid_audit.py`` (DATABASE_URL set; ``--dry-run`` prints only).
"""
from __future__ import annotations

import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pandas as pd  # noqa: E402
from sqlalchemy import inspect as sa_inspect, text  # noqa: E402

import dashboard_logic as dl  # noqa: E402

TABLE = "newsweek_uid_audit"
RETENTION_DAYS = 400   # ~a year of weekly runs
ARTICLES = 3
IPHONE_UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 "
             "(KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1")
DESKTOP_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/127.0.0.0 Safari/537.36")
PROFILES = {"mobile": dict(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True, user_agent=IPHONE_UA),
            "desktop": dict(viewport={"width": 1440, "height": 900}, user_agent=DESKTOP_UA)}
ARTICLE_RE = re.compile(r"^https://www\.newsweek\.com/[a-z0-9-]+-\d{6,}$")

# Hook every Prebid build's bidRequested before page scripts run, and record
# which EID sources went to which bidder.
INIT = """
window.__eidReq = {};
setInterval(() => {
  for (const g of (window._pbjsGlobals || [])) {
    const p = window[g];
    if (!p || p.__uidHooked || !p.que) continue;
    p.__uidHooked = true;
    p.que.push(() => p.onEvent('bidRequested', d => {
      for (const b of (d && d.bids) || []) {
        const eids = b.userIdAsEids || (b.ortb2 && b.ortb2.user && b.ortb2.user.ext && b.ortb2.user.ext.eids) || [];
        for (const e of eids) (window.__eidReq[e.source] = window.__eidReq[e.source] || new Set()).add(d.bidderCode || '?');
      }
    }));
  }
}, 200);
"""
DUMP = """() => {
  const out = {globals: window._pbjsGlobals || [], configured: [], versions: {}};
  for (const g of out.globals) {
    const p = window[g];
    if (!p || typeof p.getConfig !== 'function') continue;
    out.versions[g] = p.version;
    for (const u of ((p.getConfig('userSync') || {}).userIds || [])) out.configured.push(u.name);
  }
  out.bidders = Object.fromEntries(Object.entries(window.__eidReq || {}).map(([k, v]) => [k, [...v]]));
  out.eid_sources = Object.keys(out.bidders);
  return out;
}"""


def collect() -> tuple[list[dict], dict]:
    from playwright.sync_api import sync_playwright
    loads, versions = [], {}
    with sync_playwright() as pw:
        br = pw.chromium.launch(headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
        ctx = br.new_context(**PROFILES["desktop"]); pg = ctx.new_page()
        pg.goto("https://www.newsweek.com/", wait_until="domcontentloaded", timeout=60000); time.sleep(4)
        hrefs = pg.eval_on_selector_all("a[href]", "e => e.map(x => x.href)")
        urls = [h for h in dict.fromkeys(hrefs) if ARTICLE_RE.match(h)][:ARTICLES]
        ctx.close()
        print(f"[info] {len(urls)} articles")
        for url in urls:
            for prof in PROFILES:
                ctx = br.new_context(**PROFILES[prof]); ctx.add_init_script(INIT); pg = ctx.new_page()
                try:
                    pg.goto(url, wait_until="domcontentloaded", timeout=60000)
                    time.sleep(5)
                    for y in range(0, 6000, 600):
                        pg.evaluate(f"window.scrollTo(0, {y})"); time.sleep(0.8)
                    time.sleep(8)
                    d = pg.evaluate(DUMP)
                except Exception as exc:  # one bad load shouldn't sink the run
                    print(f"[warn] {prof} {url}: {exc}")
                    ctx.close(); continue
                ctx.close()
                if not d.get("versions"):
                    print(f"[warn] {prof} {url}: no Prebid on the page"); continue
                versions.update(d["versions"])
                loads.append(d)
                print(f"[load] {prof} {url.rsplit('/', 1)[-1][:40]}: configured={len(set(d['configured']))} "
                      f"sent={sorted(d['eid_sources'])}")
        br.close()
    return loads, versions


def main() -> int:
    dry = "--dry-run" in sys.argv
    loads, versions = collect()
    if not loads:
        print("[error] no page load saw Prebid; nothing written (last good audit stays)")
        return 1
    run_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    rows = dl.uid_audit_rows(loads, run_at)
    df = pd.DataFrame(rows)
    df["prebid_versions"] = json.dumps(versions, sort_keys=True)
    print(df.drop(columns=["run_at", "prebid_versions"]).to_string(index=False))
    print(f"[info] Prebid builds: {versions}")
    if dry:
        return 0
    import refresh_cache as rc
    with rc._engine().begin() as conn:
        if TABLE in sa_inspect(conn).get_table_names():
            conn.execute(text(f'DELETE FROM "{TABLE}" WHERE run_at < :cut'),
                          {"cut": (datetime.now(timezone.utc) - pd.Timedelta(days=RETENTION_DAYS)).isoformat()})
        rc._to_sql_append(df, TABLE, conn)
    print(f"[info] wrote {len(df)} rows to {TABLE} (run {run_at})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
