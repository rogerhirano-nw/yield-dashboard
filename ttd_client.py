"""Pull TTD (The Trade Desk) scheduled report CSVs from the
newsweek@agentmail.to inbox.

TTD sends a notification email when a scheduled report is ready.
The body contains a pre-signed download link valid for 30 days.
This module polls agentmail for the notification, extracts and
decodes the download URL (which may be wrapped in Microsoft
Outlook safelinks), downloads the CSV, and returns a DataFrame.

Email format (subject):
    Report Available: <report_name> - <schedule_name>
    e.g. "Report Available: Luckyland Casino TTD Newsweek MonthtoDate report v3 - ..."
Sender: noreply@thetradedesk.com

The download URL in the body is either:
    • A direct TTD URL:
        https://desk.thetradedesk.com/reports/view/<exec_id>?d=<partner>&s=<sig>&t=<ts>
    • Or the same URL wrapped in Microsoft safelinks:
        https://*.safelinks.protection.outlook.com/?url=<encoded-ttd-url>&...

The signed URL is valid 30 days and serves the CSV directly
(Content-Type: text/csv or application/octet-stream).

agentmail.to API (no SDK — plain urllib HTTP), same auth pattern as
dv_attention_client.py.
"""
from __future__ import annotations

import io
import json
import logging
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Sequence

import pandas as pd

logger = logging.getLogger(__name__)

AGENTMAIL_BASE = "https://api.agentmail.to/v0"

# Match any TTD report-available notification.  The full subject
# includes the report name and schedule; we only need a stable prefix.
TTD_SUBJECT_NEEDLE        = "Report Available: Luckyland Casino TTD"
# Match the CAMPAIGN, not the report name.  TTD replaced the Chumba schedule on
# ~2026-09-06 ("Newsweek Automated report VGW Chumba Casino" -> "Newsweek Chumba
# Casino Performance report"); the old full-name needle stopped matching and the
# sweep silently re-pulled the same frozen report for 12 days.  A campaign-level
# needle survives a schedule rename, which is the recurring failure mode here
# (Luckyland drifted to "MonthtoDate v3" the same way).
CHUMBA_SUBJECT_NEEDLE     = "Chumba"
TTD_SENDER_DOMAIN         = "thetradedesk.com"

# Extract the TTD report URL from an email body.  Two cases:
#   1. Safelinks wrapper  →  capture the encoded inner URL from ?url=
#   2. Bare TTD URL       →  match directly
_SAFELINKS_RE = re.compile(
    r'https://[^\s<>"]*safelinks\.protection\.outlook\.com/\?url=([^&\s<>"]+)',
    re.I,
)
_TTD_URL_RE = re.compile(
    r'https://desk\.thetradedesk\.com/reports/view/\d+[^\s<>"]*',
    re.I,
)

