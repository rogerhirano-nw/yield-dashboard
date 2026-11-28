"""Newsweek AdOps dashboard API (FastAPI) + the React app's static files.

Run: uvicorn next.api.main:app --port 8000   (from the repo root)

Auth is App Service's Entra login in front of the whole app (as for the
Streamlit dashboard), so every route here is already behind the Newsweek login.
"""
from __future__ import annotations

import logging
import time
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.gzip import GZipMiddleware

from .data import settings, store

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")


def _telemetry() -> None:
    """Application Insights (`appi-adops`), on when APPLICATIONINSIGHTS_CONNECTION_STRING
    is set (app setting on adops / adops-next; unset locally = off). Records every
    request (route, status, duration), outgoing calls and this app's INFO logs.
    Must run before FastAPI() so the FastAPI instrumentation wraps the app."""
    import os
    if not os.environ.get("APPLICATIONINSIGHTS_CONNECTION_STRING"):
        return
    # The 1-minute platform health probe and static assets would drown the requests table.
    os.environ.setdefault("OTEL_PYTHON_FASTAPI_EXCLUDED_URLS", "api/health,assets/.*,favicon.ico")
    try:
        from azure.monitor.opentelemetry import configure_azure_monitor
        # Live Metrics is off: it holds a long-poll to livediagnostics.monitor.azure.com
        # that times out with a traceback in the container log, and nobody watches it.
        configure_azure_monitor(logger_name="next", enable_live_metrics=False)
        # The Azure SDK logs every telemetry upload (with headers) at INFO under
        # the root logger's INFO level, burying real errors in the container log.
        for name in ("azure", "azure.core.pipeline.policies.http_logging_policy",
                     "azure.monitor.opentelemetry.exporter"):
            logging.getLogger(name).setLevel(logging.WARNING)
    except Exception:  # noqa: BLE001 — telemetry must never stop the app
        logging.getLogger("next").exception("Application Insights not configured")


_telemetry()
app = FastAPI(title="Newsweek AdOps", docs_url="/api/docs", openapi_url="/api/openapi.json")
log = logging.getLogger("next.cache")

# Read-only views are a pure function of (published snapshot, ET date, URL), so
# each is built once and replayed until the next refresh publishes a new
# snapshot (which starts with an empty cache). Excluded: anything that reads
# Postgres or GitHub directly, or reports live state.
_NO_CACHE = ("/api/health", "/api/tools", "/api/settings", "/api/reload", "/api/docs", "/api/openapi")
_MAX_CACHED = 400


def _cache_key(request) -> str:
    from .campaigns import today_et
    q = "&".join(sorted(request.url.query.split("&"))) if request.url.query else ""
    return f"{today_et()}|{request.url.path}?{q}"


@app.middleware("http")
async def _cache_and_headers(request, call_next):
    from fastapi.responses import Response
    path = request.url.path
    user = request.headers.get("x-ms-client-principal-name")  # set by the Entra login in front
    if user:
        from opentelemetry import trace
        trace.get_current_span().set_attribute("enduser.id", user)  # App Insights: user_AuthenticatedId
    if path.startswith("/assets/"):  # content-hashed by Vite: safe to keep forever
        resp = await call_next(request)
        resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return resp
    cacheable = (request.method == "GET" and path.startswith("/api/") and not path.startswith(_NO_CACHE))
    if not cacheable:
        resp = await call_next(request)
        if not path.startswith("/api/"):
            resp.headers["Cache-Control"] = "no-cache"  # index.html: always pick up a new build
        return resp
    st = store()
    snap, key = st.snap, _cache_key(request)
    hit = snap.responses.get(key)
    if hit is not None:
        status, body, ctype = hit
        return Response(body, status_code=status, media_type=ctype, headers={"X-Cache": "hit"})
    resp = await call_next(request)
    if resp.status_code != 200 or st.snap is not snap or len(snap.responses) >= _MAX_CACHED:
        return resp
    body = b"".join([chunk async for chunk in resp.body_iterator])
    ctype = resp.headers.get("content-type", "application/json")
    snap.responses[key] = (200, body, ctype)
    headers = {k: v for k, v in resp.headers.items() if k.lower() not in ("content-length", "content-type")}
    return Response(body, status_code=200, media_type=ctype, headers={**headers, "X-Cache": "miss"})


