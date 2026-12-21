from __future__ import annotations

import hashlib
import hmac
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from mock_servers import TOKEN, MockMCP, MockWebhook

import agent_mail_watcher as w

HERE = Path(__file__).resolve().parents[1]


class FakeAgy:
    def __init__(self, rc=0, stdout="ACK: handled"):
        self.calls = []
        self.rc = rc
        self.stdout = stdout

    def __call__(self, argv, **kw):
        self.calls.append({"argv": list(argv), "cwd": kw.get("cwd"), "timeout": kw.get("timeout")})
        return subprocess.CompletedProcess(argv, self.rc, self.stdout, "" if self.rc == 0 else "boom")


class Env:
    def __init__(self, tmp_path, sse=False):
        self.home = tmp_path / "agent-mail"
        self.home.mkdir()
        (self.home / "bearer").write_text(TOKEN + "\n")
        os.chmod(self.home / "bearer", 0o600)
        self.mcp = MockMCP(sse=sse)
        self.hook = MockWebhook()

    def run(self, *extra, agy=None):
        args = ["--once", "--home", str(self.home), "--mcp-url", self.mcp.url, *extra]
        parsed = w.build_parser().parse_args(args)
        cfg = w.Config(parsed)
        cfg.webhook_url = self.hook.url
        cfg.agy_cwd = str(self.home)
        watcher = w.Watcher(cfg, agy_runner=agy or FakeAgy())
        return watcher.poll_once(), watcher

    def state(self):
        return json.loads((self.home / "watcher-state.json").read_text())

    def close(self):
        self.mcp.stop()
        self.hook.stop()


class _EnvFactory:
    def __init__(self, tmp_path):
        self.tmp_path = tmp_path
        self.envs = []

    def __call__(self, sse=False):
        e = Env(self.tmp_path, sse=sse)
        self.envs.append(e)
        return e

    def close(self):
        for e in self.envs:
            e.close()


@pytest.fixture
def mk(tmp_path, monkeypatch):
    for k in list(os.environ):
        if k.startswith("AGENT_MAIL_") or k.startswith("AGY_"):
            monkeypatch.delenv(k, raising=False)
    f = _EnvFactory(tmp_path)
    yield f
    f.close()


def jsonl(path):
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def test_first_run_positions_at_tail_and_ignores_history(mk):
    e = mk()
    e.mcp.deliver("grok-chief", 1)
    summary, _ = e.run()
    assert e.hook.requests == []
    assert e.state()["agents"]["grok-chief"]["cursor"] == 1
    assert summary["grok-chief"]["new"] == 0


def test_grok_wake_payload_and_zero_wake_when_empty(mk):
    e = mk()
    e.run()
    e.mcp.deliver("grok-chief", 10, subject="a")
    e.mcp.deliver("grok-chief", 11, subject="b")
    e.run()
    assert len(e.hook.requests) == 1
    payload = json.loads(e.hook.requests[0]["body"])
    assert payload == {
        "project": "/Users/cvolkernick/personal-workspace",
        "agent": "grok-chief",
        "message_ids": [10, 11],
        "count": 2,
    }
    e.run()  # nothing new -> zero wake
    e.run()
    assert len(e.hook.requests) == 1
    st = e.state()["agents"]["grok-chief"]
    assert st["processed"] == [10, 11]
    assert st["cursor"] == 2


def test_restart_never_double_fires(mk):
    e = mk()
    e.run()
    e.mcp.deliver("grok-chief", 5)
    e.run()
    assert len(e.hook.requests) == 1
    # Simulate a restart whose cursor write was lost but processed ids survived.
    st = e.state()
    st["agents"]["grok-chief"]["cursor"] = 0
    (e.home / "watcher-state.json").write_text(json.dumps(st))
    e.run()  # fresh Watcher/process state re-reads the event
    assert len(e.hook.requests) == 1
    # Full restart with intact state.
    e.run()
    assert len(e.hook.requests) == 1


def test_state_written_atomically_no_temp_left(mk):
    e = mk()
    e.run()
    leftovers = [p.name for p in e.home.iterdir() if p.name.endswith(".tmp")]
    assert leftovers == []
    assert oct((e.home / "watcher-state.json").stat().st_mode & 0o777) == "0o600"


