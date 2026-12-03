# Claude Code notes for yield-dashboard

Newsweek ad-ops data: scheduled pulls from GAM, Magnite, Pubmatic, OpenSincera,
DoubleVerify and TTD into Postgres, and a dashboard on top of it.

**Read first:** `docs/handover.md` — one page: what runs where, what is still tied
to Roger's accounts, what to do when something is red. Then `README.md` (files,
quickstart) and `docs/changelog.md` (what changed when, keyed by PR).

## Architecture

```
GitHub Actions jobs (started by Azure Logic Apps, docs/azure_scheduler.md)
  └─ refresh_cache.py + one *_client.py per source ──► Azure Postgres (DATABASE_URL)
                                                          │
Dashboard  https://adops.azurewebsites.net  (Entra login) │
  next/api   FastAPI: polls Postgres every 60 s, prepares every view in memory,
             swaps a new snapshot in atomically, caches responses per snapshot
  next/web   React + TypeScript (Vite), built in CI and served by the API
  dashboard_logic.py   all decision logic (tested)
```

- **Deploy:** push to `main` → `deploy_dashboard_azure.yml` → web app `adops`
  (Python packages pre-built into `pydeps/`, wwwroot cleaned each deploy). Staging
  copy `adops-next` via `deploy_next.yml`. Runbook: `docs/azure_dashboard.md`;
  app internals and how to add a view: `docs/next_app.md`.
- **Monitoring:** Application Insights `appi-adops` (requests, DB calls, logs,
  signed-in user); alerts `alert-adops-errors`, `alert-adops-slow`,
  `alert-adops-unhealthy` email `ag-adops-email`. `/api/health` is the health check.
- **Data health:** `health_check.py` after each sweep emails adops@ a ✅/❌ verdict
  and re-runs the sweep on its own when a table is stale —
  `docs/digests_and_health_check.md`.
- **Direct check:** `direct_digest.py` emails adops@ every day (09:00 ET) the
  Direct lines that need action, by section (fix in GAM / won't deliver / quality /
  upcoming), with day-to-day memory and GAM change tracking; rules in
  `dl.direct_line_issues` / `dl.digest_rows` — same doc.
- The Streamlit dashboard (`dashboard.py`) was **removed 2026-11-28**; its last
  version is tag `streamlit-final`. Older docs that cite `dashboard.py` line
  numbers describe that app; the rules they state still hold.

## Conventions

- **Never push directly to `main`.** Branch protection requires PRs for everyone.
  Docs that describe code go in the same PR as the code.
