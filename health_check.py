"""Daily data-health check for the yield dashboard cache.

Verifies invariants on the prod DB *after* the morning refresh sweep, so
data problems surface in one glanceable email instead of someone having to
eyeball the dashboard every day. The subject line carries the verdict —
"✅ all N checks passed" means there is nothing to open. Each check carries a
plain-English line for the email; the technical detail is listed at the end.

Checks (each fails independently; an exception in one check is reported as
that check failing, never as a crash of the whole run):

  1. DV id hygiene      — no float-suffixed line_item_ids ("7306352098.0")
                          in dv_attention / dv_ivt. Canary for the join-key
                          format bug fixed 2026-06-10 (#151): a regression
                          here silently blanks the dashboard's DV columns.
  2. DV ↔ GAM join rate — ≥90% of distinct DV line_item_ids (last 30 days)
                          must match gam_campaigns. Catches id-format drift
                          from either side, not just the known ".0" shape.
  3. Freshness          — per-table max(date) / max(_pulled_at) within the
                          age each source contracts: same-day pulls write
                          yesterday's date; DV exports lag ~2 days.
  4. Sweep liveness     — the latest completed "Refresh cache" workflow run
                          (refresh.yml) succeeded within the last 26h.
                          Requires GITHUB_TOKEN; skipped when absent (local).

Auto-remediation: when a *remediable* check fails (freshness / sweep
liveness — i.e. things a re-pull can fix), the script re-dispatches
refresh.yml via the GitHub API, waits for it to complete, re-runs every
check, and reports the final state — so a transient upstream failure heals
itself without anyone touching Actions. Code-level failures (DV id
format, join rate) are NOT remediable by re-running and are reported as such.
At most one remediation per run, never loops. Requires
`actions: write` on the workflow's GITHUB_TOKEN; GITHUB_TOKEN-created
workflow_dispatch events are exempt from GitHub's recursive-trigger guard,
so the dispatch works.

Sends as adops@ through the AdOps Power Automate flow (adops_mail.py,
MAIL_WEBHOOK_URL), falling back to agentmail.to.
Exits non-zero when any check still fails so the Actions run goes red too.

Manual ad-hoc:
    python health_check.py --dry-run    # run checks + print; no send, no remediation
    python health_check.py              # run checks + remediate + send

Env required:
    DATABASE_URL          Postgres (Azure) — same as refresh_cache.py
    AGENTMAIL_API_KEY     Bearer token for agentmail.to (not needed --dry-run)
    AGENTMAIL_INBOX_ID    "newsweek@agentmail.to"   (not needed --dry-run)
Optional:
    HEALTH_DIGEST_TO             Default: roger.hirano@newsweek.com
    HEALTH_DIGEST_ONLY_FAILURES  "1"/"true" → send only failures and
                                 remediation outcomes; quiet green runs send
                                 nothing (default: send the ✅ daily too).
                                 Independent of this flag, at most ONE health
                                 email goes out per ET day: the first run that
                                 sends claims the day in health_mail_log; later
                                 runs re-check and remediate silently.
    HEALTH_AUTO_REMEDIATE        default "1"; "0" disables the sweep re-run
    HEALTH_FINAL_HOUR_ET         default 9: runs before this ET hour stay quiet
                                 when every failure is fixable by a re-run
                                 (a later run retries and reports the outcome)
    GITHUB_TOKEN / GITHUB_REPOSITORY  for the sweep-liveness check and the
                                 remediation dispatch; both are present
                                 automatically in GitHub Actions
"""
from __future__ import annotations

import json
import logging
import os
import re
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import sqlalchemy
from sqlalchemy import text

logger = logging.getLogger(__name__)

AGENTMAIL_BASE = "https://api.agentmail.to/v0"
DEFAULT_RECIPIENT = "roger.hirano@newsweek.com"

JOIN_RATE_THRESHOLD_PCT = 90.0
SWEEP_MAX_AGE_HOURS = 26  # daily cadence + slack for scheduler jitter

