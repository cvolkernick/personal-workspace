"""bland-relay access log (#1115) and guarded forget route (#1097 P2 PR 1).

Fixtures only. Loopback test server, no network beyond 127.0.0.1, no live sends.
"""
import json
import logging
import os
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import bland_relay
import caller_context

A = "+12075550100"
CTX = "ctx-token-fixture-1115"
FORGET = "forget-token-fixture-1115"
RELAY_SECRET_PATH = "/hook-secret-path-fixture-1115"
SEND_SECRET_PATH = "/send-secret-path-fixture-1115"


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    for key in (
        "CALLER_INDEX_PATH", "CALLER_INDEX_BACKUP_DIR", "CALLER_INDEX_PURGE_DRY_RUN",
        "CALLER_FORGET_DRY_RUN", "CRM_API_BASE", "CRM_API_TOKEN", "FWD_PATH",
        "SMSGW_HOOK_PATH", "RCS_HOOK_PATH", "FC_PATH",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("BLAND_RELAY_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("CALLER_CONTEXT_TOKEN", CTX)
    monkeypatch.setenv("CALLER_FORGET_TOKEN", FORGET)
    monkeypatch.setenv("RELAY_PATH", RELAY_SECRET_PATH.lstrip("/"))
    monkeypatch.setenv("SEND_PATH", SEND_SECRET_PATH.lstrip("/"))
    monkeypatch.setenv("BLAND_WEBHOOK_SECRET", "webhook-secret-fixture")
    caller_context.reset_limits()


@pytest.fixture
def http():
    srv = bland_relay.ThreadingHTTPServer(("127.0.0.1", 0), bland_relay.H)
    srv.daemon_threads = True
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield "http://127.0.0.1:%d" % srv.server_address[1]
    srv.shutdown()
    srv.server_close()


def call(base, path, method="GET", headers=None, body=None):
    req = urllib.request.Request(base + path, data=body, method=method)
    for key, value in (headers or {}).items():
        req.add_header(key, value)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode()
        try:
            return exc.code, json.loads(raw or "{}")
        except ValueError:
            return exc.code, {}


def access_lines(caplog):
    return [r.getMessage() for r in caplog.records if r.getMessage().startswith("access ")]


def seed_index():
    store = caller_context.CallerIndex()
    now = datetime.now(timezone.utc)
    store.add_many([
        ("bland", "a1", A, "call", "inbound", "", "", "", "unknown", 0, now.strftime("%Y-%m-%dT%H:%M:%SZ")),
        ("bland", "b1", "+19045550199", "call", "inbound", "", "", "", "unknown", 0,
         (now - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")),
    ])
    store.close()


def test_every_request_logs_one_line_with_route_status_latency_seat(http, caplog):
    caplog.set_level(logging.INFO, logger="bland-relay")
    assert call(http, "/bland/caller-context?pn=%2B12075550100", headers={"X-Caller-Context-Token": CTX})[0] == 200
    assert call(http, "/bland/caller-context?pn=%2B12075550100")[0] == 401
    assert call(http, "/no-such-route-xyz")[0] == 404
    assert call(http, RELAY_SECRET_PATH, method="POST", body=b"{}", headers={"Content-Type": "application/json"})[0] == 401
    assert call(http, SEND_SECRET_PATH, method="PUT", body=b"{}")[0] == 404
    lines = access_lines(caplog)
    assert len(lines) == 5
    assert "method=GET route=caller-context status=200" in lines[0]
    assert "seat=bland-caller-context" in lines[0]
    assert "route=caller-context status=401" in lines[1] and "seat=none" in lines[1]
    assert "route=unknown status=404" in lines[2]
    assert "method=POST route=bland-webhook status=401" in lines[3]
    assert "method=PUT route=send status=404" in lines[4]
    for line in lines:
        assert "latency_ms=" in line
        int(line.split("latency_ms=")[1].split()[0])


def test_access_log_never_contains_phone_secret_path_token_or_body(http, caplog):
    caplog.set_level(logging.DEBUG)
    call(http, "/bland/caller-context?pn=%2B12075550100", headers={"X-Caller-Context-Token": CTX})
    call(http, "/bland/caller-context?pn=2075550100", headers={"X-Caller-Context-Token": "wrong-token-fixture"})
    call(http, RELAY_SECRET_PATH, method="POST", body=json.dumps({"from": A, "text": "body-fixture-text"}).encode())
    call(http, SEND_SECRET_PATH + "?pn=2075550100", method="POST", body=b"{}")
    call(http, "/bland/caller-context?pn=%2B12075550100", method="DELETE", headers={"X-Caller-Forget-Token": FORGET})
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert access_lines(caplog)
    for secret in (
        "2075550100", "12075550100", RELAY_SECRET_PATH.lstrip("/"), SEND_SECRET_PATH.lstrip("/"),
        CTX, FORGET, "wrong-token-fixture", "body-fixture-text", "webhook-secret-fixture", "pn=",
    ):
        assert secret not in text, secret
    assert "seat=unmatched" in text
    assert "seat=grok" in text


def test_access_route_names_media_and_unknown():
    assert bland_relay.access_route("/media/abc123?sig=x") == "media"
    assert bland_relay.access_route("/bland/meeting-check") == "meeting-check"
    assert bland_relay.access_route("/turo/email") == "turo-email"
    assert bland_relay.access_route("") == "unknown"
    assert bland_relay.access_line("BREW", "/x", 0, -5, None) == (
        "access method=OTHER route=unknown status=- latency_ms=0 seat=none"
    )


def test_forget_route_backs_up_then_deletes(http):
    seed_index()
    status, body = call(http, "/bland/caller-context?pn=%2B12075550100", method="DELETE",
                        headers={"X-Caller-Forget-Token": FORGET})
    assert status == 200 and body == {"ok": True, "deleted": 1}
    files = list(caller_context.backup_dir().glob("caller_index.forget.*.sqlite"))
    assert len(files) == 1


def test_forget_route_returns_503_and_deletes_nothing_when_backup_fails(http, monkeypatch, tmp_path):
    seed_index()
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x")
    monkeypatch.setenv("CALLER_INDEX_BACKUP_DIR", str(blocker))
    status, body = call(http, "/bland/caller-context?pn=%2B12075550100", method="DELETE",
                        headers={"X-Caller-Forget-Token": FORGET})
    assert status == 503
    assert body["deleted"] == 0 and body["error"] == "backup_failed"
    store = caller_context.CallerIndex()
    assert store.count() == 2
    store.close()


def test_forget_route_dry_run(http, monkeypatch):
    seed_index()
    monkeypatch.setenv("CALLER_FORGET_DRY_RUN", "1")
    status, body = call(http, "/bland/caller-context?pn=%2B12075550100", method="DELETE",
                        headers={"X-Caller-Forget-Token": FORGET})
    assert status == 200
    assert body == {"ok": True, "deleted": 0, "dry_run": True, "would_delete": 1}
    store = caller_context.CallerIndex()
    assert store.count() == 2
    store.close()
    assert not caller_context.backup_dir().exists()


def test_units_have_start_limits_and_privacy_modes_off():
    relay = (Path(bland_relay.__file__).resolve().parent / "bland-relay.service").read_text()
    unit_section = relay.split("[Unit]", 1)[1].split("[Service]", 1)[0]
    assert "StartLimitIntervalSec=300" in unit_section
    assert "StartLimitBurst=5" in unit_section
    assert "StartLimitIntervalSec=0" not in relay
    crm = (Path(bland_relay.__file__).resolve().parents[2] / "workflows" / "crm" / "deploy" / "crm-api.service").read_text()
    assert "StartLimitIntervalSec=300" in crm and "StartLimitBurst=5" in crm
    assert "CRM_RETENTION_MODE=off" in crm and "CRM_FORGET_MODE=off" in crm
    assert "TOKEN" not in crm
