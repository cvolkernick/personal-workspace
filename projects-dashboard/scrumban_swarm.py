#!/usr/bin/env python3
"""Autonomous zero-token Swarm pull-loop for the 2D Scrumban board.

Polls the configured GitHub repos via ScrumbanService on a background daemon
thread, enforces equal per-harness WIP caps (default 2/2/2 across x-ultra,
muse, and antigravity), load-balances unlabeled engineering cards by least
active WIP -> fewest claims -> round-robin, moves claimed issues to In Progress
on GitHub, dispatches them via Agent Mail MCP JSON-RPC, and sends deduplicated
needs-chris / ready-for-review / completion alerts to grok-chief.

Fail-closed: if no Agent Mail bearer token is configured, Swarm runs in an
effective paused state and never mutates GitHub issues or claims cards.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from scrumban_board import (
    API_HOST,
    BUDGET_POOLS,
    PRIORITY_ORDER,
    extract_budget,
    get_scrumban_board,
    resolve_token,
)

log = logging.getLogger("scrumban-swarm")

HARNESSES: tuple[str, ...] = BUDGET_POOLS  # ("x-ultra", "muse", "antigravity")

DEFAULT_WIP_CAPS: dict[str, int] = {
    "x-ultra": 2,
    "muse": 2,
    "antigravity": 2,
}

WIP_CAP_ENV_KEYS: dict[str, str] = {
    "x-ultra": "SCRUMBAN_WIP_X_ULTRA",
    "muse": "SCRUMBAN_WIP_MUSE",
    "antigravity": "SCRUMBAN_WIP_ANTIGRAVITY",
}

HARNESS_RECIPIENTS: dict[str, str] = {
    "x-ultra": "grok-chief",
    "muse": "great-value-grok",
    "antigravity": "antigravity-home",
}

GROK_ALERT_RECIPIENT = "grok-chief"

DEFAULT_INTERVAL_SEC = 120
DEFAULT_STATE_PATH = Path("~/.local/state/workflow-dashboard/swarm_state.json").expanduser()
DEFAULT_AGENT_MAIL_URL = "https://chriss-macbook-pro.tailb1085a.ts.net/mcp/"
DEFAULT_AGENT_MAIL_BEARER_FILE = "~/.agent-mail/bearer"
DEFAULT_AGENT_MAIL_SENDER = "scrumban-swarm"
DEFAULT_AGENT_MAIL_PROJECT_KEY = "/Users/cvolkernick/personal-workspace"
MCP_PROTOCOL_VERSION = "2025-03-26"

# Strict case-insensitive label exclusions for auto-claiming.
EXCLUDED_CLAIM_LABELS: frozenset[str] = frozenset(
    {
        "needs-chris",
        "blocked",
        "status:blocked",
        "parked",
        "someday",
        "idea",
    }
)

# Labels removed from an issue when moving it to In Progress.
REMOVE_ON_CLAIM_LABELS: frozenset[str] = frozenset(
    {
        "status:ready",
        "ready",
        "status:backlog",
        "backlog",
    }
)

READY_FOR_REVIEW_LABELS: frozenset[str] = frozenset(
    {
        "ready-for-review",
        "status:pending-review",
        "pending-review",
    }
)

STATE_VERSION = 1
MAX_RECENT_DISPATCHES = 20


class SwarmError(RuntimeError):
    """Base error for Swarm operations."""


class AgentMailError(SwarmError):
    """Raised when Agent Mail MCP JSON-RPC communication fails."""


class _SessionLost(AgentMailError):
    """Raised when an MCP session expires (HTTP 404)."""


def _utc_now(now_fn: Callable[[], datetime] | None = None) -> datetime:
    fn = now_fn or (lambda: datetime.now(timezone.utc))
    return fn().astimezone(timezone.utc)


def _env_int(env: Mapping[str, str], key: str, default: int, minimum: int = 0) -> int:
    raw = (env.get(key) or "").strip()
    if not raw:
        return default
    try:
        return max(minimum, int(raw))
    except ValueError:
        return default


def resolve_wip_caps(env: Mapping[str, str] | None = None) -> dict[str, int]:
    source = os.environ if env is None else env
    return {
        h: _env_int(source, WIP_CAP_ENV_KEYS[h], DEFAULT_WIP_CAPS[h], minimum=0)
        for h in HARNESSES
    }


def resolve_interval_sec(env: Mapping[str, str] | None = None) -> int:
    source = os.environ if env is None else env
    return _env_int(source, "SCRUMBAN_SWARM_INTERVAL_SEC", DEFAULT_INTERVAL_SEC, minimum=5)


def resolve_state_path(env: Mapping[str, str] | None = None) -> Path:
    source = os.environ if env is None else env
    raw = (source.get("SCRUMBAN_SWARM_STATE_PATH") or "").strip()
    if raw:
        return Path(raw).expanduser()
    return DEFAULT_STATE_PATH


def resolve_agent_mail_token(env: Mapping[str, str] | None = None) -> tuple[str | None, str]:
    """Return (token_or_none, source_hint) without ever exposing token contents."""
    source = os.environ if env is None else env
    direct = (source.get("AGENT_MAIL_BEARER_TOKEN") or "").strip()
    if direct:
        return direct, "env:AGENT_MAIL_BEARER_TOKEN"
    file_raw = (source.get("AGENT_MAIL_BEARER_FILE") or "").strip() or DEFAULT_AGENT_MAIL_BEARER_FILE
    path = Path(file_raw).expanduser()
    try:
        content = path.read_text(encoding="utf-8").strip()
    except OSError:
        content = ""
    if content:
        return content, f"file:{path}"
    return None, f"missing:AGENT_MAIL_BEARER_TOKEN or {path}"


def default_state(agent_mail_configured: bool) -> dict[str, Any]:
    return {
        "version": STATE_VERSION,
        "paused": not agent_mail_configured,
        "seeded": False,
        "dispatched": {},
        "notified_events": {},
        "claim_counts": {h: 0 for h in HARNESSES},
        "rr_cursor": 0,
        "last_tick_at": None,
        "last_dispatch_at": None,
        "last_error": None,
    }


def _normalize_state(raw: Any, agent_mail_configured: bool) -> dict[str, Any]:
    base = default_state(agent_mail_configured)
    if not isinstance(raw, Mapping):
        return base
    out = dict(base)
    if isinstance(raw.get("paused"), bool):
        out["paused"] = raw["paused"]
    out["seeded"] = bool(raw.get("seeded", False))
    if isinstance(raw.get("dispatched"), Mapping):
        out["dispatched"] = {str(k): dict(v) for k, v in raw["dispatched"].items() if isinstance(v, Mapping)}
    if isinstance(raw.get("notified_events"), Mapping):
        out["notified_events"] = {str(k): str(v) for k, v in raw["notified_events"].items()}
    elif isinstance(raw.get("notified_events"), list):
        out["notified_events"] = {str(k): "" for k in raw["notified_events"]}
    counts = {h: 0 for h in HARNESSES}
    raw_counts = raw.get("claim_counts")
    if isinstance(raw_counts, Mapping):
        for h in HARNESSES:
            try:
                counts[h] = max(0, int(raw_counts.get(h, 0)))
            except (TypeError, ValueError):
                counts[h] = 0
    out["claim_counts"] = counts
    try:
        out["rr_cursor"] = int(raw.get("rr_cursor", 0)) % len(HARNESSES)
    except (TypeError, ValueError):
        out["rr_cursor"] = 0
    out["last_tick_at"] = raw.get("last_tick_at") if isinstance(raw.get("last_tick_at"), str) else None
    out["last_dispatch_at"] = raw.get("last_dispatch_at") if isinstance(raw.get("last_dispatch_at"), str) else None
    out["last_error"] = raw.get("last_error") if isinstance(raw.get("last_error"), str) else None
    return out


def load_swarm_state(path: Path, agent_mail_configured: bool) -> dict[str, Any]:
    if not path.is_file():
        return default_state(agent_mail_configured)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default_state(agent_mail_configured)
    return _normalize_state(raw, agent_mail_configured)


def save_swarm_state(path: Path, state: Mapping[str, Any]) -> None:
    """Atomically write swarm_state.json via temp file + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(dict(state), indent=2, sort_keys=True) + "\n"
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, str(path))
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _parse_mcp_body(content_type: str, raw: bytes, want_id: int | None) -> dict[str, Any] | None:
    text = raw.decode("utf-8", "replace").strip()
    if not text:
        return None
    messages: list[dict[str, Any]] = []
    if "text/event-stream" in (content_type or "").lower() or text.startswith(("event:", "data:", ":")):
        data_lines: list[str] = []

        def flush() -> None:
            if data_lines:
                payload = "\n".join(data_lines).strip()
                data_lines.clear()
                if payload and payload != "[DONE]":
                    try:
                        obj = json.loads(payload)
                    except ValueError:
                        return
                    if isinstance(obj, list):
                        messages.extend(m for m in obj if isinstance(m, dict))
                    elif isinstance(obj, dict):
                        messages.append(obj)

        for line in text.splitlines():
            if line == "":
                flush()
            elif line.startswith("data:"):
                data_lines.append(line[5:].lstrip())
        flush()
    else:
        try:
            obj = json.loads(text)
        except ValueError as exc:
            raise AgentMailError(f"invalid JSON from Agent Mail MCP: {exc}") from exc
        if isinstance(obj, list):
            messages.extend(m for m in obj if isinstance(m, dict))
        elif isinstance(obj, dict):
            messages.append(obj)

    if not messages:
        return None
    if want_id is not None:
        for msg in messages:
            if msg.get("id") == want_id:
                return msg
    return messages[-1]


