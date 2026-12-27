"""Unit tests for server.py read tools and helpers (HTTP mocked via httpx.MockTransport)."""

from __future__ import annotations

import datetime as dt
import importlib.util
import sys
import types
from pathlib import Path
from typing import Any

import httpx
import pytest

HERE = Path(__file__).resolve().parents[1]
TOKEN = "FAKE-read-token-test-001"
_REAL_HTTPX_CLIENT = httpx.Client


def _load_server():
    spec = importlib.util.spec_from_file_location("fitdash_server_read_tools_sut", HERE / "server.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    try:
        import mcp.server.mcpserver  # noqa: F401
        import mcp.server.mcpserver.exceptions  # noqa: F401
    except ImportError:
        stub_exc = types.ModuleType("mcp.server.mcpserver.exceptions")

        class _ToolError(Exception):
            pass

        stub_exc.ToolError = _ToolError

        stub_mcpserver = types.ModuleType("mcp.server.mcpserver")

        class _MCPServer:
            def __init__(self, name: str) -> None:
                self.name = name

            def tool(self):
                def decorator(fn):
                    return fn

                return decorator

        stub_mcpserver.MCPServer = _MCPServer

        stub_server = types.ModuleType("mcp.server")
        stub_server.mcpserver = stub_mcpserver
        stub_mcp = types.ModuleType("mcp")
        stub_mcp.server = stub_server

        injected = {
            "mcp": stub_mcp,
            "mcp.server": stub_server,
            "mcp.server.mcpserver": stub_mcpserver,
            "mcp.server.mcpserver.exceptions": stub_exc,
        }
        saved = {k: sys.modules.get(k) for k in injected}
        sys.modules.update(injected)
        try:
            spec.loader.exec_module(mod)
        finally:
            for k, prev in saved.items():
                if prev is None:
                    sys.modules.pop(k, None)
                else:
                    sys.modules[k] = prev
        return mod
    spec.loader.exec_module(mod)
    return mod


srv = _load_server()


class Recorder:
    """MockTransport handler mirroring test_inventory_tools.py."""

    def __init__(self, responses: dict[tuple[str, str], Any]) -> None:
        self.responses = responses
        self.seen: list[httpx.Request] = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.seen.append(req)
        key = (req.method, req.url.path)
        entry = self.responses.get(key, (200, {"ok": True}))
        if callable(entry):
            return entry(req)
        if isinstance(entry, Exception):
            raise entry
        status, body = entry
        if isinstance(body, str):
            return httpx.Response(status, text=body)
        return httpx.Response(status, json=body)


def _install_transport(monkeypatch: pytest.MonkeyPatch, handler) -> None:
    transport = httpx.MockTransport(handler)

    def _client_factory(*args, **kwargs):
        kwargs.pop("proxy", None)
        kwargs["transport"] = transport
        return _REAL_HTTPX_CLIENT(*args, **kwargs)

    monkeypatch.setattr(srv.httpx, "Client", _client_factory)


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    tok_file = tmp_path / "fitdash_agent_token"
    tok_file.write_text(TOKEN + "\n", encoding="utf-8")
    monkeypatch.setenv("FITDASH_AGENT_TOKEN_FILE", str(tok_file))
    monkeypatch.setenv("FITDASH_API_BASE", "https://fitdash.test")
    monkeypatch.setenv("FITDASH_PROXY", "")

    def _forbid_live(req: httpx.Request) -> httpx.Response:
        raise AssertionError(f"unexpected HTTP call: {req.method} {req.url}")

    _install_transport(monkeypatch, _forbid_live)


# ---------------------------------------------------------------- helpers


def test_check_date_valid_and_empty():
    assert srv._check_date("end_date", None) is None
    assert srv._check_date("end_date", "") is None
    assert srv._check_date("end_date", "2026-10-19") == "2026-10-19"
    assert srv._check_date("as_of", "2024-02-29") == "2024-02-29"


@pytest.mark.parametrize("bad", ["10/19/2026", "2026-13-01", "2026-02-30", "not-a-date", "2026-10-19T00:00:00"])
def test_check_date_rejects_invalid_formats(bad):
    with pytest.raises(srv.FitDashError, match="end_date must be YYYY-MM-DD"):
        srv._check_date("end_date", bad)


def test_num_conversions_and_fallbacks():
    assert srv._num(None) is None
    assert srv._num(0) == 0.0
    assert srv._num(42) == 42.0
    assert srv._num(-3.5) == -3.5
    assert srv._num("185.25") == 185.25
    assert srv._num(" 12 ") == 12.0
    assert srv._num("") is None
    assert srv._num("abc") is None
    assert srv._num({}) is None
    assert srv._num([]) is None


# ---------------------------------------------------------------- get_today


TODAY_PAYLOAD = {
    "ok": True,
    "today": {
        "date": "2026-11-10",
        "bodyweight_lbs": 181.4,
        "bodyweight_date": "2026-11-10",
        "body_fat_pct": 12.3,
        "body_fat_date": "2026-11-09",
        "body_fat_14d_avg": 12.5,
        "steps": 9450,
        "nutrition": {
            "calories": 1850,
            "protein_g": 165,
            "targets": {"calories": 2100, "protein_g": 180},
            "meals": [
                {"label": "Breakfast", "calories": 550},
                {"label": "Lunch", "calories": 700},
                {"label": "Dinner", "calories": 600},
            ],
        },
        "workout": {
            "session_type": "Upper A",
            "is_rest_day": False,
            "next_session_type": "Lower A",
            "session_closed_today": True,
            "message": "Solid session",
            "plan_exercises": [
                {"name": "Bench Press", "sets": 4, "reps": 6, "weight_lbs": 205, "target": "RPE 8", "extra": "drop"},
                {"name": "Pull-Up", "sets": 3, "reps": 10, "notes": "ignored"},
            ],
            "logged_exercises": [
                {"name": "Bench Press", "sets": 4, "volume": 4920, "extra": "drop"},
            ],
        },
        "hydration_wake": {"consumed": 2400, "target": 3000, "status": "on_track", "extra": 1},
        "wake_window": {"pct_charged": 74, "summary": "Good", "hours_until_empty": 5.5, "internal": True},
    },
    "week": {
        "start": "2026-11-09",
        "end": "2026-11-15",
        "nutrition": {"calories": 4100, "protein_g": 350, "carbs_g": 400},
        "logged_sessions": [{"date": "2026-11-09"}, {"date": "2026-11-10"}],
        "daily_bodyweight": [{"date": "2026-11-09", "lbs": 181.8}],
        "daily_steps": [{"date": "2026-11-09", "steps": 10200}],
    },
    "main_lifts": {
        "Bench Press": [
            {"date": "2026-11-03", "best_e1rm": 238.12, "top_set": "200x6"},
            {"date": "2026-11-10", "best_e1rm": 246.36, "top_set": "205x6"},
        ],
        "Squat": [
            {"date": "2026-11-08", "best_e1rm": None, "top_set": "275x5"},
        ],
        "Deadlift": [],
    },
    "phase_barometer": {"phase": "cut", "score": 0.8},
    "guardrails": {
        "flag": "green",
        "tiles": [
            {"id": "protein", "status": "ok", "value": "165g", "reason": "near target", "debug": "skip"},
        ],
    },
    "coach_card": {"recommendation": "Hold calories steady", "weeks": [{"ignored": True}]},
}


def test_get_today_trims_and_maps_fields(monkeypatch):
    rec = Recorder({("GET", "/api/agent/today"): (200, TODAY_PAYLOAD)})
    _install_transport(monkeypatch, rec)

    out = srv.get_today()

    assert len(rec.seen) == 1
    assert rec.seen[0].url.path == "/api/agent/today"
    assert rec.seen[0].headers["authorization"] == f"Bearer {TOKEN}"
    assert out["date"] == "2026-11-10"
    assert out["bodyweight"] == 181.4
    assert out["bodyweight_date"] == "2026-11-10"
    assert out["body_fat_pct"] == 12.3
    assert out["body_fat_date"] == "2026-11-09"
    assert out["body_fat_14d_avg"] == 12.5
    assert out["steps"] == 9450
    assert out["nutrition"] == {
        "calories": 1850,
        "protein_g": 165,
        "targets": {"calories": 2100, "protein_g": 180},
        "meals": ["Breakfast", "Lunch", "Dinner"],
    }
    assert out["workout"] == {
        "session_type": "Upper A",
        "is_rest_day": False,
        "next_session_type": "Lower A",
        "session_closed_today": True,
        "message": "Solid session",
        "plan": [
            {"name": "Bench Press", "sets": 4, "reps": 6, "weight_lbs": 205, "target": "RPE 8"},
            {"name": "Pull-Up", "sets": 3, "reps": 10},
        ],
        "logged": [{"name": "Bench Press", "sets": 4, "volume": 4920}],
    }
    assert out["hydration"] == {"consumed": 2400, "target": 3000, "status": "on_track"}
    assert out["wake_window"] == {"pct_charged": 74, "summary": "Good", "hours_until_empty": 5.5}
    assert out["week"] == {
        "start": "2026-11-09",
        "end": "2026-11-15",
        "nutrition_total": {"calories": 4100, "protein_g": 350},
        "sessions_logged": 2,
        "daily_bodyweight": [{"date": "2026-11-09", "lbs": 181.8}],
        "daily_steps": [{"date": "2026-11-09", "steps": 10200}],
    }
    assert out["main_lifts"] == {
        "Bench Press": {"last_date": "2026-11-10", "e1rm": 246.4, "top_set": "205x6", "sessions_90d": 2},
        "Squat": {"last_date": "2026-11-08", "e1rm": 0, "top_set": "275x5", "sessions_90d": 1},
    }
    assert out["phase"] == "cut"
    assert out["guardrails"] == {
        "flag": "green",
        "tiles": [{"id": "protein", "status": "ok", "value": "165g", "reason": "near target"}],
    }
    assert out["coach_recommendation"] == "Hold calories steady"


def test_get_today_handles_sparse_payload(monkeypatch):
    rec = Recorder({("GET", "/api/agent/today"): (200, {"ok": True})})
    _install_transport(monkeypatch, rec)

    out = srv.get_today()

    assert out["date"] is None
    assert out["bodyweight"] is None
    assert out["nutrition"] == {"calories": None, "protein_g": None, "targets": None, "meals": []}
    assert out["workout"]["plan"] == []
    assert out["workout"]["logged"] == []
    assert out["week"]["sessions_logged"] == 0
    assert out["main_lifts"] == {}
    assert out["guardrails"] == {"flag": None, "tiles": []}
    assert out["phase"] is None
    assert out["coach_recommendation"] is None


# ---------------------------------------------------------------- get_macros_30d


def test_get_macros_30d_aggregates_sorts_and_attaches_targets(monkeypatch):
    logs_body = {
        "ok": True,
        "data": {
            "meals_as_of": "2026-10-30T21:00:00Z",
            "meals": [
                {"date": "2026-10-30T08:00:00", "calories": "600.26", "protein_g": 45, "carbs_g": 60.14, "fat_g": 18.1},
                {"date": "2026-10-30", "calories": 1400.3, "protein_g": "135.4", "carbs_g": None, "fat_g": "bad"},
                {"date": "2026-10-15", "calories": 2200, "protein_g": 180, "carbs_g": 220.1, "fat_g": 62.1},
            ],
        },
    }
    targets_body = {
        "ok": True,
        "data": {
            "phase": "cut",
            "kcal": 2100,
            "macros": {"protein_g": 180, "carbs_g": 210, "fat_g": 60},
            "applied_at": "2026-10-01",
            "extra": "ignored",
        },
    }
    rec = Recorder({
        ("GET", "/api/agent/logs"): (200, logs_body),
        ("GET", "/api/agent/targets"): (200, targets_body),
    })
    _install_transport(monkeypatch, rec)

    out = srv.get_macros_30d(end_date="2026-10-30")

    assert [r.url.path for r in rec.seen] == ["/api/agent/logs", "/api/agent/targets"]
    assert rec.seen[0].url.params["from"] == "2026-10-01"
    assert rec.seen[0].url.params["to"] == "2026-10-30"
    assert rec.seen[0].headers["authorization"] == f"Bearer {TOKEN}"
    assert out["from"] == "2026-10-01"
    assert out["to"] == "2026-10-30"
    assert out["days_logged"] == 2
    assert out["as_of"] == "2026-10-30T21:00:00Z"
    assert out["days"] == [
        {"date": "2026-10-15", "calories": 2200.0, "protein_g": 180.0, "carbs_g": 220.1, "fat_g": 62.1, "meals": 1},
        {"date": "2026-10-30", "calories": 2000.6, "protein_g": 180.4, "carbs_g": 60.1, "fat_g": 18.1, "meals": 2},
    ]
    assert out["average_per_logged_day"] == {
        "calories": 2100.3,
        "protein_g": 180.2,
        "carbs_g": 140.1,
        "fat_g": 40.1,
    }
    assert out["targets"] == {
        "phase": "cut",
        "kcal": 2100,
        "macros": {"protein_g": 180, "carbs_g": 210, "fat_g": 60},
        "applied_at": "2026-10-01",
    }


def test_get_macros_30d_default_end_date_and_empty_meals(monkeypatch):
    monkeypatch.setattr(srv, "_today_et", lambda: dt.date(2026, 11, 15))
    rec = Recorder({
        ("GET", "/api/agent/logs"): (200, {"ok": True, "data": {"meals": [], "meals_as_of": None}}),
        ("GET", "/api/agent/targets"): (200, {"ok": True, "data": {}}),
    })
    _install_transport(monkeypatch, rec)

    out = srv.get_macros_30d()

    assert out["from"] == "2026-10-17"
    assert out["to"] == "2026-11-15"
    assert rec.seen[0].url.params["from"] == "2026-10-17"
    assert rec.seen[0].url.params["to"] == "2026-11-15"
    assert out["days_logged"] == 0
    assert out["days"] == []
    assert out["average_per_logged_day"] == {"calories": None, "protein_g": None, "carbs_g": None, "fat_g": None}


def test_get_macros_30d_degrades_gracefully_when_targets_fail(monkeypatch):
    rec = Recorder({
        ("GET", "/api/agent/logs"): (
            200,
            {"ok": True, "data": {"meals": [{"date": "2026-10-20", "calories": 1900, "protein_g": 170}]}},
        ),
        ("GET", "/api/agent/targets"): (503, {"error": "targets unavailable"}),
    })
    _install_transport(monkeypatch, rec)

    out = srv.get_macros_30d(end_date="2026-10-30")

    assert out["days_logged"] == 1
    assert "error" in out["targets"]
    assert "503" in out["targets"]["error"]
    assert TOKEN not in out["targets"]["error"]


def test_get_macros_30d_rejects_invalid_end_date_without_http(monkeypatch):
    rec = Recorder({})
    _install_transport(monkeypatch, rec)

    with pytest.raises(srv.FitDashError, match="end_date must be YYYY-MM-DD"):
        srv.get_macros_30d(end_date="2026/10/30")
    assert rec.seen == []


# ---------------------------------------------------------------- get_recent_food_logs


def test_get_recent_food_logs_sorts_trims_and_caps(monkeypatch):
    monkeypatch.setattr(srv, "_today_et", lambda: dt.date(2026, 11, 10))
    logs_body = {
        "ok": True,
        "data": {
            "from": "2026-11-08",
            "to": "2026-11-10",
            "meals_as_of": "2026-11-10T19:00:00Z",
            "meals": [
                {
                    "date": "2026-11-09",
                    "time": "12:30",
                    "name": "Chicken Bowl",
                    "meal_type": "lunch",
                    "calories": 650,
                    "protein_g": 55,
                    "carbs_g": 65,
                    "fat_g": 16,
                    "serving_label": "1 bowl",
                    "log_id": "drop-1",
                    "source": "app",
                },
                {
                    "date": "2026-11-10",
                    "time": "08:00",
                    "name": "Oats",
                    "meal_type": "breakfast",
                    "calories": 420,
                    "protein_g": 30,
                    "carbs_g": 55,
                    "fat_g": 8,
                    "serving_label": "1 cup",
                    "log_id": "drop-2",
                },
                {
                    "date": "2026-11-10",
                    "time": "18:15",
                    "name": "Salmon Plate",
                    "meal_type": "dinner",
                    "calories": 710,
                    "protein_g": 52,
                    "carbs_g": 48,
                    "fat_g": 28,
                    "serving_label": "1 plate",
                },
            ],
        },
    }
    rec = Recorder({("GET", "/api/agent/logs"): (200, logs_body)})
    _install_transport(monkeypatch, rec)

    out = srv.get_recent_food_logs(days=3, limit=2)

    assert rec.seen[0].url.params["from"] == "2026-11-08"
    assert rec.seen[0].url.params["to"] == "2026-11-10"
    assert out["from"] == "2026-11-08"
    assert out["to"] == "2026-11-10"
    assert out["count"] == 3
    assert out["returned"] == 2
    assert out["as_of"] == "2026-11-10T19:00:00Z"
    assert [m["name"] for m in out["meals"]] == ["Salmon Plate", "Oats"]
    assert set(out["meals"][0].keys()) == {
        "date",
        "time",
        "name",
        "meal_type",
        "calories",
        "protein_g",
        "carbs_g",
        "fat_g",
        "serving_label",
    }


def test_get_recent_food_logs_bounds_and_validation(monkeypatch):
    monkeypatch.setattr(srv, "_today_et", lambda: dt.date(2026, 11, 10))
    rec = Recorder({("GET", "/api/agent/logs"): (200, {"ok": True, "data": {"meals": []}})})
    _install_transport(monkeypatch, rec)

    for bad_days in (0, -1, 31):
        with pytest.raises(srv.FitDashError, match="days must be 1-30"):
            srv.get_recent_food_logs(days=bad_days)
    for bad_limit in (0, -5, 201):
        with pytest.raises(srv.FitDashError, match="limit must be 1-200"):
            srv.get_recent_food_logs(limit=bad_limit)
    assert rec.seen == []

    srv.get_recent_food_logs(days=1, limit=1)
    assert rec.seen[-1].url.params["from"] == "2026-11-10"
    assert rec.seen[-1].url.params["to"] == "2026-11-10"

    srv.get_recent_food_logs(days=30, limit=200)
    assert rec.seen[-1].url.params["from"] == "2026-10-12"
    assert rec.seen[-1].url.params["to"] == "2026-11-10"


# ---------------------------------------------------------------- get_recent_workouts


def test_get_recent_workouts_sorts_newest_first_and_caps(monkeypatch):
    monkeypatch.setattr(srv, "_today_et", lambda: dt.date(2026, 11, 14))
    logs_body = {
        "ok": True,
        "data": {
            "from": "2026-11-01",
            "to": "2026-11-14",
            "sessions_as_of": "2026-11-14T20:00:00Z",
            "sessions": [
                {"date": "2026-11-04", "session_type": "Lower A", "volume": 14200, "exercises": []},
                {"date": "2026-11-13", "session_type": "Upper B", "volume": 11800, "exercises": [{"name": "OHP"}]},
                {"date": "2026-11-09", "session_type": "Upper A", "volume": 12500, "exercises": []},
            ],
        },
    }
    rec = Recorder({("GET", "/api/agent/logs"): (200, logs_body)})
    _install_transport(monkeypatch, rec)

    out = srv.get_recent_workouts(days=14, limit=2)

    assert rec.seen[0].url.params["from"] == "2026-11-01"
    assert rec.seen[0].url.params["to"] == "2026-11-14"
    assert out["from"] == "2026-11-01"
    assert out["to"] == "2026-11-14"
    assert out["count"] == 3
    assert out["returned"] == 2
    assert out["as_of"] == "2026-11-14T20:00:00Z"
    assert [s["date"] for s in out["sessions"]] == ["2026-11-13", "2026-11-09"]
    assert out["sessions"][0]["exercises"] == [{"name": "OHP"}]


def test_get_recent_workouts_bounds_empty_and_validation(monkeypatch):
    monkeypatch.setattr(srv, "_today_et", lambda: dt.date(2026, 11, 14))
    rec = Recorder({("GET", "/api/agent/logs"): (200, {"ok": True, "data": {}})})
    _install_transport(monkeypatch, rec)

    for bad_days in (0, -2, 93):
        with pytest.raises(srv.FitDashError, match="days must be 1-92"):
            srv.get_recent_workouts(days=bad_days)
    for bad_limit in (0, -1, 51):
        with pytest.raises(srv.FitDashError, match="limit must be 1-50"):
            srv.get_recent_workouts(limit=bad_limit)
    assert rec.seen == []

    out = srv.get_recent_workouts(days=1, limit=1)
    assert out["count"] == 0
    assert out["returned"] == 0
    assert out["sessions"] == []
    assert rec.seen[-1].url.params["from"] == "2026-11-14"

    srv.get_recent_workouts(days=92, limit=50)
    assert rec.seen[-1].url.params["from"] == "2026-08-15"
    assert rec.seen[-1].url.params["to"] == "2026-11-14"


# ---------------------------------------------------------------- get_steps_history


def test_get_steps_history_params_and_key_filtering(monkeypatch):
    payload = {
        "ok": True,
        "schema": "steps_history.v1",
        "tz": "America/New_York",
        "as_of": "2026-11-15",
        "from": "2026-10-19",
        "to": "2026-11-15",
        "days": [{"date": "2026-11-15", "steps": 10120, "rolling_7d": 9800}],
        "weeks": [{"start": "2026-11-09", "avg_steps": 9850}],
        "step_target": 10000,
        "coverage": {"logged_days": 27, "total_days": 28},
        "generated_at": "2026-11-15T22:00:00Z",
        "debug": "must_be_trimmed",
    }
    rec = Recorder({("GET", "/api/agent/steps_history"): (200, payload)})
    _install_transport(monkeypatch, rec)

    out = srv.get_steps_history(weeks=4, end_date="2026-11-15")

    assert rec.seen[0].url.path == "/api/agent/steps_history"
    assert dict(rec.seen[0].url.params) == {"weeks": "4", "end": "2026-11-15"}
    assert rec.seen[0].headers["authorization"] == f"Bearer {TOKEN}"
    assert set(out.keys()) == {"schema", "tz", "as_of", "from", "to", "days", "weeks", "step_target", "coverage"}
    assert out["step_target"] == 10000
    assert out["coverage"] == {"logged_days": 27, "total_days": 28}


def test_get_steps_history_omits_end_param_when_unset(monkeypatch):
    rec = Recorder({("GET", "/api/agent/steps_history"): (200, {"ok": True, "step_target": 9000})})
    _install_transport(monkeypatch, rec)

    srv.get_steps_history()
    assert dict(rec.seen[-1].url.params) == {"weeks": "8"}

    srv.get_steps_history(weeks=1, end_date="")
    assert dict(rec.seen[-1].url.params) == {"weeks": "1"}

    srv.get_steps_history(weeks=13, end_date=None)
    assert dict(rec.seen[-1].url.params) == {"weeks": "13"}


@pytest.mark.parametrize("bad_weeks", [0, -1, 14, 4.5, "8", None])
def test_get_steps_history_rejects_invalid_weeks(monkeypatch, bad_weeks):
    rec = Recorder({})
    _install_transport(monkeypatch, rec)

    with pytest.raises(srv.FitDashError, match="weeks must be an integer 1-13"):
        srv.get_steps_history(weeks=bad_weeks)
    assert rec.seen == []


def test_get_steps_history_rejects_invalid_end_date(monkeypatch):
    rec = Recorder({})
    _install_transport(monkeypatch, rec)

    with pytest.raises(srv.FitDashError, match="end_date must be YYYY-MM-DD"):
        srv.get_steps_history(weeks=4, end_date="11-15-2026")
    assert rec.seen == []


# ---------------------------------------------------------------- transport / auth error handling


def test_read_tool_error_paths_never_leak_token(monkeypatch):
    _install_transport(monkeypatch, Recorder({("GET", "/api/agent/today"): (401, {"error": "unauthorized"})}))
    with pytest.raises(srv.FitDashError) as ei:
        srv.get_today()
    assert "401" in str(ei.value) and "token" in str(ei.value)
    assert TOKEN not in str(ei.value)

    _install_transport(
        monkeypatch,
        Recorder({("GET", "/api/agent/today"): (500, {"error": "backend failure"})}),
    )
    with pytest.raises(srv.FitDashError, match="500.*backend failure"):
        srv.get_today()

    _install_transport(
        monkeypatch,
        Recorder({("GET", "/api/agent/today"): (502, "bad gateway")}),
    )
    with pytest.raises(srv.FitDashError, match="502.*bad gateway"):
        srv.get_today()

    _install_transport(
        monkeypatch,
        Recorder({("GET", "/api/agent/today"): (200, {"ok": False, "error": "stale cache"})}),
    )
    with pytest.raises(srv.FitDashError, match="ok:false.*stale cache"):
        srv.get_today()

    _install_transport(monkeypatch, Recorder({("GET", "/api/agent/today"): (200, "not-json")}))
    with pytest.raises(srv.FitDashError, match="not JSON"):
        srv.get_today()

    def _boom(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused " + req.headers["authorization"])

    _install_transport(monkeypatch, _boom)
    with pytest.raises(srv.FitDashError) as ei:
        srv.get_today()
    assert "unreachable" in str(ei.value)
    assert TOKEN not in str(ei.value)


def test_missing_or_empty_token_file_raises_without_http(monkeypatch, tmp_path):
    rec = Recorder({})
    _install_transport(monkeypatch, rec)

    monkeypatch.setenv("FITDASH_AGENT_TOKEN_FILE", str(tmp_path / "missing_token"))
    with pytest.raises(srv.FitDashError, match="unreadable"):
        srv.get_today()

    empty_tok = tmp_path / "empty_token"
    empty_tok.write_text("   \n", encoding="utf-8")
    monkeypatch.setenv("FITDASH_AGENT_TOKEN_FILE", str(empty_tok))
    with pytest.raises(srv.FitDashError, match="empty"):
        srv.get_today()

    assert rec.seen == []


def test_live_server_registers_read_tools():
    pytest.importorskip("mcp")
    import asyncio

    mod = _load_server()
    names = {t.name for t in asyncio.run(mod.mcp.list_tools())}
    assert {
        "get_today",
        "get_macros_30d",
        "get_recent_food_logs",
        "get_recent_workouts",
        "get_steps_history",
    } <= names
