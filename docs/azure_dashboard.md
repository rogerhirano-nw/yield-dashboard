# Dashboard on Azure App Service

Moved off Streamlit Community Cloud (2026-11-27). The Cloud app
(`newsweek.streamlit.app`) lived in Roger's personal Streamlit/GitHub account,
so it stops existing when he leaves. Same code (`dashboard.py`) now runs in
Newsweek's Azure subscription, behind Newsweek's Microsoft login.

| | |
|---|---|
| URL | https://adops.azurewebsites.net |
| Web app | `adops` (Linux, Python 3.12). The first app, `nw-adops-yield-dashboard`, is kept only until the new address is confirmed, then deleted |
| Plan | `nw-adops-yield-plan`, **B1**, ~$13/mo, **East US 2** |
| Resource group | `rg-adops-supermetrics-prod` (sub "SoftCoice CSP - Newsweek Azure") |
| Database | `nw-adops-yield-db` (Central US) — see `docs/azure_db_migration.md` |
| Login | Entra via App Service auth **v2** (issuer `login.microsoftonline.com/<tenant>/v2.0`). App registration `nw-adops-yield-dashboard`, appId `515ccd55-c974-45a8-87cf-aa37d4c726c9`; secret in app setting `MICROSOFT_PROVIDER_AUTHENTICATION_SECRET`, expires ~2028-11 |

**Why East US 2:** the subscription has **zero App Service quota in Central US**
(B1/S1/P0v3/F1 all refused). Cross-region to the DB adds ~25 ms per query,
which the 2h `st.cache_data` hides.

