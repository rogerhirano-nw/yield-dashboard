# The next dashboard: FastAPI + React (`next/`)

Replaced the Streamlit dashboard (`dashboard.py`, removed 2026-11-28 — tag `streamlit-final`), view by view. Decided
2026-11-28 after measuring the old one: ~20 s to first load after the 2 h
cache expires (30 serial DB reads) and 1.5–2.7 s *per click* on a fast Mac
(the whole 9,450-line script reruns on every interaction; more on the B1
core). The new app, same data and same `dashboard_logic` decisions:

| | Streamlit | next |
|---|---|---|
| Cold start (all tables) | ~20 s, paid by a user | 4.6 s, in the background |
| Prep per data refresh | every click | once (~2 s), before anyone asks |
| Click (filter, triage, page) | 1.5–2.7 s (Mac) | ~25 ms API, ~80 ms in the browser |
| Open a row's drawer | full rerun | ~75 ms |

**Live side by side:** https://adops-next.azurewebsites.net (same Newsweek
login). Ported so far: **Campaigns → Direct** (filters, triage, KPI strip,
table, drawer) and **Priority flights** (TTD CPA monitor). Other tabs link to the old dashboard until ported.

## How it works
- `next/api/data.py` — keeps every cache table in memory as a published
  **snapshot**; a refresh builds the next snapshot off to the side (tables +
  every view's prepared data) and swaps it in atomically, so requests never
  wait on, or duplicate, a rebuild. Per-warmer timings are logged
  (`warmer …: Ns`) and `/api/health` reports `warm_seconds`.
  It A background thread
  checks Postgres' per-table write counters (`pg_stat_user_tables`) every 60 s
  and re-reads only tables that changed, in parallel; then runs each view's
  *warmer* (its prepared frame) so no request pays for it.
- `next/api/settings.py` — settings exactly as dashboard.py builds them
  (copied; `dashboard_settings` row 'main', else settings.json).
- `next/api/campaigns.py` — `_build()` prepares one row per Direct line item
  with every value, band and DV join already decided (via `dashboard_logic`);
  `/api/campaigns` applies filters/triage and sums the KPIs;
  `/api/campaigns/{line_item_id}` serves the drawer's daily series.
- `next/web/` — React + TypeScript (Vite). One page component per view under
  `src/`, plain CSS with the Newsweek "Paper" tokens (`src/index.css`, same
  values as dashboard.py's `:root`). Filters live in the URL, so every view is
  a link. No UI framework, no state library — deliberately boring.

## Run locally
```bash
DATABASE_URL=... python -m uvicorn next.api.main:app --port 8000   # API (+ built web/dist)
cd next/web && npm install && npm run dev                           # React dev server, proxies /api
```

> Comments in `next/api` that cite `dashboard.py` line numbers refer to tag
> `streamlit-final` (the app they were ported from).

## Deploy
Push to `main` touching `next/**` (or dispatch `deploy_next.yml`): builds the
React app, zips it with the repo, deploys to web app **`adops-next`** (plan
`nw-adops-yield-plan`, startup `PYTHONPATH=/home/site/wwwroot/pydeps python -m
uvicorn next.api.main:app --host 0.0.0.0 --port 8000 --workers 1`; Python
packages are pip-installed by the workflow into `pydeps/`, not on the server). App settings: `DATABASE_URL` is a Key Vault reference
to `yield-db-url`; Entra auth copied from `adops` (same app registration, its
redirect URIs include adops-next). Secret: `AZURE_NEXT_PUBLISH_PROFILE`.
Optional `DB_POOL_SIZE` (default 4): Postgres connections each app holds, +1
overflow. The B1ms server allows 50 in total for prod, staging and the sweep.

## Porting a view (the checklist)
1. Spec the Streamlit view (every column, formula, setting, with line numbers).
2. Add `next/api/<view>.py`: a `_build(store)` registered as a warmer + routes.
   Keep decisions in `dashboard_logic`; never re-derive a band in TypeScript.
3. Add the React view; link the tab.
4. **Prove parity** on prod data with a script like
   `next/scripts/parity_campaigns.py` (runs the old view headless and compares).
   Campaigns: triage counts and all nine KPI values + trend chips identical;
   PMP: floor banner, the four KPI tiles, deal mix, momentum 9 (2↑ 7↓), no
   delivery 30 (26 active), stale 245, table 11 of 328 — all identical
   (2026-11-28). The five SSP/reference tabs: every KPI tile and alert
   identical (`st.metric` values compared via AppTest).
5. When every tab is ported: point `adops` at this app, retire `dashboard.py`.

**Tools** is ported too (`next/api/tools.py` + `Tools.tsx`): name builder,
final-report and deck libraries, the on-demand GitHub workflows (allow-listed;
writes need an `X-Requested-With: adops` header — a CSRF guard, since the
Entra cookie alone would otherwise authorise a cross-site POST), and the TAG
IVT monthly numbers + downloads. adops-next has its own
`GITHUB_DISPATCH_TOKEN` Key Vault reference.

**Hover text (acronyms, units).** The generic tab shape (`next/api/tabs.py`)
takes an optional `help` string on a KPI tile, a table column (`_table(...,
help={col: text})`) and a chart (`_hbar(..., help=text)`); `TabView.tsx` shows
it as a dotted-underlined label with a native tooltip. OpenSincera's texts live
in `OS_HELP` (A2CR, GPIDs, CPU, MB, ID absorption, supply paths, UID, …): when that
tab gains a column, add its entry there. OpenSincera's competitor views (Tech
stack, User IDs, Mobile vs desktop) parse `tech_stack` / `device_level_metrics`
with `dl.parse_tech_stack`, `dl.tech_stack_matrix`, `dl.tech_gaps`; the Peers
filter (`PEER_SETS`) picks the watch-list and/or OpenSincera's similar publishers.
User IDs marks "Our Prebid" from `dl.NEWSWEEK_UID_SETUP` (a dated snapshot of our
real Prebid user-ID config: update it, and `NEWSWEEK_UID_AUDIT_DATE`, when the
Prebid setup changes) separately from what OpenSincera's crawler saw.

**Configure** is ported (`next/api/config.py` + `Config.tsx`): a generic
editor over `dashboard_settings` 'main' (map / list / scalar / JSON by shape,
grouped in `SECTIONS`). Each save keeps the previous document as
`main_prev_<UTC timestamp>` (last 10) with a Restore picker, then forces a data
reload so every view re-prepares; "Reload data now" replaces the old
Clear-cache button. Writes need the same CSRF header as Tools.

**Every tab is ported, and https://adops.azurewebsites.net runs this app since
2026-11-28** (`deploy_dashboard_azure.yml` builds `next/web` and the `adops`
startup command is uvicorn; rollback = redeploy an earlier commit, see `docs/azure_dashboard.md`).
`adops-next` stays as a staging copy (`deploy_next.yml`). `dashboard.py` was
deleted 2026-11-28 (tag `streamlit-final`).

## Response cache (2026-11-28)
Read-only `GET /api/*` responses are cached per published snapshot, keyed by
(ET date, path, sorted query) — `main.py` `_cache_and_headers`. A refresh or a
settings save publishes a new snapshot, which starts with an empty cache, so a
cached answer is never older than the data. Not cached: `/api/health`,
`/api/tools/*` and `/api/settings` (they read Postgres or GitHub live).
After each publish the app requests its own landing views (`_PREWARM`:
`/api/campaigns`, `/api/pmp`, `/api/meta`) so the first visitor hits the cache.
Responses carry `X-Cache: hit|miss`. Vite's hashed `/assets/*` are served
`immutable` (cached for a year); `index.html` is `no-cache`.
