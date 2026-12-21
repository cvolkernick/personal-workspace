from __future__ import annotations

import gzip
import shutil
import subprocess
from pathlib import Path

import pytest

from mock_servers import TOKEN
from test_agent_mail_pwa import HTML, ContentUpstream, assert_injected_once
from test_agent_mail_ui_proxy import Harness, assert_no_token

import agent_mail_autorefresh as autorefresh
import agent_mail_pwa as pwa

HERE = Path(__file__).resolve().parent
HARNESS = HERE / "agent_mail_auto_refresh_harness.js"


def fully_injected(html: bytes = HTML) -> bytes:
    return autorefresh.inject_autorefresh_html(pwa.inject_pwa_html(html))


def test_inject_adds_script_once():
    out = autorefresh.inject_autorefresh_html(HTML)
    assert out.count(autorefresh.INJECT_MARKER.encode()) == 1
    assert out.count(b'id="agent-mail-autorefresh"') == 1
    assert b"setInterval" in out
    assert b"60000" in out
    assert b"cache: 'no-store'" in out
    assert b"credentials: 'same-origin'" in out
    assert b"visibilitychange" in out
    assert b"DOMParser" in out
    lower = out.lower()
    assert lower.index(b"agent-mail-autorefresh") < lower.rindex(b"</body")


def test_inject_is_idempotent():
    once = autorefresh.inject_autorefresh_html(HTML)
    twice = autorefresh.inject_autorefresh_html(once)
    assert twice == once


def test_inject_without_body():
    out = autorefresh.inject_autorefresh_html(b"<p>fragment</p>")
    assert autorefresh.INJECT_MARKER.encode() in out
    assert b"setInterval" in out


def test_script_skip_and_swap_guards_present():
    js = autorefresh.AUTO_REFRESH_JS
    assert "document.hidden" in js
    assert "input" in js and "textarea" in js and "select" in js
    assert "contenteditable" in js
    assert "dialog[open]" in js
    assert "getSelection" in js
    assert "querySelector('main')" in js
    assert "scrollTo" in js
    assert ".catch(function () { return false; })" in js
    assert autorefresh.AUTO_REFRESH_INTERVAL_MS == 60_000
    assert 5_000 <= autorefresh.VISIBILITY_DEBOUNCE_MS <= 10_000


@pytest.fixture
def h(tmp_path):
    x = Harness(tmp_path)
    x.up.stop()
    x.srv.upstream_port = 0
    up = ContentUpstream()
    x.srv.upstream_port = up.port
    x.cup = up
    yield x
    up.stop()
    x.close()


@pytest.mark.parametrize("path", ["/mail", "/mail/", "/mail/unified-inbox", "/mail/p/x/inbox"])
def test_proxy_injects_autorefresh_into_mail_html(h, path):
    status, headers, body = h.req("GET", path)
    assert status == 200
    assert_injected_once(body)
    assert body.count(autorefresh.INJECT_MARKER.encode()) == 1
    assert body.count(b'id="agent-mail-autorefresh"') == 1
    assert b"setInterval(onInterval, INTERVAL_MS)" in body
    assert int(headers["content-length"]) == len(body)
    assert h.cup.requests[-1]["auth"] == [f"Bearer {TOKEN}"]
    assert_no_token(headers, body)


def test_proxy_injects_autorefresh_into_gzip_html(h):
    status, headers, body = h.req("GET", "/mail/gz", headers={"Accept-Encoding": "gzip"})
    assert status == 200
    assert "content-encoding" not in headers
    assert_injected_once(body)
    assert autorefresh.INJECT_MARKER.encode() in body
    assert int(headers["content-length"]) == len(body)


def test_proxy_does_not_double_inject_autorefresh(h):
    # Upstream already has PWA tags; proxy still adds auto-refresh once.
    status, _, body = h.req("GET", "/mail/preinjected")
    assert status == 200
    assert body == fully_injected(HTML)
    again = fully_injected(fully_injected(HTML))
    assert again == fully_injected(HTML)


@pytest.mark.parametrize(
    "path,expected",
    [
        ("/mail/api/unified-inbox", None),
        ("/web-dashboard", HTML),
        ("/mail/static/app.css", None),
    ],
)
def test_non_mail_html_has_no_autorefresh(h, path, expected):
    status, _, body = h.req("GET", path)
    assert status == 200
    if expected is not None:
        assert body == expected
    assert autorefresh.INJECT_MARKER.encode() not in body
    assert b"agent-mail-autorefresh" not in body


def test_gzip_roundtrip_injection_matches_plain():
    gz = gzip.compress(HTML, mtime=0)
    plain = pwa.gunzip_limited(gz, 1024 * 1024)
    assert fully_injected(plain) == fully_injected(HTML)


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_autorefresh_harness_all_scenarios_pass(tmp_path):
    js_path = tmp_path / "agent_mail_autorefresh.js"
    js_path.write_text(autorefresh.AUTO_REFRESH_JS, encoding="utf-8")
    proc = subprocess.run(
        ["node", str(HARNESS), str(js_path)],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=str(HERE),
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "FAILED 0" in proc.stdout
    assert "TOTAL 0 " not in proc.stdout
