import json
import urllib.request

import adops_mail


class _Resp:
    status = 202
    def __enter__(self): return self
    def __exit__(self, *a): return False


def test_not_configured_without_url(monkeypatch):
    monkeypatch.delenv("MAIL_WEBHOOK_URL", raising=False)
    assert not adops_mail.configured()


def test_send_posts_flow_payload(monkeypatch):
    monkeypatch.setenv("MAIL_WEBHOOK_URL", "https://flow.example/hook")
    seen = {}
    def fake(req, timeout=0):
        seen["url"] = req.full_url
        seen["body"] = json.loads(req.data)
        return _Resp()
    monkeypatch.setattr(urllib.request, "urlopen", fake)
    adops_mail.send(["adops@newsweek.com"], "Yield health — ✅", "line1\n<b>x</b>")
    b = seen["body"]
    assert seen["url"] == "https://flow.example/hook"
    assert b["to"] == ["adops@newsweek.com"] and b["cc"] == []
    assert b["subject"] == "Yield health — ✅"
    assert "&lt;b&gt;x&lt;/b&gt;" in b["html"] and "line1<br>" in b["html"]
    assert "white-space" not in b["html"]  # Outlook strips it; breaks must be <br>
    assert "attachments" not in b


def test_send_raises_on_http_error(monkeypatch):
    import urllib.error
    monkeypatch.setenv("MAIL_WEBHOOK_URL", "https://flow.example/hook")
    def boom(req, timeout=0):
        raise urllib.error.HTTPError(req.full_url, 400, "bad", {}, None)
    monkeypatch.setattr(urllib.request, "urlopen", boom)
    try:
        adops_mail.send(["a@x.com"], "s", "t")
    except RuntimeError as e:
        assert "HTTP 400" in str(e)
    else:
        raise AssertionError("expected RuntimeError")


def test_text_to_html_keeps_lines_and_indents():
    h = adops_mail.text_to_html("Title\n\n  PASS  dv_ivt  ok\na b")
    assert h.count("<br>") == 3
    assert "&nbsp;&nbsp;PASS&nbsp;&nbsp;dv_ivt&nbsp;&nbsp;ok" in h
    assert "a b" in h  # single spaces stay breakable


def test_flow_5xx_is_retried_then_succeeds(monkeypatch):
    calls = []

    class Ok:
        status = 202
        def __enter__(self): return self
        def __exit__(self, *a): return False

    def flaky(req, timeout=30):
        calls.append(1)
        if len(calls) == 1:
            raise urllib.error.HTTPError(req.full_url, 502, "bad gateway", {}, None)
        return Ok()
    monkeypatch.setenv("MAIL_WEBHOOK_URL", "https://example.invalid/flow")
    monkeypatch.setattr(urllib.request, "urlopen", flaky)
    monkeypatch.setattr(adops_mail.time, "sleep", lambda s: None)
    adops_mail.send(["a@b.c"], "s", "t")
    assert len(calls) == 2


def test_cc_is_passed_to_the_flow(monkeypatch):
    seen = {}

    class Ok:
        status = 202
        def __enter__(self): return self
        def __exit__(self, *a): return False

    def fake(req, timeout=30):
        seen.update(json.loads(req.data))
        return Ok()
    monkeypatch.setenv("MAIL_WEBHOOK_URL", "https://example.invalid/flow")
    monkeypatch.setattr(urllib.request, "urlopen", fake)
    adops_mail.send(["adops@x"], "s", "t", cc=["am@x", "revops@x"])
    assert seen["to"] == ["adops@x"] and seen["cc"] == ["am@x", "revops@x"]
