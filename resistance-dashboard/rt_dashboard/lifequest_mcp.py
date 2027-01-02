"""Life Quest MCP client. Reads other systems only through their MCP servers.

FitDash inputs come from tools/fitdash-mcp over stdio. Gig earnings have no
MCP in this repo, so those quests stay locked. The retired gig inbox is not
read unless LIFEQUEST_GIG_INBOX_ENABLED is explicitly on.
"""

from __future__ import annotations

import json
import os
import subprocess
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

REPO = Path(__file__).resolve().parents[2]
DEFAULT_FITDASH_MCP = REPO / "tools" / "fitdash-mcp" / "server.py"

LOCK_GIG_MCP = "needs source: gig earnings MCP"
LOCK_SLEEP_MCP = "needs source: fitdash-mcp get_sleep_history"
LOCK_PROTEIN_MCP = "needs source: fitdash-mcp fitdash_logs"
LOCK_TRAINING_MCP = "needs source: fitdash-mcp get_recent_workouts"
LOCK_PLAN_MCP = "needs source: fitdash-mcp get_workout_plans"
LOCK_LABS_MCP = "needs source: fitdash-mcp get_labs"

ToolCaller = Callable[[str, Optional[dict]], dict]


def gig_inbox_enabled() -> bool:
    return (os.environ.get("LIFEQUEST_GIG_INBOX_ENABLED") or "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


def locked_gig() -> dict:
    return {
        "path": None,
        "present": False,
        "empty": True,
        "avg": None,
        "daily": [],
        "weekly": [],
        "files": [],
        "has_instacart_column": False,
        "lock_reason": LOCK_GIG_MCP,
        "needs_data": True,
    }


class McpStdioClient:
    """Minimal MCP stdio client (Content-Length JSON-RPC)."""

    def __init__(self, command: List[str], env: Optional[dict] = None, timeout: float = 30.0):
        self.command = command
        self.env = env
        self.timeout = timeout
        self._proc: Optional[subprocess.Popen] = None
        self._next_id = 1

    def __enter__(self) -> "McpStdioClient":
        self._proc = subprocess.Popen(
            self.command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=self.env,
        )
        self._rpc(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "lifequest", "version": "1"},
            },
        )
        self._notify("notifications/initialized")
        return self

    def __exit__(self, *exc) -> None:
        proc = self._proc
        self._proc = None
        if not proc:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
        except Exception:
            pass
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except Exception:
            proc.kill()

    def call_tool(self, name: str, arguments: Optional[dict] = None) -> dict:
        result = self._rpc("tools/call", {"name": name, "arguments": arguments or {}})
        if result.get("isError"):
            raise RuntimeError(f"MCP tool {name} failed")
        content = result.get("content") or []
        if content and isinstance(content[0], dict) and content[0].get("type") == "text":
            text = content[0].get("text") or "{}"
            parsed = json.loads(text)
            return parsed if isinstance(parsed, dict) else {"value": parsed}
        if isinstance(result.get("structuredContent"), dict):
            return result["structuredContent"]
        return result if isinstance(result, dict) else {}

    def _notify(self, method: str) -> None:
        self._write({"jsonrpc": "2.0", "method": method})

    def _rpc(self, method: str, params: dict) -> dict:
        msg_id = self._next_id
        self._next_id += 1
        self._write({"jsonrpc": "2.0", "id": msg_id, "method": method, "params": params})
        while True:
            msg = self._read()
            if msg.get("id") == msg_id:
                if "error" in msg:
                    raise RuntimeError(str(msg["error"])[:200])
                result = msg.get("result")
                return result if isinstance(result, dict) else {}

    def _write(self, payload: dict) -> None:
        proc = self._proc
        if not proc or not proc.stdin:
            raise RuntimeError("MCP server is not running")
        raw = json.dumps(payload).encode("utf-8")
        proc.stdin.write(f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii") + raw)
        proc.stdin.flush()

    def _read(self) -> dict:
        proc = self._proc
        if not proc or not proc.stdout:
            raise RuntimeError("MCP server is not running")
        headers = {}
        while True:
            line = proc.stdout.readline()
            if not line:
                err = b""
                if proc.stderr:
                    err = proc.stderr.read() or b""
                raise RuntimeError(f"MCP server closed ({err[:160]!r})")
            if line in (b"\r\n", b"\n"):
                break
            key, _, value = line.decode("ascii", "replace").partition(":")
            headers[key.strip().lower()] = value.strip()
        length = int(headers.get("content-length") or "0")
        body = proc.stdout.read(length)
        return json.loads(body.decode("utf-8"))


def fitdash_mcp_command() -> List[str]:
    raw = (os.environ.get("LIFEQUEST_FITDASH_MCP_CMD") or "").strip()
    if raw:
        return raw.split()
    return ["python3", str(DEFAULT_FITDASH_MCP)]


def _range(today: date) -> tuple[str, str]:
    start = today - timedelta(days=91)
    return start.isoformat(), today.isoformat()


def _protein_rows(logs: dict) -> tuple[list, list]:
    data = logs.get("data") if isinstance(logs.get("data"), dict) else logs
    meals = data.get("meals") or []
    by_day: Dict[str, float] = {}
    food_logs = []
    for meal in meals:
        if not isinstance(meal, dict):
            continue
        day = str(meal.get("date") or "")[:10]
        protein = meal.get("protein_g")
        food_logs.append(
            {"date": day, "protein_g": protein, "log_id": meal.get("log_id")}
        )
        if day and protein is not None:
            by_day[day] = by_day.get(day, 0.0) + float(protein)
    nutrition = [
        {"date": day, "protein_g": grams, "record_id": f"nutrition:{day}"}
        for day, grams in sorted(by_day.items())
    ]
    sessions = []
    for sess in data.get("sessions") or []:
        if isinstance(sess, dict):
            sessions.append(sess)
    return nutrition, food_logs, sessions


def load_sources_via_mcp(
    user_id: str = "",
    *,
    today: Optional[str] = None,
    call_tool: Optional[ToolCaller] = None,
) -> dict:
    """Return the score_sources payload. Never reads FitDash stores or the gig inbox."""
    day = date.fromisoformat(today) if today else date.today()
    start, end = _range(day)
    missing: List[str] = []
    sleep: List[dict] = []
    nutrition: List[dict] = []
    food_logs: List[dict] = []
    sessions: List[dict] = []
    plans: Dict[str, dict] = {}
    labs = None

    def _call(name: str, args: Optional[dict] = None) -> dict:
        if call_tool is not None:
            return call_tool(name, args)
        raise RuntimeError("no MCP caller")

    client_cm = None
    try:
        if call_tool is None:
            env = os.environ.copy()
            client_cm = McpStdioClient(fitdash_mcp_command(), env=env)
            client = client_cm.__enter__()

            def _call(name: str, args: Optional[dict] = None) -> dict:
                return client.call_tool(name, args)

        try:
            sleep_body = _call("get_sleep_history", {"from_date": start, "to_date": end})
            data = sleep_body.get("data") if isinstance(sleep_body.get("data"), dict) else sleep_body
            sleep = [row for row in (data.get("nights") or []) if isinstance(row, dict)]
        except Exception:
            missing.append(LOCK_SLEEP_MCP)

        try:
            logs = _call("fitdash_logs", {"from_date": start, "to_date": end})
            nutrition, food_logs, sessions = _protein_rows(logs)
        except Exception:
            missing.append(LOCK_PROTEIN_MCP)
            missing.append(LOCK_TRAINING_MCP)

        try:
            plan_body = _call("get_workout_plans", {"from_date": start, "to_date": end})
            data = plan_body.get("data") if isinstance(plan_body.get("data"), dict) else plan_body
            for row in data.get("plans") or []:
                if isinstance(row, dict) and row.get("date") and isinstance(row.get("plan"), dict):
                    plans[str(row["date"])[:10]] = row["plan"]
        except Exception:
            missing.append(LOCK_PLAN_MCP)

        try:
            labs = _call("get_labs", {})
        except Exception:
            missing.append(LOCK_LABS_MCP)
    except Exception:
        missing.extend(
            [LOCK_SLEEP_MCP, LOCK_PROTEIN_MCP, LOCK_TRAINING_MCP, LOCK_PLAN_MCP, LOCK_LABS_MCP]
        )
    finally:
        if client_cm is not None:
            client_cm.__exit__(None, None, None)

    gig = locked_gig()
    if gig_inbox_enabled():
        # Disabled by default. The box-cron inbox copy is retired.
        from .lifequest import load_gig_inbox

        gig = load_gig_inbox()

    return {
        "gig": gig,
        "sleep": sleep,
        "nutrition": nutrition,
        "food_logs": food_logs,
        "sessions": sessions,
        "plans": plans,
        "labs": labs,
        "mcp_missing": missing,
        "user_id": user_id,
    }