# (check name, table, date-ish column, max age in days).
# Same-day sources write yesterday's date on every successful sweep, so
# max(date) older than yesterday means the last sweep didn't land for that
# source. DV exports lag ~2 days behind, hence the looser bound.
FRESHNESS_CHECKS = [
    ("magnite_site_daily fresh",  "magnite_site_daily", "date", 1),
    ("magnite_dsp_daily fresh",   "magnite_dsp_daily",  "date", 1),
    ("magnite_deal_daily fresh",  "magnite_deal_daily", "date", 1),
    # Pubmatic's report for D-1 isn't available yet at the 09:00 UTC sweep —
    # verified 2026-06-10: a healthy pull writes through D-2 only.
    ("pubmatic_deals fresh",      "pubmatic_deals",     "date", 2),
    ("gam_pmp_deals fresh",       "gam_pmp_deals",      "date", 1),
    ("dv_attention fresh",        "dv_attention",       "date", 3),
    ("dv_ivt fresh",              "dv_ivt",             "date", 3),
    # TTD scheduled reports arrive via agentmail (same pipeline as DV).
    # Allow 2 days lag — TTD typically sends the report same-day but the
    # signed URL is valid 30 days so the report always reflects past data.
    # (ttd_luckyland retired 2026-07-27 — campaign ended, table dropped.)
    ("ttd_chumba fresh",          "ttd_chumba",         "date", 2),
]

# (check name, table, timestamp column, max age in hours)
PULLED_AT_CHECKS = [
    ("gam_campaigns pulled",      "gam_campaigns",     "_pulled_at", SWEEP_MAX_AGE_HOURS),
    ("pmp_last_bid_date updated", "pmp_last_bid_date", "updated_at", SWEEP_MAX_AGE_HOURS),
    # OpenSincera: all four tables rewrite on every sweep (--mode=opensincera
    # job), so staleness means that job failed. The ecosystem snapshot date
    # lags a day by design — _pulled_at is the invariant, not max(date).
    ("opensincera_ecosystem pulled",  "opensincera_ecosystem",  "_pulled_at", SWEEP_MAX_AGE_HOURS),
    ("opensincera_publishers pulled", "opensincera_publishers", "_pulled_at", SWEEP_MAX_AGE_HOURS),
    ("opensincera_adsystems pulled",  "opensincera_adsystems",  "_pulled_at", SWEEP_MAX_AGE_HOURS),
    ("opensincera_modules pulled",    "opensincera_modules",    "_pulled_at", SWEEP_MAX_AGE_HOURS),
]

@dataclass
class CheckResult:
    name: str
    ok: bool
    detail: str
    # True when a refresh re-run can plausibly fix a failure (stale data,
    # failed sweep). False for code/contract problems (id format, join
    # rate) where re-pulling would just rewrite the same bad rows.
    remediable: bool = False
    # Plain-English line for the email (falls back to name + detail).
    friendly: str = ""
    # The same, without the source name, for the grouped ✅ lines
    # ("data through Sun Nov 29"). Empty = nothing worth saying when it passes.
    short: str = ""


# Plain-English names for the email. Anything missing falls back to the table name.
TABLE_LABELS = {
    "dv_attention": "DoubleVerify attention",
    "dv_ivt": "DoubleVerify invalid traffic",
    "magnite_site_daily": "Magnite by site",
    "magnite_dsp_daily": "Magnite by DSP",
    "magnite_deal_daily": "Magnite deals",
    "pubmatic_deals": "PubMatic deals",
    "gam_pmp_deals": "GAM programmatic deals",
    "ttd_chumba": "Trade Desk (Chumba)",
    "gam_campaigns": "GAM direct campaigns",
    "pmp_last_bid_date": "Stale-deal tracker",
    "opensincera_ecosystem": "OpenSincera ecosystem",
    "opensincera_publishers": "OpenSincera publishers",
    "opensincera_adsystems": "OpenSincera ad systems",
    "opensincera_modules": "OpenSincera Prebid modules",
}


def _label(table: str) -> str:
    return TABLE_LABELS.get(table, table)


def _day(d: date) -> str:
    return f"{d:%a} {d:%b} {d.day}"


def _ago(hours: float) -> str:
    if hours < 1:
        return f"{max(1, round(hours * 60))} minutes ago"
    if hours < 48:
        return f"{round(hours)} hour{'s' if round(hours) != 1 else ''} ago"
    return f"{round(hours / 24)} days ago"