def test_grok_bearer_signing(mk):
    e = mk()
    (e.home / "grok-webhook-key").write_text("webhook-key-abc123\n")
    e.run()
    e.mcp.deliver("grok-chief", 7)
    e.run()
    h = e.hook.requests[0]["headers"]
    assert h["authorization"] == "Bearer webhook-key-abc123"
    assert "x-agent-mail-signature" not in h


def test_grok_hmac_signing_stripe_style(mk):
    e = mk()
    secret = "whsec_test_secret_value"
    (e.home / "grok-webhook-secret").write_text(secret)
    e.run()
    e.mcp.deliver("grok-chief", 8)
    e.run()
    req = e.hook.requests[0]
    sig = req["headers"]["x-agent-mail-signature"]
    parts = dict(p.split("=", 1) for p in sig.split(","))
    assert set(parts) == {"t", "v1"}
    expected = hmac.new(secret.encode(), parts["t"].encode() + b"." + req["body"], hashlib.sha256).hexdigest()
    assert hmac.compare_digest(parts["v1"], expected)
    assert "authorization" not in req["headers"]


def test_grok_both_signatures_when_both_files_present(mk):
    e = mk()
    (e.home / "grok-webhook-key").write_text("k-123456")
    (e.home / "grok-webhook-secret").write_text("s-123456")
    e.run()
    e.mcp.deliver("grok-chief", 9)
    e.run()
    h = e.hook.requests[0]["headers"]
    assert h["authorization"] == "Bearer k-123456"
    assert h["x-agent-mail-signature"].startswith("t=")


def test_empty_secret_files_are_ignored():
    h = w.sign_webhook(b"{}", None, None)
    assert "Authorization" not in h and "X-Agent-Mail-Signature" not in h
    h = w.sign_webhook(b'{"a":1}', None, "sec", now=1700000000)
    mac = hmac.new(b"sec", b'1700000000.{"a":1}', hashlib.sha256).hexdigest()
    assert h["X-Agent-Mail-Signature"] == f"t=1700000000,v1={mac}"


def test_grok_failed_wake_retries_next_cycle(mk):
    e = mk()
    e.run()
    e.mcp.deliver("grok-chief", 21)
    e.hook.status = 500
    e.run()
    assert len(e.hook.requests) == 1
    assert e.state()["agents"]["grok-chief"]["processed"] == []
    e.hook.status = 200
    e.run()
    assert len(e.hook.requests) == 2
    assert json.loads(e.hook.requests[1]["body"])["message_ids"] == [21]
    assert e.state()["agents"]["grok-chief"]["processed"] == [21]


def test_antigravity_runs_agy_with_message_and_logs_ack(mk):
    e = mk()
    agy = FakeAgy()
    e.run(agy=agy)
    e.mcp.deliver("antigravity-home", 42, subject="Please review", sender="grok-chief", body="Review PR 1", thread="FE-1")
    e.run(agy=agy)
    assert len(agy.calls) == 1
    argv = agy.calls[0]["argv"]
    assert argv[1] == "-p"
    prompt = argv[2]
    for needle in ("42", "grok-chief", "Please review", "FE-1", "Review PR 1"):
        assert needle in prompt
    assert agy.calls[0]["cwd"] == str(e.home)
    acks = jsonl(e.home / "logs" / "antigravity-acks.jsonl")
    assert len(acks) == 1 and acks[0]["message_id"] == 42 and acks[0]["status"] == "acked_logged"
    # restart: no second agy run
    e.run(agy=agy)
    assert len(agy.calls) == 1
    assert e.hook.requests == []


def test_antigravity_dedupe_when_cursor_rewound(mk):
    e = mk()
    agy = FakeAgy()
    e.run(agy=agy)
    e.mcp.deliver("antigravity-home", 43)
    e.run(agy=agy)
    st = e.state()
    st["agents"]["antigravity-home"]["cursor"] = 0
    (e.home / "watcher-state.json").write_text(json.dumps(st))
    e.run(agy=agy)
    assert len(agy.calls) == 1


