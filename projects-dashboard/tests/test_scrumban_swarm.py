#!/usr/bin/env python3
"""Unit tests for the autonomous Scrumban Swarm pull-loop, API, and UI hooks."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT.parent) not in sys.path:
    sys.path.insert(0, str(ROOT.parent))

import scrumban_swarm as swarm  # noqa: E402
import server as dashboard_server  # noqa: E402


def _make_card(
    number: int,
    *,
    repo: str = "cvolkernick/personal-workspace",
    column: str = "ready",
    state: str = "open",
    priority: str | None = "P1",
    budget: str | None = None,
    labels: list[str] | None = None,
    needs_chris: bool = False,
    parked: bool = False,
    linked_prs: list[dict] | None = None,
    title: str | None = None,
) -> dict:
    return {
        "id": f"{repo}#{number}",
        "repo": repo,
        "repo_short": "pw",
        "number": number,
        "title": title or f"Issue #{number}",
        "url": f"https://github.com/{repo}/issues/{number}",
        "state": state,
        "column": column,
        "lane": "lane:platform",
        "priority": priority,
        "budget": budget,
        "needs_chris": needs_chris,
        "parked": parked,
        "labels": list(labels or []),
        "linked_prs": list(linked_prs or []),
    }


class FakeAgentMail:
    def __init__(self, fail_on: set[str] | None = None) -> None:
        self.sent: list[dict] = []
        self.fail_on = set(fail_on or ())
        self._counter = 0

    def send_message(
        self,
        to: list[str],
        subject: str,
        body_md: str,
        importance: str = "normal",
        idempotency_key: str | None = None,
    ) -> dict:
        if idempotency_key and idempotency_key in self.fail_on:
            raise swarm.AgentMailError("simulated send failure")
        self._counter += 1
        msg_id = f"msg-{self._counter}"
        self.sent.append(
            {
                "to": list(to),
                "subject": subject,
                "body_md": body_md,
                "importance": importance,
                "idempotency_key": idempotency_key,
                "message_id": msg_id,
            }
        )
        return {"ok": True, "message_id": msg_id}


class FakeGitHubMutator:
    def __init__(self) -> None:
        self.claims: list[dict] = []

    def claim_issue(
        self,
        repo: str,
        number: int,
        current_labels: list[str],
        harness: str,
    ) -> dict:
        entry = {
            "repo": repo,
            "number": number,
            "current_labels": list(current_labels),
            "harness": harness,
        }
        self.claims.append(entry)
        return {"added": ["status:in-progress", f"budget:{harness}"], "removed": []}


class TestScrumbanSwarmCore(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.state_path = Path(self._tmp.name) / "swarm_state.json"
        self.fixed_now = datetime(2026, 12, 21, 12, 0, 0, tzinfo=timezone.utc)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_default_wip_caps_are_equal_2_2_2_and_env_overridable(self) -> None:
        self.assertEqual(swarm.DEFAULT_WIP_CAPS, {"x-ultra": 2, "muse": 2, "antigravity": 2})
        self.assertEqual(swarm.resolve_wip_caps({}), {"x-ultra": 2, "muse": 2, "antigravity": 2})
        overridden = swarm.resolve_wip_caps(
            {
                "SCRUMBAN_WIP_X_ULTRA": "3",
                "SCRUMBAN_WIP_MUSE": "1",
                "SCRUMBAN_WIP_ANTIGRAVITY": "4",
            }
        )
        self.assertEqual(overridden, {"x-ultra": 3, "muse": 1, "antigravity": 4})

    def test_unlabeled_cards_spread_evenly_across_three_harnesses(self) -> None:
        cards = [_make_card(n, column="ready", priority="P1", labels=["status:ready"]) for n in range(1, 8)]
        mail = FakeAgentMail()
        gh = FakeGitHubMutator()

        res = swarm.run_swarm_tick(
            {"cards": cards},
            self.state_path,
            agent_mail=mail,
            github_mutator=gh,
            now_fn=lambda: self.fixed_now,
        )

        # Total capacity is 2 + 2 + 2 = 6; 7th card must wait.
        self.assertEqual(len(res["claimed"]), 6)
        self.assertEqual(
            [c["harness"] for c in res["claimed"]],
            ["x-ultra", "muse", "antigravity", "x-ultra", "muse", "antigravity"],
        )
        self.assertEqual(
            [c["recipient"] for c in res["claimed"][:3]],
            ["grok-chief", "great-value-grok", "antigravity-home"],
        )
        self.assertEqual(res["wip"]["x-ultra"], {"current": 2, "cap": 2, "claims": 2})
        self.assertEqual(res["wip"]["muse"], {"current": 2, "cap": 2, "claims": 2})
        self.assertEqual(res["wip"]["antigravity"], {"current": 2, "cap": 2, "claims": 2})
        self.assertEqual(len(gh.claims), 6)

    def test_least_loaded_wip_and_fewest_claims_tiebreaker(self) -> None:
        # Pre-seed state where x-ultra has 3 claims, muse has 2, antigravity has 0
        state = swarm.default_state(agent_mail_configured=True)
        state["seeded"] = True
        state["claim_counts"] = {"x-ultra": 3, "muse": 2, "antigravity": 0}
        swarm.save_swarm_state(self.state_path, state)

        # Active WIP: antigravity has 1 active, muse has 0 active, x-ultra has 0 active
        cards = [
            _make_card(10, column="in_progress", budget="antigravity", labels=["status:in-progress", "budget:antigravity"]),
            _make_card(11, column="ready", priority="P0", labels=["status:ready"]),
            _make_card(12, column="ready", priority="P1", labels=["status:ready"]),
        ]
        mail = FakeAgentMail()
        res = swarm.run_swarm_tick(
            {"cards": cards},
            self.state_path,
            wip_caps={"x-ultra": 1, "muse": 1, "antigravity": 2},
            agent_mail=mail,
            github_mutator=FakeGitHubMutator(),
            now_fn=lambda: self.fixed_now,
        )
        # Card 11: muse & x-ultra tied at 0 WIP, muse has fewer claims (2 < 3) -> muse.
        # Card 12: x-ultra has 0 WIP (muse now 1/1 cap, antigravity has 1 WIP) -> x-ultra.
        self.assertEqual([(c["id"], c["harness"]) for c in res["claimed"]], [
            ("cvolkernick/personal-workspace#11", "muse"),
            ("cvolkernick/personal-workspace#12", "x-ultra"),
        ])

    def test_ready_prioritized_before_backlog_and_priority_order(self) -> None:
        cards = [
            _make_card(1, column="backlog", priority="P0"),
            _make_card(2, column="ready", priority="P2", labels=["status:ready"]),
            _make_card(3, column="ready", priority="P0", labels=["status:ready"]),
            _make_card(4, column="backlog", priority="P1"),
        ]
        mail = FakeAgentMail()
        res = swarm.run_swarm_tick(
            {"cards": cards},
            self.state_path,
            wip_caps={"x-ultra": 1, "muse": 1, "antigravity": 1},
            agent_mail=mail,
            github_mutator=FakeGitHubMutator(),
            now_fn=lambda: self.fixed_now,
        )
        # Ready P0 (#3), Ready P2 (#2), then Backlog P0 (#1). Backlog P1 (#4) waits.
        self.assertEqual([c["id"].split("#")[1] for c in res["claimed"]], ["3", "2", "1"])

    def test_strict_label_exclusions_and_explicit_harness_respect(self) -> None:
        cards = [
            _make_card(1, column="ready", labels=["status:ready", "needs-chris"], needs_chris=True),
            _make_card(2, column="ready", labels=["status:ready", "Blocked"]),
            _make_card(3, column="backlog", labels=["parked"], parked=True),
            _make_card(4, column="backlog", labels=["SOMEDAY"]),
            _make_card(5, column="backlog", labels=["idea"]),
            _make_card(6, column="in_progress", budget="x-ultra", labels=["status:in-progress", "budget:x-ultra"]),
            _make_card(7, column="ready", budget="x-ultra", labels=["status:ready", "budget:x-ultra"]),
            _make_card(8, column="ready", labels=["status:ready"]),
        ]
        mail = FakeAgentMail()
        res = swarm.run_swarm_tick(
            {"cards": cards},
            self.state_path,
            wip_caps={"x-ultra": 1, "muse": 1, "antigravity": 0},
            agent_mail=mail,
            github_mutator=FakeGitHubMutator(),
            now_fn=lambda: self.fixed_now,
        )
        # #1-#5 excluded by labels; #6 already in_progress (fills x-ultra 1/1);
        # #7 explicitly tagged x-ultra so muse must NOT steal it; only #8 is claimed by muse.
        self.assertEqual([(c["id"], c["harness"]) for c in res["claimed"]], [
            ("cvolkernick/personal-workspace#8", "muse"),
        ])

    def test_deduplication_across_ticks_and_reloads(self) -> None:
        cards = [_make_card(100, column="ready", labels=["status:ready"])]
        mail = FakeAgentMail()
        gh = FakeGitHubMutator()

        res1 = swarm.run_swarm_tick({"cards": cards}, self.state_path, agent_mail=mail, github_mutator=gh)
        self.assertEqual(len(res1["claimed"]), 1)

        # Second tick with identical board (simulating stale GitHub cache or restart) must NOT re-dispatch.
        res2 = swarm.run_swarm_tick({"cards": cards}, self.state_path, agent_mail=mail, github_mutator=gh)
        self.assertEqual(len(res2["claimed"]), 0)
        self.assertEqual(len(mail.sent), 1)
        self.assertEqual(len(gh.claims), 1)

    def test_agent_mail_failure_does_not_mutate_github_or_record_dispatch(self) -> None:
        cards = [_make_card(200, column="ready", labels=["status:ready"])]
        mail = FakeAgentMail(fail_on={"swarm-dispatch:cvolkernick/personal-workspace#200"})
        gh = FakeGitHubMutator()

        res = swarm.run_swarm_tick({"cards": cards}, self.state_path, agent_mail=mail, github_mutator=gh)
        self.assertEqual(len(res["claimed"]), 0)
        self.assertEqual(len(gh.claims), 0)
        self.assertTrue(res["errors"])
        reloaded = swarm.load_swarm_state(self.state_path, agent_mail_configured=True)
        self.assertNotIn("cvolkernick/personal-workspace#200", reloaded["dispatched"])
        self.assertIn("simulated send failure", reloaded["last_error"] or "")

    def test_alerts_seed_baseline_then_notify_grok_chief_once(self) -> None:
        # First boot has historical closed & needs-chris issues: must seed without spamming.
        initial_cards = [
            _make_card(1, column="done", state="closed"),
            _make_card(2, column="backlog", needs_chris=True, labels=["needs-chris"]),
        ]
        mail = FakeAgentMail()
        res1 = swarm.run_swarm_tick({"cards": initial_cards}, self.state_path, agent_mail=mail)
        self.assertEqual(res1["alerts_sent"], [])
        self.assertEqual(mail.sent, [])

        # Second tick introduces 3 new transitions: needs-chris (#3), ready-for-review (#4), completed (#5).
        next_cards = initial_cards + [
            _make_card(3, column="blocked", needs_chris=True, labels=["needs-chris"]),
            _make_card(4, column="in_progress", labels=["ready-for-review"]),
            _make_card(5, column="done", state="closed"),
        ]
        res2 = swarm.run_swarm_tick({"cards": next_cards}, self.state_path, agent_mail=mail)
        self.assertEqual(len(res2["alerts_sent"]), 3)
        self.assertEqual({a["kind"] for a in res2["alerts_sent"]}, {"needs-chris", "ready-for-review", "completed"})
        self.assertTrue(all(m["to"] == ["grok-chief"] for m in mail.sent))

        # Third tick with same board sends zero duplicate alerts.
        res3 = swarm.run_swarm_tick({"cards": next_cards}, self.state_path, agent_mail=mail)
        self.assertEqual(res3["alerts_sent"], [])
        self.assertEqual(len(mail.sent), 3)

    def test_fail_closed_when_agent_mail_token_missing(self) -> None:
        cards = [_make_card(50, column="ready", labels=["status:ready"])]
        gh = FakeGitHubMutator()
        res = swarm.run_swarm_tick(
            {"cards": cards},
            self.state_path,
            agent_mail=None,
            github_mutator=gh,
            agent_mail_configured=False,
        )
        self.assertFalse(res["active"])
        self.assertEqual(res["claimed"], [])
        self.assertEqual(gh.claims, [])

        status = swarm.build_swarm_status(
            res["state"],
            wip_caps=swarm.DEFAULT_WIP_CAPS,
            agent_mail_configured=False,
            token_source="missing:AGENT_MAIL_BEARER_TOKEN",
        )
        self.assertFalse(status["active"])
        self.assertEqual(status["effective_state"], "paused")
        self.assertEqual(status["pause_reason"], "missing_agent_mail_token")

    def test_github_mutator_adds_in_progress_and_removes_ready(self) -> None:
        calls: list[tuple[str, str, dict | None]] = []

        class _Resp:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return b"{}"

        def fake_open(req, timeout=20.0):
            body = json.loads(req.data.decode()) if req.data else None
            calls.append((req.get_method(), req.full_url, body))
            return _Resp()

        mut = swarm.GitHubIssueMutator(token="tok-test", opener=fake_open)
        res = mut.claim_issue("cvolkernick/personal-workspace", 99, ["status:ready", "P1"], "muse")
        self.assertEqual(res["added"], ["status:in-progress", "budget:muse"])
        self.assertEqual(res["removed"], ["status:ready"])
        self.assertEqual(calls[0][0], "POST")
        self.assertEqual(calls[0][2], {"labels": ["status:in-progress", "budget:muse"]})
        self.assertEqual(calls[1][0], "DELETE")
        self.assertTrue(calls[1][1].endswith("/labels/status%3Aready"))

    def test_agent_mail_mcp_client_protocol(self) -> None:
        seen: list[dict] = []

        class _Resp:
            status = 200
            def __init__(self, body: dict):
                self._body = json.dumps(body).encode("utf-8")
                self.headers = {"Content-Type": "application/json", "Mcp-Session-Id": "sess-1"}
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return self._body

        def fake_open(req, timeout=20.0):
            self.assertEqual(req.headers.get("Authorization"), "Bearer secret-tok")
            payload = json.loads(req.data.decode("utf-8"))
            seen.append(payload)
            method = payload.get("method")
            if method == "initialize":
                return _Resp({"jsonrpc": "2.0", "id": payload["id"], "result": {"protocolVersion": "2025-03-26"}})
            if method == "notifications/initialized":
                return _Resp({})
            tool = (payload.get("params") or {}).get("name")
            if tool == "send_message":
                res_text = json.dumps({"deliveries": [{"payload": {"id": 4242}}], "count": 1})
                return _Resp({"jsonrpc": "2.0", "id": payload["id"], "result": {"content": [{"type": "text", "text": res_text}]}})
            return _Resp({"jsonrpc": "2.0", "id": payload["id"], "result": {"content": [{"type": "text", "text": "{}"}]}})

        client = swarm.AgentMailClient(url="https://example.ts.net/mcp/", bearer_token="secret-tok", opener=fake_open)
        out = client.send_message(to=["grok-chief"], subject="Test", body_md="Body", idempotency_key="k1")
        self.assertEqual(out["message_id"], "4242")
        tool_calls = [(m.get("params") or {}).get("name") for m in seen if m.get("method") == "tools/call"]
        self.assertEqual(tool_calls, ["ensure_project", "register_agent", "send_message"])


class TestScrumbanSwarmApiAndUi(unittest.TestCase):
    def test_http_swarm_status_and_toggle_endpoints(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            state_path = Path(td) / "swarm_state.json"
            ctrl = swarm.SwarmController(
                env={"AGENT_MAIL_BEARER_TOKEN": "test-token", "SCRUMBAN_SWARM_STATE_PATH": str(state_path)},
                state_path=state_path,
            )
            with patch.object(dashboard_server, "get_swarm_controller", return_value=ctrl):
                httpd = ThreadingHTTPServer(("127.0.0.1", 0), dashboard_server.ProjectsHandler)
                port = httpd.server_address[1]
                t = threading.Thread(target=httpd.serve_forever, daemon=True)
                t.start()
                try:
                    # GET /api/scrumban/swarm
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/scrumban/swarm", timeout=5) as r:
                        self.assertEqual(r.status, 200)
                        d = json.loads(r.read().decode())
                    self.assertTrue(d["ok"])
                    self.assertTrue(d["active"])
                    self.assertEqual(d["effective_state"], "active")
                    self.assertEqual(d["wip"]["x-ultra"]["cap"], 2)
                    self.assertEqual(d["wip"]["muse"]["cap"], 2)
                    self.assertEqual(d["wip"]["antigravity"]["cap"], 2)
                    self.assertEqual(d["wip"]["x-ultra"]["claims"], 0)

                    # POST /api/scrumban/swarm/toggle -> pause
                    req = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/scrumban/swarm/toggle",
                        data=json.dumps({"paused": True}).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urllib.request.urlopen(req, timeout=5) as r:
                        self.assertEqual(r.status, 200)
                        d2 = json.loads(r.read().decode())
                    self.assertFalse(d2["active"])
                    self.assertTrue(d2["paused"])
                    self.assertEqual(d2["effective_state"], "paused")

                    # POST /api/scrumban/swarm/toggle with empty body -> toggles back to active
                    req2 = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/scrumban/swarm/toggle",
                        data=b"{}",
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urllib.request.urlopen(req2, timeout=5) as r:
                        d3 = json.loads(r.read().decode())
                    self.assertTrue(d3["active"])
                    self.assertFalse(d3["paused"])

                    # GET /api/scrumban?fixture=1 includes embedded swarm summary
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/scrumban?fixture=1", timeout=5) as r:
                        board_d = json.loads(r.read().decode())
                    self.assertIn("swarm", board_d)
                    self.assertEqual(board_d["swarm"]["effective_state"], "active")
                finally:
                    httpd.shutdown()
                    httpd.server_close()
                    t.join(timeout=2)

    def test_ui_has_swarm_controls_and_claim_counts(self) -> None:
        js = (ROOT / "scrumban.js").read_text(encoding="utf-8")
        css = (ROOT / "scrumban.css").read_text(encoding="utf-8")
        self.assertIn("sb-swarm-strip", js)
        self.assertIn("sb-swarm-badge", js)
        self.assertIn("sb-btn-swarm-toggle", js)
        self.assertIn("/api/scrumban/swarm/toggle", js)
        self.assertIn("sb-claim-count", js)
        self.assertIn(".sb-swarm-strip", css)
        self.assertIn(".sb-swarm-active", css)
        self.assertIn(".sb-swarm-paused", css)


if __name__ == "__main__":
    unittest.main()