def _check_dv_id_format(conn, table: str) -> CheckResult:
    n = conn.execute(text(
        f"SELECT count(*) FROM {table} WHERE line_item_id LIKE '%.0'"
    )).scalar() or 0
    return CheckResult(
        f"{table} id format", n == 0,
        "no float-suffixed line_item_ids" if n == 0
        else f"{n} rows with float-suffixed line_item_id — DV↔GAM join is broken (see #151)",
        friendly=(f"{_label(table)}: line item IDs are clean" if n == 0 else
                  f"{_label(table)}: {n:,} rows have broken line item IDs, so they can't link to GAM"),
    )


def _check_dv_join_rate(conn, table: str) -> CheckResult:
    row = conn.execute(text(
        f"""
        SELECT count(*) AS total,
               count(*) FILTER (WHERE EXISTS (
                   SELECT 1 FROM gam_campaigns g
                   WHERE g.line_item_id = d.line_item_id)) AS matched
        FROM (SELECT DISTINCT line_item_id FROM {table}
              WHERE date::date >= CURRENT_DATE - 30
                AND line_item_id IS NOT NULL) d
        """
    )).one()
    if not row.total:
        return CheckResult(f"{table} ↔ GAM join", False,
                           "no DV line_item_ids in the last 30 days",
                           friendly=f"{_label(table)}: no line items at all in the last 30 days")
    pct = 100.0 * row.matched / row.total
    return CheckResult(
        f"{table} ↔ GAM join", pct >= JOIN_RATE_THRESHOLD_PCT,
        f"{pct:.1f}% of {row.total} ids match gam_campaigns "
        f"(threshold {JOIN_RATE_THRESHOLD_PCT:.0f}%)",
        friendly=(f"{_label(table)}: {'' if pct >= JOIN_RATE_THRESHOLD_PCT else 'only '}"
                  f"{pct:.1f}% of {row.total:,} line items link to GAM "
                  f"(needs {JOIN_RATE_THRESHOLD_PCT:.0f}%)"),
        short=f"{pct:.1f}% of {row.total:,} line items matched to GAM",
    )


# The sweep fires at 09:00 UTC and lands within ~15 min; give it slack.
SWEEP_LANDS_BY = timedelta(hours=9, minutes=30)


def _data_day(now: datetime) -> date:
    """The day whose D-1 data the cache should currently hold.

    Rolls over at 09:30 UTC — after the 09:00 sweep lands — instead of
    midnight. Between 00:00 UTC and the sweep, yesterday's pull is the
    freshest data that can exist; baselining on the calendar date there
    would fail every date-capped table and trigger a pointless
    remediation sweep."""
    return (now - SWEEP_LANDS_BY).date()


def _eval_freshness(name: str, observed: date | None, max_age_days: int,
                    today: date) -> CheckResult:
    """Pure comparison — split from the query so it's unit-testable."""
    required = today - timedelta(days=max_age_days)
    label = _label(name.rsplit(" ", 1)[0])
    if observed is None:
        return CheckResult(name, False, "table is empty (max date is NULL)",
                           remediable=True, friendly=f"{label}: no data at all")
    ok = observed >= required
    return CheckResult(
        name, ok,
        f"max(date) {observed.isoformat()}"
        + ("" if ok else f" < required {required.isoformat()}"),
        remediable=True,
        friendly=(f"{label}: data through {_day(observed)}" if ok else
                  f"{label}: data stops at {_day(observed)}, should reach {_day(required)}"),
        short=f"data through {_day(observed)}",
    )


def _check_freshness(conn, name: str, table: str, col: str,
                     max_age_days: int) -> CheckResult:
    observed = conn.execute(text(
        f"SELECT max({col}::date) FROM {table}"
    )).scalar()
    return _eval_freshness(name, observed, max_age_days,
                           _data_day(datetime.now(timezone.utc)))


def _check_pulled_at(conn, name: str, table: str, col: str,
                     max_age_hours: int) -> CheckResult:
    observed = conn.execute(text(
        f"SELECT max({col}::timestamptz) FROM {table}"
    )).scalar()
    if observed is None:
        return CheckResult(name, False, "table is empty (max timestamp is NULL)",
                           remediable=True, friendly=f"{_label(table)}: no data at all")
    if observed.tzinfo is None:
        observed = observed.replace(tzinfo=timezone.utc)
    age_h = (datetime.now(timezone.utc) - observed).total_seconds() / 3600
    ok = age_h <= max_age_hours
    return CheckResult(
        name, ok,
        f"last write {age_h:.1f}h ago (max {max_age_hours}h)",
        remediable=True,
        friendly=(f"{_label(table)}: updated {_ago(age_h)}" if ok else
                  f"{_label(table)}: last updated {_ago(age_h)}, should be at least daily"),
        short=f"updated {_ago(age_h)}",
    )