app.add_middleware(GZipMiddleware, minimum_size=1024)  # added last = outermost: compresses cached bodies too
WEB = Path(__file__).resolve().parents[1] / "web" / "dist"


@app.on_event("startup")
def _boot() -> None:
    store()  # starts the background loader


_STARTED = time.time()
_STARTUP_GRACE_S = 900  # first load + warm; Azure also probes this path at container start


@app.get("/api/health")
def health():
    """App Service health check (runs behind the Entra login; no exclusion
    needed). 200 while the process is still doing its first load (Azure probes
    this path at container start — a 503 there makes it start a second
    container), 503 when nothing has loaded after the grace period or the
    background poll of Postgres has not succeeded for 10 minutes."""
    s = store()
    now = time.time()
    if not s.frames and now - _STARTED < _STARTUP_GRACE_S:
        return {"ok": True, "starting": True, "uptime_s": round(now - _STARTED)}
    stale = s.last_check is None or now - s.last_check > 600
    if not s.frames or stale:
        return JSONResponse({"ok": False, "tables": len(s.frames),
                             "last_check_age_s": round(now - s.last_check) if s.last_check else None},
                            status_code=503)
    return {"ok": True, "version": s.version, "tables": len(s.frames), "warm_seconds": s.warm_seconds,
            "loaded_at": s.loaded_at, "age_s": round(now - s.loaded_at) if s.loaded_at else None}


@app.get("/api/meta")
def meta():
    s = store()
    cfg = settings(s)
    return {"version": s.version, "loaded_at": s.loaded_at,
            "pulled_at": {t: (str(df["_pulled_at"].max()) if "_pulled_at" in df and len(df) else None)
                          for t, df in s.frames.items()},
            "ae_names": cfg.get("ae_names", {})}


from . import campaigns  # noqa: E402  (registers /api/campaigns routes)

app.include_router(campaigns.router)
store().warmers.append(campaigns._prepared)

from . import pmp  # noqa: E402

app.include_router(pmp.router)
store().warmers.append(pmp.warm)

from . import tabs  # noqa: E402

app.include_router(tabs.router)

from . import tools  # noqa: E402

app.include_router(tools.router)

from . import config  # noqa: E402

app.include_router(config.router)

_PREWARM = ["/api/campaigns", "/api/pmp", "/api/meta"]  # what the landing page asks for


def _prewarm() -> None:
    """After each publish, request the landing page's views from ourselves so
    the first visitor gets them from the cache."""
    import os

    import requests
    port = os.environ.get("PORT") or os.environ.get("WEBSITES_PORT") or "8000"
    for u in _PREWARM:
        for attempt in range(30):  # the first load can finish before uvicorn is listening
            try:
                t = time.time()
                r = requests.get(f"http://127.0.0.1:{port}{u}", timeout=120)
                log.info("prewarmed %s: %s in %.1fs", u, r.status_code, time.time() - t)
                break
            except requests.ConnectionError:
                time.sleep(2)
            except Exception as e:  # noqa: BLE001 — a missed prewarm only costs the first visitor
                log.info("prewarm %s failed: %s", u, e)
                break
        else:
            log.info("prewarm %s: server never answered", u)


store().on_publish.append(_prewarm)

if WEB.exists():
    app.mount("/assets", StaticFiles(directory=WEB / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        if path.startswith("api/"):  # a mistyped API route is a 404, not the web page
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        f = WEB / path
        if path and f.is_file():
            return FileResponse(f)
        return FileResponse(WEB / "index.html")
else:
    @app.get("/", include_in_schema=False)
    def no_web():
        return JSONResponse({"detail": "web/dist not built; run npm run build in next/web"})
