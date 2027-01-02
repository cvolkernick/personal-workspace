"""Life Quest MCP client. Reads other systems only through their MCP servers.

FitDash inputs come from tools/fitdash-mcp over stdio. Gig earnings have no
MCP in this repo, so those quests stay locked. The retired gig inbox is not
read unless LIFEQUEST_GIG_INBOX_ENABLED is explicitly on.
"""

from __future__ import annotations

import json
import os
import selectors
import subprocess
import sys
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

MCP_UNAVAILABLE = "needs data: fitdash-mcp unavailable"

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


def mcp_timeout_sec() -> float:
    raw = (os.environ.get("LIFEQUEST_MCP_TIMEOUT") or "10").strip()
    try:
        value = float(raw)
    except ValueError:
        value = 10.0
    return max(0.2, value)


def repo_root() -> Path:
    """Directory that contains resistance-dashboard/ and tools/fitdash-mcp/."""
    here = Path(__file__).resolve()
    for parent in here.parents:
        server = parent / "tools" / "fitdash-mcp" / "server.py"
        if (parent / "resistance-dashboard").is_dir() and server.is_file():
            return parent
    for candidate in (
        Path(os.environ.get("LOCAL_WORKSPACE_DIR") or ""),
        Path.home() / "personal-workspace",
    ):
        if candidate and (candidate / "tools" / "fitdash-mcp" / "server.py").is_file():
            return candidate
    return here.parents[2]


def fitdash_mcp_server() -> Path:
    return repo_root() / "tools" / "fitdash-mcp" / "server.py"


class McpStdioClient:
    """MCP stdio client using newline-delimited JSON-RPC."""

    def __init__(
        self,
        command: List[str],
        env: Optional[dict] = None,
        timeout: Optional[float] = None,
    ):
        self.command = command
        self.env = env
        self.timeout = mcp_timeout_sec() if timeout is None else timeout
        self.deadline = time.monotonic() + self.timeout
        self._proc: Optional[subprocess.Popen] = None
        self._next_id = 1
        self._buf = b""

    def __enter__(self) -> "McpStdioClient":
        self._proc = subprocess.Popen(
            self.command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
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
        self.close()

    def close(self) -> None:
        proc = self._proc
        self._proc = None
        if not proc:
            return
        for stream in (proc.stdin, proc.stdout):
            try:
                if stream:
                    stream.close()
            except Exception:
                pass
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=1)
            except Exception:
                proc.kill()
                try:
                    proc.wait(timeout=1)
                except Exception:
                    pass

    def list_tools(self) -> dict:
        return self._rpc("tools/list", {})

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
        call_deadline = min(self.deadline, time.monotonic() + self.timeout)
        self._write({"jsonrpc": "2.0", "id": msg_id, "method": method, "params": params})
        while True:
            msg = self._read(call_deadline)
            if msg.get("id") == msg_id:
                if "error" in msg:
                    raise RuntimeError(str(msg["error"])[:200])
                result = msg.get("result")
                return result if isinstance(result, dict) else {}

    def _write(self, payload: dict) -> None:
        proc = self._proc
        if not proc or not proc.stdin:
            raise RuntimeError("MCP server is not running")
        proc.stdin.write((json.dumps(payload) + "\n").encode("utf-8"))
        proc.stdin.flush()

    def _read(self, deadline: float) -> dict:
        proc = self._proc
        if not proc or not proc.stdout:
            raise RuntimeError("MCP server is not running")
        while b"\n" not in self._buf:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self.close()
                raise TimeoutError(MCP_UNAVAILABLE)
            sel = selectors.DefaultSelector()
            try:
                sel.register(proc.stdout, selectors.EVENT_READ)
                ready = sel.select(remaining)
            finally:
                sel.close()
            if not ready:
                self.close()
                raise TimeoutError(MCP_UNAVAILABLE)
            chunk = os.read(proc.stdout.fileno(), 4096)
            if not chunk:
                raise RuntimeError("MCP server closed")
            self._buf += chunk
        line, _, rest = self._buf.partition(b"\n")
        self._buf = rest
        text = line.decode("utf-8").strip()
        if not text:
            return self._read(deadline)
        return json.loads(text)


def fitdash_mcp_command() -> List[str]:
    raw = (os.environ.get("LIFEQUEST_FITDASH_MCP_CMD") or "").strip()
    if raw:
        return raw.split()
    python = (os.environ.get("LIFEQUEST_FITDASH_MCP_PYTHON") or "").strip() or sys.executable
    return [python, str(fitdash_mcp_server())]


def _range(today: date) -> tuple[str, str]:
    start = today - timedelta(days=91)
    return start.isoformat(), today.isoformat()


def _plan_range(today: date) -> tuple[str, str]:
    """Life Quest scores today's plan and the current Mon–Sun week only."""
    monday = today - timedelta(days=today.weekday())
    return monday.isoformat(), today.isoformat()


def tool_unavailable(tool: str) -> str:
    return f"needs data: {tool} unavailable"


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
    plan_start, plan_end = _plan_range(day)
    missing: List[str] = []
    sleep: List[dict] = []
    nutrition: List[dict] = []
    food_logs: List[dict] = []
    sessions: List[dict] = []
    plans: Dict[str, dict] = {}
    labs = None

    session: Optional[McpStdioClient] = None

    def _close_session() -> None:
        nonlocal session
        if session is not None:
            session.close()
            session = None

    def _call(name: str, args: Optional[dict] = None) -> dict:
        nonlocal session
        if call_tool is not None:
            return call_tool(name, args)
        if session is None:
            session = McpStdioClient(fitdash_mcp_command(), env=os.environ.copy())
            session.__enter__()
        return session.call_tool(name, args)

    def _fail(tool: str) -> None:
        missing.append(tool_unavailable(tool))
        if call_tool is None:
            _close_session()

    try:
        try:
            sleep_body = _call("get_sleep_history", {"from_date": start, "to_date": end})
            data = sleep_body.get("data") if isinstance(sleep_body.get("data"), dict) else sleep_body
            sleep = [row for row in (data.get("nights") or []) if isinstance(row, dict)]
        except Exception:
            _fail("get_sleep_history")

        try:
            logs = _call("fitdash_logs", {"from_date": start, "to_date": end})
            nutrition, food_logs, sessions = _protein_rows(logs)
        except Exception:
            _fail("fitdash_logs")

        try:
            plan_body = _call("get_workout_plans", {"from_date": plan_start, "to_date": plan_end})
            data = plan_body.get("data") if isinstance(plan_body.get("data"), dict) else plan_body
            for row in data.get("plans") or []:
                if isinstance(row, dict) and row.get("date") and isinstance(row.get("plan"), dict):
                    plans[str(row["date"])[:10]] = row["plan"]
        except Exception:
            _fail("get_workout_plans")

        try:
            labs = _call("get_labs", {})
        except Exception:
            _fail("get_labs")
    finally:
        _close_session()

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