def _check_sweep_workflow() -> CheckResult:
    """Latest completed refresh.yml run succeeded within SWEEP_MAX_AGE_HOURS."""
    name = "refresh sweep run"
    token = os.environ.get("GITHUB_TOKEN")
    repo = os.environ.get("GITHUB_REPOSITORY")
    if not token or not repo:
        return CheckResult(name, True, "skipped — no GITHUB_TOKEN (local run)",
                           friendly="Daily refresh: not checked (local run)")
    api = os.environ.get("GITHUB_API_URL", "https://api.github.com")
    req = urllib.request.Request(
        f"{api}/repos/{repo}/actions/workflows/refresh.yml/runs"
        "?status=completed&per_page=1",
        headers={"Authorization": f"Bearer {token}",
                 "Accept": "application/vnd.github+json"},
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        runs = json.loads(r.read()).get("workflow_runs") or []
    if not runs:
        return CheckResult(name, False, "no completed refresh.yml runs found",
                           remediable=True, friendly="Daily refresh: has never run")
    run = runs[0]
    created = datetime.fromisoformat(run["created_at"].replace("Z", "+00:00"))
    age_h = (datetime.now(timezone.utc) - created).total_seconds() / 3600
    ok = run["conclusion"] == "success" and age_h <= SWEEP_MAX_AGE_HOURS
    return CheckResult(
        name, ok,
        f"latest run {run['conclusion']} {age_h:.1f}h ago ({run['html_url']})",
        remediable=True,
        friendly=(f"Daily refresh: last run finished OK {_ago(age_h)}" if ok else
                  f"Daily refresh: last run finished OK {_ago(age_h)}, should be daily"
                  if run["conclusion"] == "success" else
                  f"Daily refresh: last run was cancelled {_ago(age_h)} (a job ran past its time limit)"
                  if run["conclusion"] == "cancelled" else
                  f"Daily refresh: last run FAILED {_ago(age_h)}"),
        short=f"last run finished OK {_ago(age_h)}",
    )


# ----------------------------------------------------------------------
# Auto-remediation
# ----------------------------------------------------------------------

REMEDIATION_POLL_SECONDS = 30
REMEDIATION_TIMEOUT_MINUTES = 25


def _gh_api(path: str, *, token: str, method: str = "GET",
            payload: dict | None = None) -> dict:
    api = os.environ.get("GITHUB_API_URL", "https://api.github.com")
    req = urllib.request.Request(
        f"{api}{path}",
        data=json.dumps(payload).encode() if payload is not None else None,
        headers={"Authorization": f"Bearer {token}",
                 "Accept": "application/vnd.github+json"},
        method=method,
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        body = r.read()
        return json.loads(body) if body else {}


def remediate_with_sweep() -> tuple[bool, str]:
    """Re-run the refresh sweep and wait for it.

    If a refresh.yml run is already queued/in progress (e.g. the morning
    sweep overlaps this check), wait on that instead of dispatching a
    duplicate. Returns (sweep_succeeded, human-readable description).
    GITHUB_TOKEN-created workflow_dispatch events are exempt from GitHub's
    recursive-trigger guard, so the dispatch fires normally.
    """
    token = os.environ.get("GITHUB_TOKEN")
    repo = os.environ.get("GITHUB_REPOSITORY")
    if not token or not repo:
        return False, "cannot remediate — no GITHUB_TOKEN (local run)"
    wf = f"/repos/{repo}/actions/workflows/refresh.yml"

    run = None
    for status in ("in_progress", "queued"):
        runs = _gh_api(f"{wf}/runs?status={status}&per_page=1",
                       token=token).get("workflow_runs") or []
        if runs:
            run = runs[0]
            logger.info("refresh.yml already %s — waiting on %s",
                        status, run["html_url"])
            break
    if run is None:
        ref = os.environ.get("GITHUB_REF_NAME") or "main"
        _gh_api(f"{wf}/dispatches", token=token, method="POST",
                payload={"ref": ref})
        logger.info("Dispatched refresh.yml on %s — waiting for the run to appear", ref)
        for _ in range(10):
            time.sleep(10)
            runs = _gh_api(f"{wf}/runs?event=workflow_dispatch&per_page=1",
                           token=token).get("workflow_runs") or []
            if runs and runs[0]["status"] != "completed":
                run = runs[0]
                break
        if run is None:
            return False, "dispatched refresh.yml but no run appeared within 100s"

    deadline = time.monotonic() + REMEDIATION_TIMEOUT_MINUTES * 60
    while time.monotonic() < deadline:
        cur = _gh_api(f"/repos/{repo}/actions/runs/{run['id']}", token=token)
        if cur.get("status") == "completed":
            ok = cur.get("conclusion") == "success"
            return ok, f"re-ran refresh sweep → {cur.get('conclusion')} ({cur['html_url']})"
        time.sleep(REMEDIATION_POLL_SECONDS)
    return False, f"refresh sweep still running after {REMEDIATION_TIMEOUT_MINUTES}min ({run['html_url']})"


def run_checks() -> list[CheckResult]:
    """Run every check, isolating failures so one bad table can't hide the rest."""
    results: list[CheckResult] = []

    def _guard(name: str, fn) -> None:
        try:
            results.append(fn())
        except Exception as e:  # noqa: BLE001 — a broken check IS the finding
            results.append(CheckResult(
                name, False, f"check errored: {e}",
                friendly=f"{name}: the check itself couldn't run ({str(e).splitlines()[0][:120]})"))

    engine = sqlalchemy.create_engine(
        os.environ["DATABASE_URL"], pool_size=1, max_overflow=0, pool_recycle=300,
        connect_args={"connect_timeout": 10},
    )
    # Retry the initial connect — a transient connection blip would otherwise
    # error every SQL check at once and email a false ❌ (the same failure
    # mode that killed the gam sweep job on 2026-06-11). After the retry
    # budget, fall through and let the per-check guard report it.
    for _attempt in range(3):
        try:
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            break
        except sqlalchemy.exc.OperationalError as exc:
            if _attempt == 2:
                break
            logger.info("DB connect failed (attempt %d/3): %s — retrying", _attempt + 1, exc)
            time.sleep(15 * (_attempt + 1))
    with engine.connect() as conn:
        for table in ("dv_attention", "dv_ivt"):
            _guard(f"{table} id format", lambda t=table: _check_dv_id_format(conn, t))
            _guard(f"{table} ↔ GAM join", lambda t=table: _check_dv_join_rate(conn, t))
        for name, table, col, days in FRESHNESS_CHECKS:
            _guard(name, lambda n=name, t=table, c=col, d=days:
                   _check_freshness(conn, n, t, c, d))
        for name, table, col, hours in PULLED_AT_CHECKS:
            _guard(name, lambda n=name, t=table, c=col, h=hours:
                   _check_pulled_at(conn, n, t, c, h))
    _guard("refresh sweep run", _check_sweep_workflow)
    return results


# ----------------------------------------------------------------------
# Report
# ----------------------------------------------------------------------

# One ✅ line per source; a source's checks pass or fail together in the email.
SOURCE_GROUPS = [
    ("Magnite", ["magnite_site_daily fresh", "magnite_dsp_daily fresh", "magnite_deal_daily fresh"]),
    ("PubMatic deals", ["pubmatic_deals fresh"]),
    ("GAM programmatic deals", ["gam_pmp_deals fresh"]),
    ("GAM direct campaigns", ["gam_campaigns pulled"]),
    ("Trade Desk (Chumba)", ["ttd_chumba fresh"]),
    ("DoubleVerify attention", ["dv_attention fresh", "dv_attention id format", "dv_attention ↔ GAM join"]),
    ("DoubleVerify invalid traffic", ["dv_ivt fresh", "dv_ivt id format", "dv_ivt ↔ GAM join"]),
    ("OpenSincera", ["opensincera_ecosystem pulled", "opensincera_publishers pulled",
                     "opensincera_adsystems pulled", "opensincera_modules pulled"]),
    ("Stale-deal tracker", ["pmp_last_bid_date updated"]),
    ("Daily refresh", ["refresh sweep run"]),
]


def _ok_lines(results: list[CheckResult]) -> list[str]:
    """✅ lines, one per source. A source with any failing check is left out
    here (its ❌ line names it); checks outside every group get their own line."""
    by_name = {r.name: r for r in results}
    used: set[str] = set()
    out = []
    for label, names in SOURCE_GROUPS:
        members = [by_name[n] for n in names if n in by_name]
        used.update(m.name for m in members)
        if not members or not all(m.ok for m in members):
            continue
        parts = list(dict.fromkeys(m.short for m in members if m.short))
        out.append(f"✅ {label}" + (f" — {'; '.join(parts)}" if parts else ""))
    out += ["✅ " + (r.friendly or f"{r.name}: {r.detail}")
            for r in results if r.ok and r.name not in used]
    return out


def build_report(results: list[CheckResult], today: date,
                 remediation: str | None = None,
                 notes: list[str] | None = None) -> tuple[str, str, bool]:
    """Returns (subject, body, all_ok). `remediation` is a one-line account
    of an auto-remediation attempt; results should then be the re-check.
    `notes` are WARNING/ERROR lines from the latest sweep (sweep_notes()).

    Failures first, in plain English, with what to do; then one ✅ line per
    source; then the sweep's notes. Technical detail only for failures."""
    n_fail = sum(1 for r in results if not r.ok)
    all_ok = n_fail == 0
    n = len(results)
    day = f"{today:%a} {today:%b} {today.day}"
    if all_ok:
        subject = (f"Yield health — ✅ all data up to date ({day})" if not remediation else
                   f"Yield health — ✅ up to date after an automatic re-run ({day})")
    else:
        subject = f"Yield health — ❌ {n_fail} problem{'s' if n_fail != 1 else ''} need a look ({day})"

    lines: list[str] = []
    if all_ok:
        lines += [(f"All {n} checks passed." if n != 1 else "The check passed.")
                  + " The dashboard has current data from every source.", ""]
        if remediation:
            lines += ["The morning refresh didn't finish cleanly, so it was re-run automatically "
                      "and that fixed it.", f"Re-run: {remediation}", ""]
    else:
        lines += [f"{n_fail} of {n} checks failed:", ""]
        lines += ["❌ " + (r.friendly or f"{r.name}: {r.detail}") for r in results if not r.ok]
        lines.append("")
        if remediation:
            lines += [f"Automatic fix tried: {remediation}",
                      "It still fails after today's re-runs, so a person needs to look.", ""]
        lines += ["What to do: re-run the refresh in GitHub (Actions → Refresh cache → "
                  "Run workflow, or `gh workflow run refresh.yml`). If it fails again, "
                  "see docs/handover.md.", "", "Working normally:", ""]
    lines += _ok_lines(results)
    if any(r.name.startswith("dv_") and r.ok for r in results):
        lines += ["", "DoubleVerify data always runs about two days behind the other sources; "
                      "that is expected."]
    if notes:
        lines += ["", "Notes from the refresh (warnings logged by the sweep):"]
        lines += [f"  • {n_}" for n_ in notes]
    if not all_ok:
        lines += ["", "Technical details"]
        lines += [f"  FAIL  {r.name}: {r.detail}" for r in results if not r.ok]
    now_et = datetime.now(ZoneInfo("America/New_York"))
    lines += ["", f"Checked {now_et:%-I:%M %p} ET by health_check.py (yield-dashboard). "
                  "This is the only health email today."]
    return subject, "\n".join(lines), all_ok


# ----------------------------------------------------------------------
# Sweep notes: the sweep jobs no longer email on their own; their
# WARNING/ERROR lines ride along in this one email instead.
# ----------------------------------------------------------------------

_LOG_LINE = re.compile(r"\d{2}:\d{2}:\d{2},\d{3} (WARNING|ERROR) (.+)$")
SWEEP_NOTES_MAX = 12


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):  # noqa: ANN002, ANN003
        return None


def _gh_text(path: str, *, token: str) -> str:
    """GET a GitHub endpoint that answers with a redirect to plain text (job
    logs). The redirect target is a signed URL, fetched without our token."""
    api = os.environ.get("GITHUB_API_URL", "https://api.github.com")
    req = urllib.request.Request(f"{api}{path}", headers={
        "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"})
    try:
        with urllib.request.build_opener(_NoRedirect).open(req, timeout=30) as r:
            return r.read().decode(errors="replace")
    except urllib.error.HTTPError as e:
        if e.code not in (301, 302, 303, 307, 308):
            raise
        with urllib.request.urlopen(e.headers["Location"], timeout=60) as r:
            return r.read().decode(errors="replace")


def parse_sweep_log(job: str, log: str) -> list[str]:
    out = []
    for line in log.splitlines():
        m = _LOG_LINE.search(line)
        if m and "Sweep alert" not in m.group(2):
            msg = m.group(2).strip()
            out.append(f"{job}: {msg[:200]}{'…' if len(msg) > 200 else ''}")
    return out


def sweep_notes() -> list[str]:
    """WARNING/ERROR lines from the latest completed refresh.yml run, one per
    distinct message, capped. Empty when there's no token or anything fails."""
    token = os.environ.get("GITHUB_TOKEN")
    repo = os.environ.get("GITHUB_REPOSITORY")
    if not token or not repo:
        return []
    try:
        runs = _gh_api(f"/repos/{repo}/actions/workflows/refresh.yml/runs"
                       "?status=completed&per_page=1", token=token).get("workflow_runs") or []
        if not runs:
            return []
        jobs = _gh_api(f"/repos/{repo}/actions/runs/{runs[0]['id']}/jobs?per_page=50",
                       token=token).get("jobs") or []
        notes: list[str] = []
        for job in jobs:
            notes += parse_sweep_log(job["name"], _gh_text(
                f"/repos/{repo}/actions/jobs/{job['id']}/logs", token=token))
    except Exception as exc:  # noqa: BLE001 — notes are a nicety, never block the verdict
        logger.warning("Could not read the sweep's log (%s) — sending without notes", exc)
        return []
    notes = list(dict.fromkeys(notes))
    if len(notes) > SWEEP_NOTES_MAX:
        extra = len(notes) - SWEEP_NOTES_MAX
        notes = notes[:SWEEP_NOTES_MAX] + [f"…and {extra} more in the run log"]
    return notes


# ----------------------------------------------------------------------
# One email per day
# ----------------------------------------------------------------------

def _et_today() -> date:
    return datetime.now(ZoneInfo("America/New_York")).date()


def _mail_log(sql: str, **params) -> list:
    engine = sqlalchemy.create_engine(os.environ["DATABASE_URL"], pool_size=1, max_overflow=0,
                                      connect_args={"connect_timeout": 10})
    try:
        with engine.begin() as conn:
            conn.execute(text(
                "CREATE TABLE IF NOT EXISTS health_mail_log ("
                " day date PRIMARY KEY, sent_at timestamptz NOT NULL, ok boolean NOT NULL)"))
            res = conn.execute(text(sql), params)
            return list(res) if res.returns_rows else []
    finally:
        engine.dispose()


def claim_todays_email(ok: bool) -> bool:
    """Atomically claim today's (ET) one health email. True = this run sends.
    Two runs started together can't both win. Fails open (True) when the DB
    can't be reached: a duplicate beats silence."""
    try:
        return bool(_mail_log(
            "INSERT INTO health_mail_log (day, sent_at, ok) VALUES (:d, now(), :ok) "
            "ON CONFLICT (day) DO NOTHING RETURNING day", d=_et_today(), ok=ok))
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not check today's mail log (%s) — sending anyway", exc)
        return True


def release_todays_email() -> None:
    """Undo the claim when the send failed, so a later run can still send."""
    try:
        _mail_log("DELETE FROM health_mail_log WHERE day = :d", d=_et_today())
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not release today's mail claim (%s)", exc)


# Runs at or after this ET hour are the day's last attempt (the 09:45 ET
# Logic App run and the 18:00 UTC dead-man cron). Earlier runs hold back a
# failure a later run can still fix. Logic Apps fire on time, so the clock is
# safe here; a drifting GitHub cron only makes a run later, i.e. final.
FINAL_ATTEMPT_HOUR_ET = int(os.environ.get("HEALTH_FINAL_HOUR_ET") or 9)


def is_final_attempt(now: datetime | None = None) -> bool:
    now = now or datetime.now(timezone.utc)
    return now.astimezone(ZoneInfo("America/New_York")).hour >= FINAL_ATTEMPT_HOUR_ET


def hold_for_retry(results: list[CheckResult], final: bool) -> bool:
    """True = say nothing yet: something failed, every failure is one a sweep
    re-run can fix, and a later run today will try again. Failures a re-run
    can't fix (id format, join rate) are reported at once."""
    failing = [r for r in results if not r.ok]
    return bool(failing) and not final and all(r.remediable for r in failing)


def should_send(all_ok: bool, only_failures: bool) -> bool:
    """Whether this run's verdict is worth an email at all. Failures always
    are; a green day is unless HEALTH_DIGEST_ONLY_FAILURES. Separately, only
    the first run of the day that wants to send actually does
    (claim_todays_email): later runs re-check and remediate silently."""
    return (not all_ok) or not only_failures


def send_via_agentmail(api_key: str, inbox_id: str, to: list[str],
                       subject: str, body: str) -> dict:
    """Same outbound pattern as betting_daily_update.send_via_agentmail."""
    req = urllib.request.Request(
        f"{AGENTMAIL_BASE}/inboxes/{inbox_id}/messages/send",
        data=json.dumps({"to": to, "subject": subject, "text": body}).encode(),
        headers={"Authorization": f"Bearer {api_key}",
                 "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise RuntimeError(
            f"agentmail.to send failed: HTTP {e.code} {e.reason} :: "
            f"{e.read().decode(errors='replace')}"
        ) from e


# ----------------------------------------------------------------------
# Entry point
# ----------------------------------------------------------------------

def main(argv: list[str]) -> int:
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    dry_run = "--dry-run" in argv

    results = run_checks()

    # Auto-remediate, then re-check once: a stale table or failed sweep
    # (the *remediable* checks) re-runs refresh.yml. Code-level failures
    # (id format, join rate) skip straight to the report. Never loops.
    remediation = None
    remediate_enabled = (os.environ.get("HEALTH_AUTO_REMEDIATE") or "1").lower() \
        not in ("0", "false", "no")
    if not dry_run and remediate_enabled:
        notes: list[str] = []
        failing_before = {r.name for r in results if not r.ok}
        if any(not r.ok and r.remediable for r in results):
            _, note = remediate_with_sweep()
            notes.append(note)
        if notes:
            results = run_checks()
            recovered = failing_before - {r.name for r in results if not r.ok}
            if recovered:
                notes.append(f"recovered: {', '.join(sorted(recovered))}")
            remediation = "; ".join(notes)

    notes = [] if dry_run else sweep_notes()
    subject, body, all_ok = build_report(
        results, _et_today(), remediation=remediation, notes=notes)

    print(subject)
    print(body)

    only_failures = (os.environ.get("HEALTH_DIGEST_ONLY_FAILURES") or "").lower() \
        in ("1", "true", "yes")
    if dry_run:
        logger.info("--dry-run: not sending")
    elif hold_for_retry(results, is_final_attempt()):
        logger.info("Still failing but fixable; the %d:45 ET run will retry and report — "
                    "not sending yet", FINAL_ATTEMPT_HOUR_ET)
    elif not should_send(all_ok, only_failures):
        logger.info("Green and HEALTH_DIGEST_ONLY_FAILURES is set — not sending")
    elif not claim_todays_email(all_ok):
        logger.info("Today's health email already went out — not sending another")
    else:
        to = [a.strip() for a in
              (os.environ.get("HEALTH_DIGEST_TO") or DEFAULT_RECIPIENT).split(",")
              if a.strip()]
        import adops_mail
        import graph_mail
        sent = False
        try:
            # reporting@newsweek.com (Graph) first, then the AdOps mail flow (adops@), then agentmail.
            if graph_mail.enabled():
                try:
                    graph_mail.send_mail(to, subject, text=body)
                    logger.info("Sent to %s via %s (Graph)", to, graph_mail.mailbox())
                    sent = True
                except Exception as e:  # noqa: BLE001 — fall back to the flow / agentmail
                    logger.warning("Graph send failed (%s) — falling back", e)
            if not sent and adops_mail.configured():
                try:
                    adops_mail.send(to, subject, body)
                    logger.info("Sent to %s via the AdOps mail flow (from adops@)", to)
                    sent = True
                except Exception as e:  # noqa: BLE001 — fall back to agentmail
                    logger.warning("AdOps mail flow failed (%s) — falling back to agentmail", e)
            if not sent:
                resp = send_via_agentmail(
                    os.environ["AGENTMAIL_API_KEY"], os.environ["AGENTMAIL_INBOX_ID"],
                    to, subject, body,
                )
                logger.info("Sent to %s: %s", to, resp.get("message_id") or resp)
        except Exception:
            release_todays_email()
            raise

    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