- **`next/api` renders, `dashboard_logic.py` decides.** Format classification,
  benchmark bands, DV/IVT aggregation and join columns, delta/ratio math live in
  `dashboard_logic.py` with tests in `tests/test_dashboard_logic.py`. When you
  touch a decision inline in `next/api`, extract it. When extracting or
  optimizing, prove behaviour-identical on prod data (old and new side by side,
  assert equality — PRs #185/#187, and the DV vectorization in #463).
- **Hot per-row helpers return dicts, not `pd.Series`, and memoize** (a Series
  return cost 377× per call in the PMP path; #236).
- **Tests:** `python -m pytest tests/` (includes `tests/test_next_api.py`, the API
  on a production-shaped SQLite DB from `tests/next_fixture.py`). CI also builds
  the web app and runs `next/web/e2e/smoke.cjs` (every view in Chromium). If prod
  gains a column the app reads, refresh the schema snapshot:
  `python tests/next_fixture.py --refresh-schema` (with prod `DATABASE_URL`).
- One client module per source (`*_client.py`), one `refresh_<source>` in
  `refresh_cache.py`, called from `main()`. Pull **yesterday**, not today.
- **Never add a plain `df.to_sql` to the sweep** — appends go through
  `refresh_cache._to_sql_append` (COPY). Multi-row INSERTs blew the old DB's
  disk-IO budget.
- **"Today" in the dashboard is Eastern** (`today_et()`); the servers run UTC.
  GAM line-item start/end instants are in America/New_York — convert through
  `gam_client._ts_to_date`.
- Credentials only in Key Vault (`nw-adops-sched-kv`), GitHub secrets or App
  Service settings. Never commit `.env`, `*.db`, `*.csv`, secrets.

## Rules that bite (details in the linked doc)

- **Magnite: one day per API call**, always (Magnite threatened to revoke access
  over 30-day pulls). Tables accumulate one-day pulls; `tests/test_magnite_one_day.py`
  pins it. → `docs/pipeline_rules.md`
- **Retention:** for append-with-DELETE tables, `retention_days == pull_window + 1`,
  or rows duplicate. Simulate N daily runs before changing a window. → `docs/pipeline_rules.md`
- **DV joins:** Direct by `line_item_id` (normalized to integer strings — the
  `.0` bug, #151); PMP by order name with a line-item-name fallback. DV lags ~2 days.
  → `docs/pipeline_rules.md`
- **TTD reports:** match the campaign (`Chumba`), not the report name; a replaced
  report widens the table, never drops it; the Chumba KPI is First Purchase ·
  `IdentityAllianceWithHousehold` — never sum the two attribution models. If the
  report can't reach the inbox: `refresh_cache.py --mode=ttd-chumba --file=<xlsx>`.
  → `docs/ttd_reports.md`
- **Formats and names:** seven canonical formats (`dl.derive_format`); name
  keywords beat GAM's API value; "Video Preroll >30s" is a benchmark band, not a
  format; display names are `<Advertiser> — <Campaign>` (tokens 7/8); the PMP floor
  is the `$` token in the deal name. → `docs/dashboard_rules.md`
- **Design ("Paper"):** two reds never mixed — brand red is chrome only, critical
  red is data severity; severity is tint, not shout; green is quiet unless it's a
  status chip; sparklines are neutral. Tokens: `next/web/src/index.css`. Full spec:
  `docs/design_handoff/` and the archive below.
- **GAM:** service account can't create ad units; out-of-page LIs need
  skipInventoryCheck + allowOverbook; third-party creatives must declare their ad
  technology; interstitials carry the `interstitial` label and the Comscore pixel;
  Active View reads ~0% for creatives that render outside the slot iframe (Mobkoi
  mirror fix). → `docs/gam_facts.md`
- **New Direct orders from a signed IO:** `scripts/setup_io_order.py` + a spec in
  `scripts/orders/`; CPM-with-quantity = STANDARD p8 with a lifetime goal; a push
  is a dry run until `APPLY_ON_PUSH` is flipped. → `docs/comscore_and_io_orders.md`
- **Comscore CCR forms** for every Comscore-tagged Direct campaign:
  `build_ccr_form.yml`. The template must carry no hidden sheets. → same doc.

## Where things are documented

| Topic | Doc |
|---|---|
| Handover, ownership, what's red | `docs/handover.md` |
| Dashboard app (next/) | `docs/next_app.md`, `docs/azure_dashboard.md` |
| Schedules (Logic Apps) | `docs/azure_scheduler.md` |
| Database (Azure Postgres) | `docs/azure_db_migration.md` |
| Pipeline invariants | `docs/pipeline_rules.md` |
| TTD feeds | `docs/ttd_reports.md` |
| Health check, digests, alert mail | `docs/digests_and_health_check.md` |
| Dashboard decision rules | `docs/dashboard_rules.md` |
| GAM API / trafficking facts | `docs/gam_facts.md` |
| Comscore CCR, IO → order | `docs/comscore_and_io_orders.md` |
| TAG IVT monitoring report | `docs/tag_ivt_monitoring_report.md` |
| Seller/AM email templates | `docs/seller_comms.md` |
| Report mailbox reporting@ (Graph), replacing agentmail | `docs/reporting_mailbox.md` |
| Every other subsystem (Confiant, sponsor logo, placement injection, Insights native, Prebid viewability, betting CPA, screenshots) | `docs/subsystems.md` |
| The pre-2026-11-28 CLAUDE.md, in full | `docs/claude_md_archive_2026-11.md` |

## MCP servers
`.mcp.json` declares `beehiiv` (remote HTTP, browser OAuth). Authorize it once
from an interactive local `claude` session (`/mcp`); it can't be authorized from
a cloud session or Actions.