# TTD column names → snake_case DB columns.
# Covers the columns commonly present in a display+video delivery report.
# Unknown columns are auto-converted to snake_case by _snake().
COLUMN_MAP: dict[str, str] = {
    # Time
    "Date":                          "date",
    # Advertiser
    "Advertiser":                    "advertiser",
    "AdvertiserName":                "advertiser",
    "Advertiser ID":                 "advertiser_id",
    "AdvertiserId":                  "advertiser_id",
    # Campaign / IO
    "Campaign":                      "campaign",
    "CampaignName":                  "campaign",
    "Campaign ID":                   "campaign_id",
    "CampaignId":                    "campaign_id",
    # Ad Group
    "Ad Group":                      "ad_group",
    "AdGroupName":                   "ad_group",
    "Ad Group ID":                   "ad_group_id",
    "AdGroupId":                     "ad_group_id",
    # Supply
    "Supply Vendor":                 "supply_vendor",
    "SupplyVendor":                  "supply_vendor",
    "Site":                          "site",
    "Domain":                        "domain",
    # Delivery
    "Impressions":                   "impressions",
    "Clicks":                        "clicks",
    "CTR":                           "ctr",
    "Frequency":                     "frequency",
    "Reach":                         "reach",
    # Spend — generic TTD export names and the Luckyland advertiser-currency variants
    "Spend (USD)":                   "spend_usd",
    "Total Spend (USD)":             "spend_usd",
    "Media Spend (USD)":             "media_spend_usd",
    "Data Spend (USD)":              "data_spend_usd",
    "Fee Spend (USD)":               "fee_spend_usd",
    "Advertiser Cost (Adv Currency)": "spend_usd",
    "Advertiser Cost (USD)":          "spend_usd",
    "Media Cost (Adv Currency)":      "media_spend_usd",
    "Media Cost (USD)":               "media_spend_usd",
    "Advertiser Currency Code":       "advertiser_currency_code",
    # Deal
    "Deal ID":                       "deal_id",
    # The replacement Chumba report's name for the deal/line-item string.
    "Inventory Contract":            "deal_name",
    # CPM / CPC
    "eCPM (USD)":                    "ecpm_usd",
    "CPM (USD)":                     "ecpm_usd",
    "CPC (USD)":                     "cpc_usd",
    # Video
    "Video Completions":             "video_completions",
    "Video Completion Rate":         "vcr",
    "Video Views":                   "video_views",
    "25% Video Complete":            "video_q1",
    "50% Video Complete":            "video_q2",
    "75% Video Complete":            "video_q3",
    "100% Video Complete":           "video_complete",
    # Viewability
    "Viewability Rate":              "viewability_rate",
    "Viewable Impressions":          "viewable_impressions",
    "Measurable Impressions":        "measurable_impressions",
    # Conversions (acquisition)
    "Attributed Conversions":        "attributed_conversions",
    "Click Attributed Conversions":  "click_conversions",
    "View Attributed Conversions":   "view_conversions",
    "Total Attributed Revenue (USD)": "attributed_revenue_usd",
    "Revenue Per Conversion":        "revenue_per_conversion",
    # Media type / format
    "Media Type":                    "media_type",
    "Format":                        "format",
    "Creative Size":                 "creative_size",
    # The replacement Chumba report carries the size as its own column
    # ("320x50") instead of only inside the creative name.
    "Ad Format":                     "creative_size",
    "Creative":                      "creative",
    "Creative ID":                   "creative_id",
    # Device / geo
    "Device Type":                   "device_type",
    "Country":                       "country",
    "Region":                        "region",
    # Report metadata
    "Report Schedule":               "report_schedule",
    "Report Type":                   "report_type",
    # VGW Chumba Casino per-pixel conversion columns (pixel 01 = registrations,
    # pixel 03 = FTPs).  Named so "cpa" never matches the "conversion" filter in
    # parse_ttd_csv → attributed_conversions won't accidentally sum CPA values.
    "01 - Total Click + View Conversions":                "conversions_pixel_01",
    "03 - Total Click + View Conversions":                "conversions_pixel_03",
    "01 - Total Click + View Conversions CPA (Adv Currency)": "cpa_pixel_01_usd",
    "03 - Total Click + View Conversions CPA (Adv Currency)": "cpa_pixel_03_usd",
    # Luckyland IdentityAlliance per-pixel conversion columns.  The "Purchase"
    # pixel is the authoritative acquisition KPI; "First Purchase" is a
    # sub-event.  Both are mapped explicitly so they don't collide with the
    # "conversion" auto-sum in parse_ttd_csv.
    "usergenLLC Purchase [IdentityAlliance] - Total Click + View Conversions":
        "conversions_ia_purchase",
    "usergenLLC First Purchase [IdentityAlliance] - Total Click + View Conversions":
        "conversions_ia_first_purchase",
    # VGW Chumba per-pixel columns in the replacement report (2026-09-06 →).
    # Mapped separately so the "conversion" auto-sum can never add them up: the
    # two First Purchase columns are ONE pixel under two attribution models
    # (IdentityAlliance vs …WithHousehold), so summing counts FTPs twice.
    # Exactly one is the CPA KPI, designated via `primary_conv_col` — note the
    # Registered pixel reads 0 on every row of this report, so which pixel and
    # which attribution model to grade on is an owner decision, not a default.
    "usergenChumba Registered TDID & UID2 - ghjdk2k - IdentityAlliance - Total Click + View Conversions":
        "conversions_registered",
    "usergenChumba First Purchase TDID & UID2 - udkazz3 - IdentityAlliance - Total Click + View Conversions":
        "conversions_first_purchase",
    "usergenChumba First Purchase TDID & UID2 - udkazz3 - IdentityAllianceWithHousehold - Total Click + View Conversions":
        "conversions_first_purchase_household",
}