## Configuration
- Startup command (since 2026-11-28, the FastAPI + React app — `docs/next_app.md`):
  `PYTHONPATH=/home/site/wwwroot/pydeps python -m uvicorn next.api.main:app --host 0.0.0.0 --port 8000 --workers 1`.
  **Rollback:** revert the bad PR on `main` (the deploy runs on merge). Faster, in an
  emergency: every deploy is kept as a zip in Kudu `/home/data/SitePackages/`
  (https://adops.scm.azurewebsites.net → Debug console); write the name of the last good
  zip into `packagename.txt` there and restart the app.
- **Runs from package** (`WEBSITE_RUN_FROM_PACKAGE=1`, both apps, since 2026-11-28):
  wwwroot is the deployed zip mounted read-only. Nothing may write into it (the app
  doesn't). Before this, files the running container held open survived a "clean"
  deploy — a half-deleted `pydeps/pyarrow` crashed the next start (#470). The Streamlit app was removed 2026-11-28; tag `streamlit-final` has it.
  `adops-next` (same plan, same login) stays as a staging copy of the new app.
- Always On **on** (no sleeping). Web sockets are on but no longer needed (Streamlit used them).
- App settings: `DATABASE_URL` (same Azure Postgres URL as the GitHub secret),
  `SCM_DO_BUILD_DURING_DEPLOYMENT=false` (the deploy workflow ships the Python
  packages pre-installed in `pydeps/`; the server used to pip-install for up to
  25 min), `WEBSITES_PORT=8000`.
- Health check path `/api/health` (503 when no data is loaded or the 60 s
  refresh loop has stalled >10 min). It works behind the Entra login with no
  exclusion. Alert `alert-adops-unhealthy` emails `ag-adops-email` when it
  fails.
- **Tools tab** (final reports, screenshot decks): app setting
  `GITHUB_DISPATCH_TOKEN` is a **Key Vault reference**,
  `@Microsoft.KeyVault(SecretUri=https://nw-adops-sched-kv.vault.azure.net/secrets/github-dispatch-token/)`,
  the same token the scheduler's Logic Apps use. The web app's system-assigned
  identity has `get` on that vault, so the token is never copied anywhere.
  `GITHUB_REPO=rogerhirano-nw/yield-dashboard` (change it when the repo moves).
  Check it resolves: portal → the app → Environment variables (green tick), or
  `az rest --method get --url https://management.azure.com/<app id>/config/configreferences/appsettings/GITHUB_DISPATCH_TOKEN?api-version=2022-03-01`
  → `"status": "Resolved"`. A new token in Key Vault is picked up within 24h,
  or straight away after a restart.
- Licensed fonts in `static/fonts/` are gitignored; the app uses the
  Georgia/Helvetica fallbacks.

## Deploys
`.github/workflows/deploy_dashboard_azure.yml` deploys `main` on every push
(docs/markdown-only pushes skipped; also `workflow_dispatch`). It zips tracked
files and pushes them with `azure/webapps-deploy`, authenticated by the web
app's **publish profile** in secret `AZURE_WEBAPP_PUBLISH_PROFILE`.
SCM basic-auth publishing was enabled on **this web app only** for that
(Azure disables it by default) — Roger's account can't create role
assignments, which the keyless OIDC route needs. To harden later, ask IT to
grant a deploy identity *Website Contributor* on the web app, switch the
workflow to `azure/login` with OIDC, and turn basic publishing back off.

Manual deploy (from a checkout with `az` logged in):
```bash
git archive --format=zip -o /tmp/app.zip origin/main
az webapp deploy -g rg-adops-supermetrics-prod -n adops --src-path /tmp/app.zip --type zip
```
The CLI often reports a 504 while the build keeps going — check
`az webapp log deployment list …` (status 4 = success) before retrying.

First page load after a restart/deploy takes ~60s (cold cache: DV aggregates);
after that it's cached for 2h.

## Rotating things
- **Publish profile** (if leaked): `az webapp deployment list-publishing-profiles … --xml`
  after resetting it in the portal (Overview → Download/Reset publish profile),
  then `gh secret set AZURE_WEBAPP_PUBLISH_PROFILE`.
- **Login secret** (expires ~2028-11): `az ad app credential reset --id 515ccd55-…`
  and put the new value in app setting `MICROSOFT_PROVIDER_AUTHENTICATION_SECRET`.
- **DB password**: update both the `DATABASE_URL` app setting here and the
  GitHub secret.
- **GitHub token**: replace Key Vault `github-dispatch-token` (see
  `docs/azure_scheduler.md`); the scheduler and the Tools tab both read it.

## Login gotchas (2026-11-27)
- It was first set up with **classic (v1) auth** (`az webapp auth-classic`):
  sign-in at Microsoft succeeded but `/.auth/login/aad/callback` failed with an
  empty-body error (Chrome shows its own error page). Upgraded to v2
  (`az webapp auth config-version upgrade` + `az webapp auth microsoft update
  --issuer …/v2.0`). Don't go back to classic.
- **Auth config changes only apply after a full restart** — for minutes the app
  kept redirecting to the old `login.windows.net/…/oauth2/authorize` (v1)
  endpoint. Confirm with `curl -s -o /dev/null -H 'Accept: text/html' -w '%{redirect_url}' <url>`:
  it must point at `…/oauth2/v2.0/authorize`.
- Each user sees a one-time **"Permissions requested"** (openid/profile/email)
  screen. If someone gets "Need admin approval", ask IT to grant tenant-wide admin
  consent on the enterprise app.
- Unauthenticated requests get **302** (browsers) or **401** (curl/API); errors
  from the auth layer have empty bodies.

## Monitoring (Application Insights, since 2026-11-28)
- Resource **`appi-adops`** (workspace `law-adops`, 30-day retention), RG
  `rg-adops-supermetrics-prod`. Portal → appi-adops: **Failures** (errors with
  stack traces), **Performance** (slowest routes), **Users** (who opened what —
  `user_AuthenticatedId` is the Entra sign-in), **Logs** (KQL; `cloud_RoleName`
  is `adops` or `adops-next`).
- Wired in `next/api/main.py` `_telemetry()` with `azure-monitor-opentelemetry`;
  on only when the app setting `APPLICATIONINSIGHTS_CONNECTION_STRING` is set
  (both apps; `OTEL_SERVICE_NAME` names the role). Records requests, Postgres
  and HTTP calls, and the `next.*` logs (refreshes, warm times, prewarm).
  `/api/health`, `/assets/*` and the favicon are excluded.
- Alerts → `ag-adops-email`: **`alert-adops-errors`** (>5 failed requests in
  15 min), **`alert-adops-slow`** (avg request > 3 s over 30 min), and
  **`alert-adops-unhealthy`** (App Service health check, `/api/health`).
- Useful query — usage by tab and person, last 7 days:
  `requests | where timestamp > ago(7d) and name startswith "GET /api" | summarize n=count() by name, user_AuthenticatedId | order by n desc`
