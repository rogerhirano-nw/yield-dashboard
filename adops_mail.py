"""Send an alert/digest as adops@newsweek.com through the AdOps Power Automate flow.

TEMPORARY bridge off agentmail (2026-11-28) until the reporting@ Graph app
(graph_mail.py, PR #430) gets IT's admin consent. The flow ("Report mail as
AdOps - apple-news (attachments)") sends with From = adops@newsweek.com under
Roger's Outlook connection, so it stops working when his account closes;
callers therefore fall back to agentmail on any error.

Env: MAIL_WEBHOOK_URL (the flow's trigger URL). Unset = not configured.
The flow answers 202 once it has accepted the request, before the email is
sent, so a failure inside the flow is not visible here.
"""
from __future__ import annotations

import html
import json
import os
import re
import time
import urllib.error
import urllib.request


def configured() -> bool:
    return bool(os.environ.get("MAIL_WEBHOOK_URL", "").strip())


def _line_html(line: str) -> str:
    # Indents and column gaps survive as non-breaking spaces; single spaces stay
    # ordinary so long lines still wrap.
    return re.sub(r" {2,}", lambda m: "&nbsp;" * len(m.group()), html.escape(line))


def text_to_html(text: str) -> str:
    """Plain text → HTML that reads like a plain-text email (client default font).

    Line breaks are real <br> tags: Outlook (via the flow) drops a
    `white-space:pre-wrap` style, which ran the whole health email into one
    paragraph (2026-12-01)."""
    return "<div>" + "<br>\n".join(_line_html(l) for l in text.split("\n")) + "</div>"


def send(to: list[str], subject: str, text: str, timeout: int = 30,
         html_body: str | None = None, cc: list[str] | None = None,
         importance: str = "Normal") -> None:
    """``html_body`` (optional) is sent as-is; otherwise ``text`` goes through
    text_to_html. ``importance`` ("Low" | "Normal" | "High") is passed to the
    flow, whose Send-email step maps it to Outlook's Importance flag."""
    url = os.environ["MAIL_WEBHOOK_URL"].strip()
    body = json.dumps({"to": list(to), "cc": list(cc or []), "subject": subject,
                       "html": html_body if html_body is not None else text_to_html(text),
                       "importance": importance}).encode()
    # A 5xx from the flow is usually a blip (a 502 on 2026-12-01 sent one
    # digest through the agentmail fallback minutes after a clean send), so
    # retry twice before the caller falls back. 4xx is not retried.
    for attempt in range(3):
        req = urllib.request.Request(url, data=body, method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                if r.status >= 300:
                    raise RuntimeError(f"AdOps mail flow returned HTTP {r.status}")
            return
        except urllib.error.HTTPError as e:
            try:
                detail = e.read().decode(errors="replace")[:300]
            except Exception:  # noqa: BLE001 — no body to read
                detail = ""
            if e.code >= 500 and attempt < 2:
                time.sleep(5 * (attempt + 1))
                continue
            raise RuntimeError(f"AdOps mail flow HTTP {e.code}: {detail}") from e