_NON_ALPHANUM = re.compile(r"[^a-z0-9]+")


def _snake(col: str) -> str:
    """Convert an arbitrary column header to snake_case."""
    s = col.lower().strip()
    s = _NON_ALPHANUM.sub("_", s)
    return s.strip("_")


def _api_get(path: str, *, api_key: str, raw: bool = False):
    url = f"{AGENTMAIL_BASE}{path}"
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Accept": "application/json" if not raw else "*/*",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            content = r.read()
            return content if raw else json.loads(content)
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(
            f"agentmail.to GET {url} failed: HTTP {e.code} {e.reason} :: {body[:500]}"
        ) from e


# agentmail has used more than one name for a message's timestamp; try them in
# order rather than depending on a single guessed key, and say so loudly if none
# of them parse — an all-empty sort key turns "newest first" into "whatever order
# the API returned" without any error.  (`sent_at` is what it actually returns
# today; this is defensiveness, not a fix for a live bug.)
_TS_KEYS = ("sent_at", "received_at", "created_at", "timestamp", "date", "updated_at")


def _msg_ts(m: dict) -> str:
    for k in _TS_KEYS:
        v = m.get(k)
        if v:
            return str(v)
    return ""


def _messages_from(raw) -> list[dict]:
    if isinstance(raw, dict):
        return raw.get("messages") or raw.get("data") or []
    return raw or []


# A listing returns one page of at most `limit` messages.  Reading only that
# page silently caps the window: on 2026-11-12 every scan came back with exactly
# 100 Chumba matches (= the limit) and never surfaced the fresh report that had
# been mailed in that day, while the pull kept loading the 11-05 forward.
# Follow `next_page_token` so the newest-first sort sees every match.
_MAX_PAGES = 20


def _list_all_pages(path: str, *, api_key: str, label: str = "") -> list[dict]:
    raw = _api_get(path, api_key=api_key)
    messages = list(_messages_from(raw))
    pages = 1
    while isinstance(raw, dict) and raw.get("next_page_token") and pages < _MAX_PAGES:
        token = urllib.parse.quote(str(raw["next_page_token"]), safe="")
        raw = _api_get(f"{path}&page_token={token}", api_key=api_key)
        messages.extend(_messages_from(raw))
        pages += 1
    if pages > 1:
        logger.info("agentmail: %s listing read %d page(s), %d message(s)",
                    label, pages, len(messages))
    if isinstance(raw, dict) and raw.get("next_page_token"):
        logger.warning("agentmail: %s listing stopped at %d pages with more remaining",
                       label, _MAX_PAGES)
    return messages


def _log_unmatched_ttd_senders(messages: list[dict], subject_needle: str) -> None:
    """Log the subjects of TTD-sent mail that did NOT match the needle.

    This is the tell for a renamed report schedule.  Without it the sweep just
    keeps re-downloading the newest *still-matching* notification and reports
    "N rows written" every day, which is exactly how the Chumba feed sat frozen
    from 2026-09-06 to 2026-09-17 while the campaign was still delivering.
    Only mail from TTD's own sender domain is logged, so this never prints
    unrelated inbox subjects.
    """
    others = sorted({
        (m.get("subject") or "").strip()
        for m in messages
        if TTD_SENDER_DOMAIN in str(m.get("from") or m.get("sender") or "").lower()
        and subject_needle.lower() not in (m.get("subject") or "").lower()
    })
    if others:
        logger.warning(
            "agentmail: %d TTD sender message(s) do NOT match needle %r — "
            "has the report schedule been renamed? subjects=%r",
            len(others), subject_needle, others[:10],
        )


def list_ttd_messages(
    api_key: str,
    inbox_id: str,
    limit: int = 100,
    *,
    subject_needle: str = TTD_SUBJECT_NEEDLE,
) -> list[dict]:
    """List recent messages whose subject contains *subject_needle*.

    Asks agentmail to filter by subject server-side (the same `subject=` param
    both DV clients use) so the window is *limit* MATCHING messages rather than
    the last *limit* messages of the whole inbox.  That distinction is the bug
    this fixes: the inbox takes two DV reports every day, so a whole-inbox
    window of 50 covers barely a fortnight — the live Chumba report's matches
    decayed 7 → 6 → 4 → 2 → 0 over 2026-09-06..17 purely by ageing out.

    Falls back to an unfiltered scan if the filtered call yields nothing (the
    filter is an optimization, never a hard dependency — `subject_needle` is
    re-checked client-side either way).  The unauthenticated folder, where
    forwarded reports land when the sender isn't whitelisted, is ALWAYS scanned
    too and merged in — see the comment below.
    """
    subject_enc = urllib.parse.quote(subject_needle, safe="")
    base = f"/inboxes/{inbox_id}/messages?limit={limit}"
    unauth = f"{base}&include_unauthenticated=true"

    def _scan(chain) -> tuple[list[dict], list[dict]]:
        """First listing in *chain* that yields a needle match wins."""
        seen: list[dict] = []
        for path, label in chain:
            try:
                messages = _list_all_pages(path, api_key=api_key, label=label)
            except Exception as exc:  # noqa: BLE001 — a filter the API rejects must not be fatal
                logger.warning("agentmail %s listing failed (%s) — trying next", label, exc)
                continue
            seen = messages or seen
            matches = [m for m in messages
                       if subject_needle.lower() in (m.get("subject") or "").lower()]
            logger.info(
                "agentmail: %s scan of %d message(s); %d match needle %r",
                label, len(messages), len(matches), subject_needle,
            )
            if matches:
                return matches, seen
        return [], seen

    # The unauthenticated folder is scanned EVERY time, not only as a last
    # resort: a report forwarded by hand lands there, and the authenticated
    # listing always holds older matches (the daily automated forwards), so a
    # "fallback only" scan never looked — the 2026-11-12 manual forward of the
    # fresh Chumba report sat unseen through three refreshes.  Both sets are
    # merged and the caller picks the newest by timestamp.
    auth_matches, auth_seen = _scan((
        (f"{base}&subject={subject_enc}", "subject-filtered"),
        (base, "unfiltered"),
    ))
    unauth_matches, unauth_seen = _scan((
        (f"{unauth}&subject={subject_enc}", "unauthenticated subject-filtered"),
        (unauth, "unauthenticated"),
    ))
    # The console's "All" view also covers spam/blocked mail.  An API that
    # rejects these flags just fails this listing (logged, non-fatal).
    allf = f"{unauth}&include_spam=true&include_blocked=true"
    all_matches, _ = _scan((
        (f"{allf}&subject={subject_enc}", "all-folders subject-filtered"),
    ))
    unauth_matches = unauth_matches + all_matches

    # Arrival diagnostic: the newest messages in the whole inbox, as
    # (time, sender DOMAIN, needle-in-subject).  Subjects and full addresses are
    # never logged — the Actions logs are public.  This is what tells "the
    # report was never delivered" apart from "it arrived under a subject we
    # don't match" (2026-11-12: three hand-sent reports never surfaced).
    try:
        recent = _messages_from(_api_get(f"{unauth}", api_key=api_key))
        recent = sorted(recent, key=_msg_ts, reverse=True)[:8]
        logger.info("agentmail: newest inbox messages (time, sender domain, has needle): %r", [
            (_msg_ts(m),
             str(m.get("from") or m.get("sender") or "").rsplit("@", 1)[-1].strip(" >\"'").lower(),
             subject_needle.lower() in (m.get("subject") or "").lower())
            for m in recent
        ])
    except Exception as exc:  # noqa: BLE001 — diagnostic only
        logger.warning("agentmail: arrival diagnostic failed (%s)", exc)

    merged: list[dict] = []
    ids: set = set()
    for m in auth_matches + unauth_matches:
        key = m.get("id") or m.get("message_id") or id(m)
        if key not in ids:
            ids.add(key)
            merged.append(m)
    if merged:
        return merged

    _log_unmatched_ttd_senders(unauth_seen or auth_seen, subject_needle)
    return []


def get_message_detail(api_key: str, inbox_id: str, message_id: str) -> dict:
    encoded = urllib.parse.quote(message_id, safe="")
    return _api_get(f"/inboxes/{inbox_id}/messages/{encoded}", api_key=api_key)


def extract_ttd_download_url(body: str) -> str | None:
    """Extract the TTD report download URL from the email body.

    Handles two cases:
    1. Safelinks-wrapped: decode the `url=` parameter.
    2. Bare TTD URL: match directly.

    Returns the raw TTD URL, or None if not found.
    """
    # Case 1: safelinks wrapper — the URL is percent-encoded in the ?url= param.
    m = _SAFELINKS_RE.search(body)
    if m:
        encoded = m.group(1)
        # Unquote once; safelinks encodes `%` as `%25` in some clients
        decoded = urllib.parse.unquote(encoded)
        # Verify it's actually a TTD URL after decoding
        if "thetradedesk.com" in decoded:
            logger.debug("Extracted TTD URL via safelinks decode: %s", decoded[:80])
            return decoded

    # Case 2: bare TTD URL in body
    m2 = _TTD_URL_RE.search(body)
    if m2:
        url = m2.group(0)
        logger.debug("Extracted bare TTD URL: %s", url[:80])
        return url

    return None


def download_ttd_csv(url: str) -> bytes:
    """Download the CSV from a TTD signed report URL.

    TTD's signed /reports/view/{id}?s=... URL serves the CSV directly
    (Content-Type: text/csv or application/octet-stream).  The link
    is valid for 30 days from the notification email.
    """
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "yield-dashboard/ttd-report-client"},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            ct = r.headers.get("Content-Type", "")
            content = r.read()
            logger.debug(
                "TTD download: %d bytes, Content-Type: %s", len(content), ct
            )
            if "text/html" in ct.lower() and len(content) < 50_000:
                # Likely a login page; log a snippet to help debug
                snippet = content[:500].decode("utf-8", errors="replace")
                raise RuntimeError(
                    f"TTD URL returned HTML (likely requires authentication). "
                    f"Snippet: {snippet!r}"
                )
            return content
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(
            f"TTD CSV download failed: HTTP {e.code} {e.reason} :: {body[:300]}"
        ) from e


def _execution_id_from_url(url: str) -> str | None:
    """Extract the ScheduleExecutionId from a TTD report URL.
    e.g. .../reports/view/202866221?... → '202866221'
    """
    m = re.search(r"/reports/view/(\d+)", url)
    return m.group(1) if m else None


def parse_ttd_csv(
    content: bytes,
    execution_id: str | None = None,
    primary_conv_col: str | Sequence[str] | None = None,
) -> pd.DataFrame:
    """Parse a TTD report (CSV or XLSX) into a DataFrame with standardized columns.

    TTD serves reports as XLSX (ZIP magic bytes PK\\x03\\x04) or plain CSV.
    Applies COLUMN_MAP for known columns; auto-converts unknown columns
    to snake_case.  Date and numeric columns are coerced.

    `primary_conv_col` — the **pre-rename** TTD column name (or several
    candidates, tried in order) that is the single
    authoritative conversion KPI for this campaign (e.g.
    ``"usergenLLC Purchase [IdentityAlliance] - Total Click + View Conversions"``
    for Luckyland, ``"01 - Total Click + View Conversions"`` for Chumba).
    When provided and present in the report, its post-rename value is copied to
    ``attributed_conversions`` instead of auto-summing all conversion columns.
    Falls back to the auto-sum when the column is absent (e.g. a future report
    that drops the pixel).
    """
    # Detect XLSX by ZIP magic bytes — TTD currently serves Excel
    if content[:4] == b"PK\x03\x04":
        df = pd.read_excel(io.BytesIO(content), sheet_name=0, engine="openpyxl")
    else:
        text = content.decode("utf-8-sig", errors="replace")
        df = pd.read_csv(io.StringIO(text))

    # Rename using COLUMN_MAP, then snake-case unknowns
    rename = {}
    for col in df.columns:
        rename[col] = COLUMN_MAP.get(col) or _snake(col)
    df = df.rename(columns=rename)

    # Drop fully-empty columns that sometimes appear at the CSV tail
    df = df.dropna(how="all", axis=1)

    # Date coercion
    if "date" in df.columns:
        df["date"] = pd.to_datetime(df["date"], errors="coerce").dt.date
        df = df.dropna(subset=["date"])

    # Numeric coercion for everything that isn't clearly a string identity column
    _str_cols = {"date", "advertiser", "campaign", "ad_group", "supply_vendor",
                 "site", "domain", "media_type", "format", "creative",
                 "creative_size", "device_type", "country", "region",
                 "advertiser_id", "campaign_id", "ad_group_id", "creative_id",
                 "report_schedule", "report_type", "advertiser_currency_code",
                 "deal_id"}
    for col in df.columns:
        if col not in _str_cols:
            coerced = pd.to_numeric(df[col], errors="coerce")
            # Only replace if the coercion didn't introduce NaN where there
            # were real non-numeric values (e.g. string identity columns that
            # didn't make it into _str_cols).
            if coerced.notna().sum() > 0 or df[col].isna().all():
                df[col] = coerced

    # ── Derived columns ───────────────────────────────────────────────────
    # attributed_conversions: use the single authoritative column when
    # primary_conv_col is specified (post-rename lookup), otherwise fall back
    # to summing all "*conversion*" columns.  The auto-sum is wrong for
    # Luckyland (sums 4 pixel columns) and Chumba (sums pixel_01 + pixel_03)
    # — only the designated acquisition pixel is the campaign KPI.
    if "attributed_conversions" not in df.columns:
        # `primary_conv_col` may be a single name or several candidates — a
        # campaign's report gets replaced and renames its pixel columns, so the
        # candidates let one campaign span that changeover (Chumba's pixel went
        # from "01 - …" to "usergenChumba Registered …" on 2026-09-06).  First
        # candidate present in the report wins.
        candidates = (
            [primary_conv_col] if isinstance(primary_conv_col, str)
            else list(primary_conv_col or [])
        )
        resolved_all = [COLUMN_MAP.get(c, _snake(c)) for c in candidates]
        resolved = next((r for r in resolved_all if r in df.columns), None)
        if resolved:
            df["attributed_conversions"] = (
                pd.to_numeric(df[resolved], errors="coerce").fillna(0).astype(int)
            )
        else:
            if candidates:
                logger.warning(
                    "none of primary_conv_col %r (→ %r) are in the report's "
                    "columns — falling back to the conversion auto-sum, which "
                    "may double-count pixels",
                    candidates, resolved_all,
                )
            conv_cols = [c for c in df.columns
                         if "conversion" in c and c not in _str_cols]
            if conv_cols:
                df["attributed_conversions"] = (
                    df[conv_cols]
                    .apply(pd.to_numeric, errors="coerce")
                    .fillna(0)
                    .sum(axis=1)
                    .astype(int)
                )

    # media_type: derive from ad_group name when not present.
    # Luckyland ad groups follow LC_ACQ_TTD_US_{Display|Video}_...
    if "media_type" not in df.columns and "ad_group" in df.columns:
        def _mt(ag: str) -> str:
            ag_upper = str(ag).upper()
            if "_VIDEO_" in ag_upper or ag_upper.endswith("_VIDEO"):
                return "Video"
            return "Display"
        df["media_type"] = df["ad_group"].map(_mt)

    if execution_id:
        df["_execution_id"] = execution_id

    return df


def _fetch_attachment(api_key: str, inbox_id: str, thread_id: str, attachment_id: str) -> bytes:
    """Download one attachment (same endpoint the DV clients use): the threads
    attachment call returns JSON with a pre-signed CDN `download_url`."""
    meta = _api_get(
        f"/inboxes/{inbox_id}/threads/{thread_id}/attachments/{attachment_id}",
        api_key=api_key,
    )
    dl = (meta.get("download_url") or meta.get("url")) if isinstance(meta, dict) else None
    if not dl:
        raise RuntimeError("no download_url in attachment response")
    with urllib.request.urlopen(urllib.request.Request(dl), timeout=60) as r:
        return r.read()


def _report_from_attachment(
    api_key: str,
    inbox_id: str,
    msg: dict,
    detail: dict,
    *,
    primary_conv_col: str | Sequence[str] | None = None,
) -> tuple[pd.DataFrame, dict]:
    """Parse the first .xlsx/.csv attachment of *msg* as a TTD report."""
    atts = msg.get("attachments") or detail.get("attachments") or []
    thread_id = str(msg.get("thread_id") or detail.get("thread_id") or "").strip()
    msg_id = msg.get("id") or msg.get("message_id") or ""
    for att in atts:
        fn = (att.get("filename") or att.get("name") or "").lower()
        att_id = att.get("id") or att.get("attachment_id") or ""
        if not fn.endswith((".xlsx", ".csv")) or not att_id or not thread_id:
            continue
        exec_id = f"attachment-{str(att_id)[:16]}"
        try:
            content = _fetch_attachment(api_key, inbox_id, thread_id, att_id)
            df = parse_ttd_csv(content, execution_id=exec_id,
                               primary_conv_col=primary_conv_col)
        except Exception as exc:  # noqa: BLE001
            logger.warning("TTD report attachment %s on msg %s failed: %s",
                           fn, msg_id, exc)
            continue
        logger.info("Parsed %d rows from TTD report attachment %s (msg %s)",
                    len(df), fn, msg_id)
        return df, {
            "message_id":   msg_id,
            "subject":      msg.get("subject") or "",
            "received_at":  _msg_ts(msg),
            "execution_id": exec_id,
            "download_url": None,
        }
    return pd.DataFrame(), {}


def pull_ttd(
    api_key: str,
    inbox_id: str,
    *,
    subject_needle: str = TTD_SUBJECT_NEEDLE,
    primary_conv_col: str | Sequence[str] | None = None,
) -> tuple[pd.DataFrame, dict]:
    """End-to-end: poll inbox for latest TTD report notification matching
    *subject_needle*, extract the download URL, download the CSV, and parse it.

    Returns (df, meta) where meta includes execution_id, subject,
    and received_at.  Empty DataFrame if no matching message found
    or download fails.

    `primary_conv_col` is forwarded to `parse_ttd_csv` — see its docstring.
    """
    import graph_mail
    use_graph = graph_mail.enabled()  # reporting@newsweek.com instead of agentmail
    if use_graph:
        messages = graph_mail.list_messages(subject_needle, limit=100)
    else:
        messages = list_ttd_messages(api_key, inbox_id, subject_needle=subject_needle)
        # A thread pinned by id (TTD_THREAD_ID) is fetched directly: on 2026-11-12
        # a hand-sent report showed in the console's "All" view but in no listing
        # the API returned, so the only way to reach it was by its thread id.
        pinned = os.environ.get("TTD_THREAD_ID", "").strip()
        if pinned:
            try:
                th = _api_get(f"/inboxes/{inbox_id}/threads/{urllib.parse.quote(pinned, safe='')}",
                              api_key=api_key)
                tmsgs = _messages_from(th)
                for tm in tmsgs:
                    tm.setdefault("thread_id", pinned)
                logger.info("agentmail: pinned thread %s has %d message(s), attachments=%r",
                            pinned, len(tmsgs),
                            [a.get("filename") for tm in tmsgs for a in (tm.get("attachments") or [])])
                # Put the pinned thread's messages first, newest first.
                messages = sorted(tmsgs, key=_msg_ts, reverse=True) + list(messages or [])
            except Exception as exc:  # noqa: BLE001
                logger.warning("agentmail: pinned thread %s fetch failed: %s", pinned, exc)
    if not messages:
        return pd.DataFrame(), {}

    # Newest first.  Log the shortlist: when the pull lands on a stale report,
    # this is what says whether a fresher one was even in the inbox — and on
    # 2026-09-17 it's what proved the replacement report never arrives here at
    # all (every candidate was the same daily FORWARD of a July single-run
    # report, newest 09-06, after which the forwarding stopped too).
    messages.sort(key=_msg_ts, reverse=True)
    if not _msg_ts(messages[0]):
        logger.warning(
            "agentmail: no recognizable timestamp on these messages (keys=%r) — "
            "'newest first' is not ordering anything; add the right key to _TS_KEYS",
            sorted(messages[0].keys()),
        )
    logger.info(
        "TTD candidates, newest first: %r",
        [(_msg_ts(m), (m.get("subject") or "")[:110]) for m in messages[:6]],
    )

    for m in messages:
        msg_id = m.get("id") or m.get("message_id") or ""
        subj   = m.get("subject") or ""

        # Fetch full message to get the body (list response may be truncated)
        try:
            if use_graph:
                body = graph_mail.message_text(msg_id)
            else:
                detail = get_message_detail(api_key, inbox_id, msg_id)
                body = detail.get("text") or detail.get("body") or ""
                if not body:
                    # Fall back to HTML body, strip tags
                    html = detail.get("html") or ""
                    body = re.sub(r"<[^>]+>", " ", html)
        except Exception as exc:
            logger.warning("Could not fetch TTD message detail %s: %s", msg_id, exc)
            continue

        url = extract_ttd_download_url(body)
        if not url:
            # No link: a report mailed by hand carries the export as an
            # ATTACHMENT instead (2026-11-12 — Outlook was down, so the TTD
            # link couldn't be opened and the file was re-sent from Gmail).
            att_df, att_meta = _report_from_attachment(
                api_key, inbox_id, m, detail, primary_conv_col=primary_conv_col,
            )
            if not att_df.empty:
                return att_df, att_meta
            logger.warning(
                "TTD notification message %s has no recognizable download URL "
                "or report attachment (subject: %r) — skipping",
                msg_id, subj,
            )
            continue

        exec_id = _execution_id_from_url(url)
        meta = {
            "message_id":   msg_id,
            "subject":      subj,
            "received_at":  m.get("sent_at") or m.get("created_at"),
            "execution_id": exec_id,
            "download_url": url,
        }

        try:
            content = download_ttd_csv(url)
        except Exception as exc:
            logger.warning("TTD CSV download failed for exec %s: %s", exec_id, exc)
            return pd.DataFrame(), meta

        try:
            df = parse_ttd_csv(content, execution_id=exec_id,
                               primary_conv_col=primary_conv_col)
        except Exception as exc:
            logger.warning("TTD CSV parse failed for exec %s: %s", exec_id, exc)
            return pd.DataFrame(), meta

        logger.info(
            "Parsed %d rows from TTD report (exec_id=%s, subject=%r)",
            len(df), exec_id, subj,
        )
        return df, meta

    return pd.DataFrame(), {}