def _decode_tool_result(result: Any) -> Any:
    if not isinstance(result, Mapping):
        return result
    content = result.get("content") or []
    texts = [
        str(item.get("text", ""))
        for item in content
        if isinstance(item, Mapping) and item.get("type") == "text"
    ]
    joined = "\n".join(texts).strip()
    if result.get("isError"):
        raise AgentMailError(joined[:400] or "Agent Mail tool returned isError")
    if "structuredContent" in result and not joined:
        return result["structuredContent"]
    if not joined:
        return result.get("structuredContent", result)
    try:
        return json.loads(joined)
    except ValueError:
        return joined


class AgentMailClient:
    """Minimal stdlib MCP Streamable HTTP client for Agent Mail send_message."""

    def __init__(
        self,
        url: str,
        bearer_token: str,
        project_key: str = DEFAULT_AGENT_MAIL_PROJECT_KEY,
        sender_name: str = DEFAULT_AGENT_MAIL_SENDER,
        timeout: float = 20.0,
        opener: Callable[..., Any] | None = None,
    ) -> None:
        self.url = url
        self._bearer_token = bearer_token
        self.project_key = project_key
        self.sender_name = sender_name
        self.timeout = timeout
        self._opener = opener or urllib.request.urlopen
        self.session_id: str | None = None
        self.initialized = False
        self._registered = False
        self._next_id = 0

    @classmethod
    def from_environment(cls, env: Mapping[str, str] | None = None) -> "AgentMailClient | None":
        source = os.environ if env is None else env
        token, _hint = resolve_agent_mail_token(source)
        if not token:
            return None
        url = (source.get("AGENT_MAIL_URL") or "").strip() or DEFAULT_AGENT_MAIL_URL
        project_key = (source.get("AGENT_MAIL_PROJECT_KEY") or "").strip() or DEFAULT_AGENT_MAIL_PROJECT_KEY
        sender_name = (source.get("AGENT_MAIL_SENDER") or "").strip() or DEFAULT_AGENT_MAIL_SENDER
        return cls(url=url, bearer_token=token, project_key=project_key, sender_name=sender_name)

    def _headers(self) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "Authorization": f"Bearer {self._bearer_token}",
        }
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        if self.initialized:
            headers["MCP-Protocol-Version"] = MCP_PROTOCOL_VERSION
        return headers

    def _post(self, payload: Mapping[str, Any]) -> tuple[int, dict[str, Any] | None]:
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(self.url, data=body, headers=self._headers(), method="POST")
        try:
            with self._opener(req, timeout=self.timeout) as resp:
                sid = resp.headers.get("Mcp-Session-Id")
                if sid:
                    self.session_id = sid
                raw = resp.read()
                return resp.status, _parse_mcp_body(
                    resp.headers.get("Content-Type", ""), raw, payload.get("id")
                )
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", "replace")[:250]
            except Exception:
                pass
            if exc.code == 404 and self.session_id:
                self.session_id = None
                self.initialized = False
                raise _SessionLost("MCP session lost (HTTP 404)") from exc
            raise AgentMailError(f"Agent Mail HTTP {exc.code}: {detail}") from exc
        except urllib.error.URLError as exc:
            raise AgentMailError(f"Agent Mail connection failed: {exc.reason}") from exc

    def _request(self, method: str, params: Mapping[str, Any] | None = None) -> Any:
        self._next_id += 1
        rid = self._next_id
        payload = {"jsonrpc": "2.0", "id": rid, "method": method, "params": dict(params or {})}
        _status, msg = self._post(payload)
        if msg is None:
            raise AgentMailError(f"empty MCP response for {method}")
        if "error" in msg:
            err = msg["error"] or {}
            raise AgentMailError(f"MCP error for {method}: {err.get('code')} {err.get('message')}")
        return msg.get("result")

    def initialize(self) -> None:
        self.session_id = None
        self.initialized = False
        self._request(
            "initialize",
            {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "scrumban-swarm", "version": "1.0"},
            },
        )
        self.initialized = True
        try:
            self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        except AgentMailError:
            pass

    def call_tool(self, name: str, arguments: Mapping[str, Any]) -> Any:
        if not self.initialized:
            self.initialize()
        try:
            res = self._request("tools/call", {"name": name, "arguments": dict(arguments)})
        except _SessionLost:
            self.initialize()
            res = self._request("tools/call", {"name": name, "arguments": dict(arguments)})
        return _decode_tool_result(res)

    def _ensure_sender(self) -> None:
        if self._registered:
            return
        try:
            self.call_tool("ensure_project", {"human_key": self.project_key})
            self.call_tool(
                "register_agent",
                {
                    "project_key": self.project_key,
                    "program": "scrumban-swarm",
                    "model": "deterministic",
                    "name": self.sender_name,
                    "task_description": "Autonomous 2D Scrumban board pull-loop dispatcher",
                },
            )
            self._registered = True
        except AgentMailError as exc:
            log.debug("ensure_sender warning: %s", exc)

    def send_message(
        self,
        to: list[str],
        subject: str,
        body_md: str,
        importance: str = "normal",
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        self._ensure_sender()
        args: dict[str, Any] = {
            "project_key": self.project_key,
            "sender_name": self.sender_name,
            "to": list(to),
            "subject": subject[:80],
            "body_md": body_md,
            "importance": importance,
        }
        if idempotency_key:
            args["idempotency_key"] = idempotency_key
        res = self.call_tool("send_message", args)
        msg_id = None
        if isinstance(res, Mapping):
            deliveries = res.get("deliveries")
            if isinstance(deliveries, list) and deliveries:
                first = deliveries[0]
                if isinstance(first, Mapping):
                    payload = first.get("payload")
                    if isinstance(payload, Mapping) and payload.get("id") is not None:
                        msg_id = str(payload.get("id"))
            if msg_id is None and res.get("id") is not None:
                msg_id = str(res.get("id"))
        return {"ok": True, "message_id": msg_id, "raw": res}


class GitHubIssueMutator:
    """Minimal GitHub REST label mutator for claiming Scrumban issues."""

    def __init__(
        self,
        token: str,
        api_host: str = API_HOST,
        opener: Callable[..., Any] | None = None,
    ) -> None:
        self.token = token
        self.api_host = api_host.rstrip("/")
        self._opener = opener or urllib.request.urlopen

    @classmethod
    def from_environment(cls, env: Mapping[str, str] | None = None) -> "GitHubIssueMutator":
        return cls(resolve_token(env))

    def _headers(self) -> dict[str, str]:
        return {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {self.token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "projects-dashboard-scrumban-swarm",
            "Content-Type": "application/json",
        }

    def _request(self, method: str, path: str, payload: Mapping[str, Any] | None = None) -> None:
        url = f"{self.api_host}{path}"
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(url, data=data, headers=self._headers(), method=method)
        try:
            with self._opener(req, timeout=20.0) as resp:
                resp.read()
        except urllib.error.HTTPError as exc:
            if method == "DELETE" and exc.code == 404:
                return
            detail = ""
            try:
                detail = exc.read().decode("utf-8", "replace")[:250]
            except Exception:
                pass
            raise SwarmError(f"GitHub {method} {path} failed ({exc.code}): {detail}") from exc
        except urllib.error.URLError as exc:
            raise SwarmError(f"GitHub {method} {path} network error: {exc.reason}") from exc

    def claim_issue(
        self,
        repo: str,
        number: int,
        current_labels: list[str],
        harness: str,
    ) -> dict[str, Any]:
        """Move issue into In Progress, remove ready/backlog, ensure budget:<harness> label."""
        lowered_map = {str(lbl).strip().lower(): str(lbl).strip() for lbl in current_labels if str(lbl).strip()}
        to_add: list[str] = []
        if "status:in-progress" not in lowered_map:
            to_add.append("status:in-progress")
        if extract_budget(list(current_labels)) != harness:
            to_add.append(f"budget:{harness}")

        to_remove: list[str] = [
            orig for low, orig in lowered_map.items() if low in REMOVE_ON_CLAIM_LABELS
        ]

        if to_add:
            self._request("POST", f"/repos/{repo}/issues/{number}/labels", {"labels": to_add})
        for lbl in to_remove:
            quoted = urllib.parse.quote(lbl, safe="")
            self._request("DELETE", f"/repos/{repo}/issues/{number}/labels/{quoted}")
        return {"added": to_add, "removed": to_remove}


def _compute_wip_counts(cards: list[Mapping[str, Any]]) -> dict[str, int]:
    counts = {h: 0 for h in HARNESSES}
    for card in cards:
        if card.get("state") != "open":
            continue
        if card.get("column") != "in_progress":
            continue
        if card.get("parked"):
            continue
        budget = card.get("budget")
        if budget in counts:
            counts[budget] += 1
    return counts


def _is_eligible_for_claim(card: Mapping[str, Any], dispatched: Mapping[str, Any]) -> bool:
    if card.get("state") != "open":
        return False
    col = card.get("column")
    if col not in ("ready", "backlog"):
        return False
    card_id = str(card.get("id") or "")
    if not card_id or card_id in dispatched:
        return False
    if card.get("needs_chris") or card.get("parked"):
        return False
    labels = [str(lbl).strip().lower() for lbl in (card.get("labels") or []) if str(lbl).strip()]
    if any(lbl in EXCLUDED_CLAIM_LABELS for lbl in labels):
        return False
    return True


def _candidate_sort_key(card: Mapping[str, Any]) -> tuple[int, int, str, int]:
    col_rank = 0 if card.get("column") == "ready" else 1
    prio_rank = PRIORITY_ORDER.get(card.get("priority"), 3)
    return (col_rank, prio_rank, str(card.get("repo") or ""), int(card.get("number") or 0))


def _pick_harness_for_unlabeled(
    wip_counts: Mapping[str, int],
    wip_caps: Mapping[str, int],
    claim_counts: Mapping[str, int],
    rr_cursor: int,
) -> str | None:
    """Pick an open-capacity harness by fewest active WIP -> fewest claims -> round-robin."""
    available = [h for h in HARNESSES if wip_counts.get(h, 0) < wip_caps.get(h, 0)]
    if not available:
        return None
    n = len(HARNESSES)
    available.sort(
        key=lambda h: (
            wip_counts.get(h, 0),
            claim_counts.get(h, 0),
            (HARNESSES.index(h) - rr_cursor) % n,
        )
    )
    return available[0]


def _collect_alert_events(cards: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for card in cards:
        card_id = str(card.get("id") or "")
        if not card_id:
            continue
        state = str(card.get("state") or "").lower()
        col = str(card.get("column") or "").lower()
        labels = [str(lbl).strip().lower() for lbl in (card.get("labels") or []) if str(lbl).strip()]
        linked_prs = card.get("linked_prs") or []
        has_ready_pr = any(
            isinstance(pr, Mapping) and not pr.get("draft", False)
            for pr in linked_prs
        )

        if state == "open" and (card.get("needs_chris") or "needs-chris" in labels):
            events.append({"key": f"{card_id}:needs-chris", "kind": "needs-chris", "card": card})

        if state == "open" and (
            col == "pending_review"
            or any(lbl in READY_FOR_REVIEW_LABELS for lbl in labels)
            or has_ready_pr
        ):
            events.append({"key": f"{card_id}:ready-for-review", "kind": "ready-for-review", "card": card})

        if state == "closed" or col == "done":
            events.append({"key": f"{card_id}:completed", "kind": "completed", "card": card})
    return events


def _format_dispatch_message(card: Mapping[str, Any], harness: str) -> tuple[str, str]:
    repo = str(card.get("repo") or "")
    number = card.get("number")
    title = str(card.get("title") or "")
    url = str(card.get("url") or "")
    priority = card.get("priority") or "unranked"
    labels = ", ".join(str(x) for x in (card.get("labels") or [])) or "none"
    lane = str(card.get("lane") or "unassigned")
    subject = f"[Swarm:{harness}] {repo}#{number}: {title}"[:80]
    body = (
        f"Autonomous Scrumban Swarm claimed **{repo}#{number}** for harness `{harness}`.\n\n"
        f"- **Title:** {title}\n"
        f"- **URL:** {url}\n"
        f"- **Priority:** {priority}\n"
        f"- **Lane:** {lane}\n"
        f"- **Labels:** {labels}\n"
        f"- **Harness:** `{harness}`\n\n"
        "Issue moved to `status:in-progress`. Reply or mark `ready-for-review` / `needs-chris` when done or gated."
    )
    return subject, body


def _format_alert_message(kind: str, card: Mapping[str, Any]) -> tuple[str, str, str]:
    repo = str(card.get("repo") or "")
    number = card.get("number")
    title = str(card.get("title") or "")
    url = str(card.get("url") or "")
    priority = card.get("priority") or "unranked"
    labels = ", ".join(str(x) for x in (card.get("labels") or [])) or "none"
    if kind == "needs-chris":
        subject = f"[Needs Chris] {repo}#{number}: {title}"[:80]
        importance = "high"
        headline = "Issue transitioned into **needs-chris** and requires decision/input."
    elif kind == "ready-for-review":
        subject = f"[Ready for Review] {repo}#{number}: {title}"[:80]
        importance = "normal"
        headline = "Issue is **ready for review** (or has a linked PR ready)."
    else:
        subject = f"[Completed] {repo}#{number}: {title}"[:80]
        importance = "normal"
        headline = "Issue has **completed / closed**."
    body = (
        f"{headline}\n\n"
        f"- **Issue:** {repo}#{number}\n"
        f"- **Title:** {title}\n"
        f"- **URL:** {url}\n"
        f"- **Priority:** {priority}\n"
        f"- **Labels:** {labels}\n"
    )
    return subject, body, importance


def run_swarm_tick(
    board: Mapping[str, Any],
    state_path: Path,
    *,
    wip_caps: Mapping[str, int] | None = None,
    agent_mail: Any | None = None,
    github_mutator: Any | None = None,
    agent_mail_configured: bool | None = None,
    now_fn: Callable[[], datetime] | None = None,
) -> dict[str, Any]:
    """Run one deterministic Swarm pull-loop tick.

    Returns a summary dict with claimed issues, alerts sent, and updated status.
    """
    now_dt = _utc_now(now_fn)
    now_iso = now_dt.isoformat()
    configured = (agent_mail is not None) if agent_mail_configured is None else bool(agent_mail_configured)
    caps = dict(DEFAULT_WIP_CAPS if wip_caps is None else wip_caps)
    state = load_swarm_state(state_path, agent_mail_configured=configured)
    cards = [c for c in (board.get("cards") or []) if isinstance(c, Mapping)]
    wip_counts = _compute_wip_counts(cards)

    alerts_sent: list[dict[str, Any]] = []
    claimed: list[dict[str, Any]] = []
    errors: list[str] = []

    # 1. Baseline seeding or deduplicated alert notifications (needs-chris / review / done)
    alert_events = _collect_alert_events(cards)
    if not state.get("seeded"):
        for ev in alert_events:
            state["notified_events"][ev["key"]] = now_iso
        state["seeded"] = True
    elif configured and agent_mail is not None:
        for ev in alert_events:
            ev_key = ev["key"]
            if ev_key in state["notified_events"]:
                continue
            subject, body, importance = _format_alert_message(ev["kind"], ev["card"])
            try:
                res = agent_mail.send_message(
                    to=[GROK_ALERT_RECIPIENT],
                    subject=subject,
                    body_md=body,
                    importance=importance,
                    idempotency_key=f"swarm-alert:{ev_key}",
                )
            except Exception as exc:
                err_msg = f"alert {ev_key} failed: {exc}"
                errors.append(err_msg)
                state["last_error"] = err_msg
                continue
            state["notified_events"][ev_key] = now_iso
            alerts_sent.append(
                {
                    "key": ev_key,
                    "kind": ev["kind"],
                    "recipient": GROK_ALERT_RECIPIENT,
                    "message_id": (res or {}).get("message_id") if isinstance(res, Mapping) else None,
                }
            )
            save_swarm_state(state_path, state)

    # 2. Auto-claim loop (strictly gated on active + Agent Mail configured)
    active = (not state.get("paused", False)) and configured and agent_mail is not None
    if active:
        candidates = [c for c in cards if _is_eligible_for_claim(c, state["dispatched"])]
        candidates.sort(key=_candidate_sort_key)

        for card in candidates:
            if not any(wip_counts[h] < caps.get(h, 0) for h in HARNESSES):
                break

            explicit = card.get("budget")
            if explicit in HARNESSES:
                if wip_counts[explicit] >= caps.get(explicit, 0):
                    continue
                chosen = str(explicit)
            else:
                chosen = _pick_harness_for_unlabeled(
                    wip_counts=wip_counts,
                    wip_caps=caps,
                    claim_counts=state["claim_counts"],
                    rr_cursor=int(state.get("rr_cursor", 0)),
                )
                if chosen is None:
                    break

            card_id = str(card["id"])
            recipient = HARNESS_RECIPIENTS[chosen]
            subject, body = _format_dispatch_message(card, chosen)
            importance = "high" if card.get("priority") == "P0" else "normal"

            # Dispatch to Agent Mail first; if dispatch fails, never mutate GitHub or record as dispatched.
            try:
                mail_res = agent_mail.send_message(
                    to=[recipient],
                    subject=subject,
                    body_md=body,
                    importance=importance,
                    idempotency_key=f"swarm-dispatch:{card_id}",
                )
            except Exception as exc:
                err_msg = f"dispatch {card_id} to {recipient} failed: {exc}"
                errors.append(err_msg)
                state["last_error"] = err_msg
                break

            # Mutate GitHub labels into In Progress.
            if github_mutator is not None:
                try:
                    github_mutator.claim_issue(
                        repo=str(card["repo"]),
                        number=int(card["number"]),
                        current_labels=list(card.get("labels") or []),
                        harness=chosen,
                    )
                except Exception as exc:
                    err_msg = f"github claim {card_id} failed after dispatch: {exc}"
                    errors.append(err_msg)
                    state["last_error"] = err_msg

            msg_id = (mail_res or {}).get("message_id") if isinstance(mail_res, Mapping) else None
            entry = {
                "id": card_id,
                "harness": chosen,
                "recipient": recipient,
                "dispatched_at": now_iso,
                "message_id": msg_id,
                "title": str(card.get("title") or ""),
                "url": str(card.get("url") or ""),
            }
            state["dispatched"][card_id] = entry
            wip_counts[chosen] = wip_counts.get(chosen, 0) + 1
            state["claim_counts"][chosen] = int(state["claim_counts"].get(chosen, 0)) + 1
            state["rr_cursor"] = (HARNESSES.index(chosen) + 1) % len(HARNESSES)
            state["last_dispatch_at"] = now_iso
            if not errors:
                state["last_error"] = None
            claimed.append(entry)
            save_swarm_state(state_path, state)

    state["last_tick_at"] = now_iso
    if not errors and active:
        state["last_error"] = None
    save_swarm_state(state_path, state)

    return {
        "ok": True,
        "active": active,
        "claimed": claimed,
        "alerts_sent": alerts_sent,
        "errors": errors,
        "wip": {
            h: {
                "current": wip_counts.get(h, 0),
                "cap": caps.get(h, 0),
                "claims": int(state["claim_counts"].get(h, 0)),
            }
            for h in HARNESSES
        },
        "state": state,
    }


def build_swarm_status(
    state: Mapping[str, Any],
    *,
    wip_caps: Mapping[str, int],
    wip_counts: Mapping[str, int] | None = None,
    interval_sec: int = DEFAULT_INTERVAL_SEC,
    agent_mail_configured: bool = False,
    token_source: str = "",
) -> dict[str, Any]:
    counts = dict(wip_counts or {h: 0 for h in HARNESSES})
    claim_counts = state.get("claim_counts") if isinstance(state.get("claim_counts"), Mapping) else {}
    paused_flag = bool(state.get("paused", False))

    if not agent_mail_configured:
        effective_state = "paused"
        active = False
        pause_reason: str | None = "missing_agent_mail_token"
    elif paused_flag:
        effective_state = "paused"
        active = False
        pause_reason = "user_paused"
    else:
        effective_state = "active"
        active = True
        pause_reason = None

    dispatched = state.get("dispatched") if isinstance(state.get("dispatched"), Mapping) else {}
    recent = sorted(
        (dict(v, id=k) for k, v in dispatched.items() if isinstance(v, Mapping)),
        key=lambda item: str(item.get("dispatched_at") or ""),
        reverse=True,
    )[:MAX_RECENT_DISPATCHES]

    return {
        "ok": True,
        "active": active,
        "paused": paused_flag,
        "effective_state": effective_state,
        "pause_reason": pause_reason,
        "agent_mail_configured": agent_mail_configured,
        "agent_mail_token_source": token_source,
        "wip": {
            h: {
                "current": int(counts.get(h, 0)),
                "cap": int(wip_caps.get(h, DEFAULT_WIP_CAPS[h])),
                "claims": int(claim_counts.get(h, 0)),
            }
            for h in HARNESSES
        },
        "interval_sec": int(interval_sec),
        "last_tick_at": state.get("last_tick_at"),
        "last_dispatch_at": state.get("last_dispatch_at"),
        "recent_dispatches": recent,
        "last_error": state.get("last_error"),
    }


class SwarmController:
    """Thread-safe controller + background daemon thread for the Scrumban Swarm."""

    def __init__(
        self,
        *,
        env: Mapping[str, str] | None = None,
        state_path: Path | None = None,
        board_fn: Callable[[bool], dict[str, Any]] | None = None,
        agent_mail_factory: Callable[[], Any | None] | None = None,
        mutator_factory: Callable[[], Any | None] | None = None,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._env = env
        self.state_path = state_path or resolve_state_path(env)
        self._board_fn = board_fn or (lambda refresh: get_scrumban_board(refresh=refresh, fixture=False))
        self._agent_mail_factory = agent_mail_factory or (lambda: AgentMailClient.from_environment(self._env))
        self._mutator_factory = mutator_factory or self._default_mutator_factory
        self._now_fn = now_fn or (lambda: datetime.now(timezone.utc))
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_wip_counts: dict[str, int] = {h: 0 for h in HARNESSES}

    def _default_mutator_factory(self) -> GitHubIssueMutator | None:
        try:
            return GitHubIssueMutator.from_environment(self._env)
        except Exception:
            return None

    def _token_status(self) -> tuple[bool, str]:
        token, hint = resolve_agent_mail_token(self._env)
        return bool(token), hint

    def status(self, board: Mapping[str, Any] | None = None) -> dict[str, Any]:
        configured, hint = self._token_status()
        caps = resolve_wip_caps(self._env)
        interval = resolve_interval_sec(self._env)
        with self._lock:
            state = load_swarm_state(self.state_path, agent_mail_configured=configured)
            if board is not None:
                cards = [c for c in (board.get("cards") or []) if isinstance(c, Mapping)]
                self._last_wip_counts = _compute_wip_counts(cards)
            counts = dict(self._last_wip_counts)
        return build_swarm_status(
            state,
            wip_caps=caps,
            wip_counts=counts,
            interval_sec=interval,
            agent_mail_configured=configured,
            token_source=hint,
        )

    def toggle(self, paused: bool | None = None, board: Mapping[str, Any] | None = None) -> dict[str, Any]:
        configured, hint = self._token_status()
        caps = resolve_wip_caps(self._env)
        interval = resolve_interval_sec(self._env)
        with self._lock:
            state = load_swarm_state(self.state_path, agent_mail_configured=configured)
            if paused is None:
                state["paused"] = not bool(state.get("paused", False))
            else:
                state["paused"] = bool(paused)
            save_swarm_state(self.state_path, state)
            if board is not None:
                cards = [c for c in (board.get("cards") or []) if isinstance(c, Mapping)]
                self._last_wip_counts = _compute_wip_counts(cards)
            counts = dict(self._last_wip_counts)
        return build_swarm_status(
            state,
            wip_caps=caps,
            wip_counts=counts,
            interval_sec=interval,
            agent_mail_configured=configured,
            token_source=hint,
        )

    def tick_once(self, refresh: bool = True) -> dict[str, Any]:
        configured, _hint = self._token_status()
        caps = resolve_wip_caps(self._env)
        board = self._board_fn(refresh)
        cards = [c for c in (board.get("cards") or []) if isinstance(c, Mapping)]
        agent_mail = self._agent_mail_factory() if configured else None
        mutator = self._mutator_factory()
        with self._lock:
            self._last_wip_counts = _compute_wip_counts(cards)
            result = run_swarm_tick(
                board=board,
                state_path=self.state_path,
                wip_caps=caps,
                agent_mail=agent_mail,
                github_mutator=mutator,
                agent_mail_configured=configured and agent_mail is not None,
                now_fn=self._now_fn,
            )
            self._last_wip_counts = {h: result["wip"][h]["current"] for h in HARNESSES}
            return result

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._run_loop,
                name="scrumban-swarm-loop",
                daemon=True,
            )
            self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)

    def _run_loop(self) -> None:
        # Short initial delay so HTTP server finishes binding before first tick.
        if self._stop_event.wait(3.0):
            return
        while not self._stop_event.is_set():
            interval = resolve_interval_sec(self._env)
            try:
                self.tick_once(refresh=False)
            except Exception as exc:
                log.warning("scrumban swarm tick error: %s", exc)
            if self._stop_event.wait(float(interval)):
                break


_DEFAULT_CONTROLLER: SwarmController | None = None
_DEFAULT_LOCK = threading.Lock()


def get_swarm_controller() -> SwarmController:
    global _DEFAULT_CONTROLLER
    with _DEFAULT_LOCK:
        if _DEFAULT_CONTROLLER is None:
            _DEFAULT_CONTROLLER = SwarmController()
        return _DEFAULT_CONTROLLER
