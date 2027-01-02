"""Life Quest MCP client. Reads other systems only through their MCP servers.

FitDash inputs come from tools/fitdash-mcp over stdio. Gig earnings come from
tools/cash-streams-mcp over stdio. Each server has its own timeout and failure
isolation.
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
from typing import Callable, Dict, List, Optional

MCP_UNAVAILABLE = "needs data: fitdash-mcp unavailable"
CASH_MCP_UNAVAILABLE = "needs data: cash-streams-mcp unavailable"

LOCK_SLEEP_MCP = "needs source: fitdash-mcp get_sleep_history"
LOCK_PROTEIN_MCP = "needs source: fitdash-mcp fitdash_logs"
LOCK_TRAINING_MCP = "needs source: fitdash-mcp get_recent_workouts"
LOCK_PLAN_MCP = "needs source: fitdash-mcp get_workout_plans"
LOCK_LABS_MCP = "needs source: fitdash-mcp get_labs"

ToolCaller = Callable[[str, Optional[dict]], dict]


def unavailable_gig(reason: str = CASH_MCP_UNAVAILABLE) -> dict:
    return {
        "path": None,
        "present": False,
        "empty": True,
        "avg": None,
        "daily": [],
        "weekly": [],
        "files": [],
        "has_instacart_column": False,
        "lock_reason": reason,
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
    """Directory that contains resistance-dashboard/ and tools/."""
    here = Path(__file__).resolve()
    for parent in here.parents:
        fitdash = parent / "tools" / "fitdash-mcp" / "server.py"
        if (parent / "resistance-dashboard").is_dir() and fitdash.is_file():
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


def cash_mcp_server() -> Path:
    return repo_root() / "tools" / "cash-streams-mcp" / "server.py"


class McpStdioClient:
    """MCP stdio client using newline-delimited JSON-RPC."""

    def __init__(
        self,
        command: List[str],
        env: Optional[dict] = None,
        timeout: Optional[float] = None,
        unavailable: str = MCP_UNAVAILABLE,
    ):
        self.command = command
        self.env = env
        self.timeout = mcp_timeout_sec() if timeout is None else timeout
        self.deadline = time.monotonic() + self.timeout
        self.unavailable = unavailable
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
                raise TimeoutError(self.unavailable)
            sel = selectors.DefaultSelector()
            try:
                sel.register(proc.stdout, selectors.EVENT_READ)
                ready = sel.select(remaining)
            finally:
                sel.close()
            if not ready:
                self.close()
                raise TimeoutError(self.unavailable)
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


def cash_mcp_command() -> List[str]:
    raw = (os.environ.get("LIFEQUEST_CASH_MCP_CMD") or "").strip()
    if raw:
        return raw.split()
    python = (os.environ.get("LIFEQUEST_CASH_MCP_PYTHON") or "").strip() or sys.executable
    return [python, str(cash_mcp_server())]


def _range(today: date) -> tuple[str, str]:
    start = today - timedelta(days=91)
    return start.isoformat(), today.isoformat()


def _plan_range(today: date) -> tuple[str, str]:
    """Life Quest scores today's plan and the current Mon–Sun week only."""
    monday = today - timedelta(days=today.weekday())
    return monday.isoformat(), today.isoformat()


def _daily_windows(today: date) -> List[tuple[str, str]]:
    """Daily gig rows from launch (or the prior week) through today, in 92-day pages."""
    launch = date(2027, 1, 4)
    start = launch if today >= launch else today - timedelta(days=6)
    windows: List[tuple[str, str]] = []
    cursor = start
    while cursor <= today:
        page_end = min(today, cursor + timedelta(days=91))
        windows.append((cursor.isoformat(), page_end.isoformat()))
        cursor = page_end + timedelta(days=1)
    return windows or [(today.isoformat(), today.isoformat())]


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