def test_antigravity_file_lock_blocks_concurrent_processing(mk):
    e = mk()
    agy = FakeAgy()
    e.run(agy=agy)
    e.mcp.deliver("antigravity-home", 44)
    held = w.FileLock(e.home / "locks" / "antigravity-home-44.lock", blocking=False)
    assert held.acquire()
    try:
        e.run(agy=agy)
        assert agy.calls == []
    finally:
        held.release()
    e.run(agy=agy)
    assert len(agy.calls) == 1


def test_antigravity_failure_retries_then_succeeds(mk):
    e = mk()
    bad = FakeAgy(rc=1)
    e.run(agy=bad)
    e.mcp.deliver("antigravity-home", 45)
    e.run(agy=bad)
    assert len(bad.calls) == 1
    assert e.state()["agents"]["antigravity-home"]["processed"] == []
    good = FakeAgy()
    e.run(agy=good)
    assert len(good.calls) == 1
    assert e.state()["agents"]["antigravity-home"]["processed"] == [45]


def test_antigravity_optional_reply(mk, monkeypatch):
    e = mk()
    monkeypatch.setenv("AGENT_MAIL_AGY_REPLY", "1")
    agy = FakeAgy()
    e.run(agy=agy)
    e.mcp.deliver("antigravity-home", 46)
    e.run(agy=agy)
    assert [r["message_id"] for r in e.mcp.replies] == [46]
    assert jsonl(e.home / "logs" / "antigravity-acks.jsonl")[0]["reply"] == "reply_sent"


def test_sse_responses_and_session_init(mk):
    e = mk(sse=True)
    e.run()
    assert e.mcp.inits == 1
    e.mcp.deliver("grok-chief", 50)
    e.run()
    assert len(e.hook.requests) == 1


def test_session_loss_reinitializes(mk):
    e = mk()
    e.run()
    e.mcp.deliver("grok-chief", 51)
    e.mcp.expire_session_once = True
    summary, _ = e.run()
    assert "error" not in summary["grok-chief"]
    assert len(e.hook.requests) == 1


def test_dry_run_has_no_side_effects(mk):
    e = mk()
    e.run()
    before = (e.home / "watcher-state.json").read_text()
    e.mcp.deliver("grok-chief", 60)
    agy = FakeAgy()
    e.mcp.deliver("antigravity-home", 61)
    e.run("--dry-run", agy=agy)
    assert e.hook.requests == [] and agy.calls == []
    assert (e.home / "watcher-state.json").read_text() == before


def test_parse_mcp_body_variants():
    j = w.parse_mcp_body("application/json", b'{"jsonrpc":"2.0","id":3,"result":{}}', 3)
    assert j["id"] == 3
    sse = b': ping\n\nevent: message\ndata: {"jsonrpc":"2.0","id":4,"result":{"x":1}}\n\n'
    assert w.parse_mcp_body("text/event-stream", sse, 4)["result"] == {"x": 1}
    assert w.parse_mcp_body("application/json", b"", None) is None


def test_cli_once_subprocess_and_no_token_leak(mk):
    e = mk()
    env = dict(os.environ, AGENT_MAIL_GROK_WEBHOOK_URL=e.hook.url)
    base = [sys.executable, str(HERE / "agent_mail_watcher.py"), "--once", "--home", str(e.home), "--mcp-url", e.mcp.url]
    p1 = subprocess.run(base, capture_output=True, text=True, env=env, timeout=30)
    assert p1.returncode == 0, p1.stderr
    e.mcp.deliver("grok-chief", 70)
    p2 = subprocess.run(base, capture_output=True, text=True, env=env, timeout=30)
    assert p2.returncode == 0, p2.stderr
    assert len(e.hook.requests) == 1
    assert TOKEN not in p1.stderr + p2.stderr + p1.stdout + p2.stdout
    st = subprocess.run(base + ["--status"], capture_output=True, text=True, env=env, timeout=30)
    assert json.loads(st.stdout)["agents"]["grok-chief"]["processed"] == 1


def test_bearer_permission_warning(tmp_path):
    from agent_mail_common import permissions_warning

    p = tmp_path / "bearer"
    p.write_text("abc")
    os.chmod(p, 0o644)
    assert "group/world" in permissions_warning(p)
    os.chmod(p, 0o600)
    assert permissions_warning(p) is None