def _week_monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def load_gig_via_mcp(
    *,
    today: date,
    call_tool: Optional[ToolCaller] = None,
) -> dict:
    """Read gig earnings through cash-streams-mcp. Never reads producer files here."""
    session: Optional[McpStdioClient] = None

    def _close() -> None:
        nonlocal session
        if session is not None:
            session.close()
            session = None

    def _call(name: str, args: Optional[dict] = None) -> dict:
        nonlocal session
        if call_tool is not None:
            return call_tool(name, args)
        if session is None:
            session = McpStdioClient(
                cash_mcp_command(),
                env=os.environ.copy(),
                timeout=max(mcp_timeout_sec(), 20.0),
                unavailable=CASH_MCP_UNAVAILABLE,
            )
            session.__enter__()
        return session.call_tool(name, args)

    daily_rows: List[dict] = []
    weekly_rows: List[dict] = []
    avg = None
    path = None
    has_instacart = False
    failures = 0
    attempted = 0

    try:
        attempted += 1
        try:
            avg_body = _call("get_gig_average", {"window_days": 28})
            avg = {
                "avg_28d": avg_body.get("avg") if avg_body.get("avg") is not None else avg_body.get("avg_28d"),
                "avg_7d": avg_body.get("avg_7d"),
                "as_of": avg_body.get("as_of"),
                "source_file": avg_body.get("source_file") or "get_gig_average",
                "uber": avg_body.get("uber"),
                "lyft": avg_body.get("lyft"),
                "grubhub": avg_body.get("grubhub"),
                "instacart": avg_body.get("instacart"),
            }
            path = avg_body.get("path") or path
        except Exception:
            failures += 1
            if call_tool is None:
                _close()

        for start, end in _daily_windows(today):
            attempted += 1
            try:
                daily_body = _call("get_gig_daily", {"start": start, "end": end})
                path = daily_body.get("path") or path
                has_instacart = has_instacart or bool(daily_body.get("has_instacart_column"))
                for row in daily_body.get("rows") or []:
                    if not isinstance(row, dict) or not row.get("date"):
                        continue
                    daily_rows.append(
                        {
                            "date": str(row["date"])[:10],
                            "uber": row.get("uber"),
                            "lyft": row.get("lyft"),
                            "grubhub": row.get("grubhub"),
                            "instacart": row.get("instacart"),
                            "total": row.get("total"),
                            "source_file": daily_body.get("source_file") or "gig_earnings_daily.csv",
                        }
                    )
                    if row.get("instacart") is not None:
                        has_instacart = True
            except Exception:
                failures += 1
                if call_tool is None:
                    _close()

        monday = _week_monday(date(2026, 12, 7))
        last_monday = _week_monday(today)
        while monday <= last_monday:
            attempted += 1
            try:
                week_body = _call("get_gig_week", {"week_start": monday.isoformat()})
                if week_body.get("total") is not None:
                    weekly_rows.append(
                        {
                            "week_start": week_body.get("week_start") or monday.isoformat(),
                            "week_end": week_body.get("week_end"),
                            "total": week_body.get("total"),
                            "days_covered": week_body.get("days_covered"),
                            "as_of": week_body.get("as_of"),
                            "source_file": week_body.get("source_file") or "get_gig_week",
                        }
                    )
            except Exception:
                failures += 1
                if call_tool is None:
                    _close()
            monday += timedelta(days=7)
    finally:
        _close()

    if failures and failures == attempted:
        return unavailable_gig()

    empty = not (avg and avg.get("avg_28d") is not None) and not daily_rows and not weekly_rows
    return {
        "path": path,
        "present": not empty,
        "empty": empty,
        "avg": avg,
        "daily": daily_rows,
        "weekly": weekly_rows,
        "files": [],
        "has_instacart_column": has_instacart,
        "needs_data": empty,
    }


def load_sources_via_mcp(
    user_id: str = "",
    *,
    today: Optional[str] = None,
    call_tool: Optional[ToolCaller] = None,
    call_cash_tool: Optional[ToolCaller] = None,
) -> dict:
    """Return the score_sources payload. Never reads FitDash stores or gig files."""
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
                    plan = dict(row["plan"])
                    if not plan.get("session_type") and row.get("session_type"):
                        plan["session_type"] = row["session_type"]
                    if not plan.get("workout_type") and row.get("workout_type"):
                        plan["workout_type"] = row["workout_type"]
                    plans[str(row["date"])[:10]] = plan
        except Exception:
            _fail("get_workout_plans")

        try:
            labs = _call("get_labs", {})
        except Exception:
            _fail("get_labs")
    finally:
        _close_session()

    try:
        gig = load_gig_via_mcp(today=day, call_tool=call_cash_tool)
    except Exception:
        gig = unavailable_gig()
        missing.append(CASH_MCP_UNAVAILABLE)

    if gig.get("lock_reason") == CASH_MCP_UNAVAILABLE:
        missing.append(CASH_MCP_UNAVAILABLE)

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
