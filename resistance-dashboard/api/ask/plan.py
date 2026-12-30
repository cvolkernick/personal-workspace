"""POST /api/ask/plan — Grok meal/workout, or honest empty. JSON only."""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler
from urllib.parse import urlparse

from api.ask._json import resolve_user, write_json
from api.dashboard import dashboard_body


def _read_json(handler: BaseHTTPRequestHandler) -> dict:
    try:
        length = int(handler.headers.get("Content-Length") or 0)
    except (TypeError, ValueError):
        length = 0
    raw = handler.rfile.read(length) if length > 0 else b"{}"
    if not raw:
        return {}
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def ask_plan_body(headers, payload=None, *, user=None, dashboard=None, query: str = ""):
    user, err = resolve_user(headers, user)
    if err:
        return err
    from rt_dashboard.grok_planner import (
        generate_grok_plans,
        honest_empty_meal,
        honest_empty_workout,
    )

    if dashboard is None:
        dash_status, dashboard = dashboard_body(headers)
        if dash_status != 200:
            return dash_status, dashboard
    nut = dashboard.get("nutrition_store") or {}
    rec = dashboard.get("recovery") or {}
    sessions = dashboard.get("sessions") or []
    wo = dashboard.get("workout_store") or {}
    from rt_dashboard.workout_store import brief_sessions

    pack = wo.get("training_pack") or {}
    brief = pack.get("sessions") or brief_sessions(sessions, limit=5)
    from rt_dashboard.training_day import (
        current_plan_day,
        last_wake_from,
        payload_plan_day,
    )

    meta = dashboard.get("meta") if isinstance(dashboard.get("meta"), dict) else {}
    day = current_plan_day(
        last_wake_at=last_wake_from(payload=dashboard),
        tz_name=meta.get("timezone") or None,
    )
    if str(meta.get("training_day") or "")[:10] == day:
        day = payload_plan_day(dashboard)
    inputs = rec.get("inputs") if isinstance(rec.get("inputs"), dict) else {}
    recovery = {
        "label": rec.get("label"),
        "score": rec.get("score"),
        "reasons": (rec.get("reasons") or [])[:4],
        "sparse": rec.get("sparse"),
        "rest_if_recovery_below": (wo.get("goals") or {}).get(
            "rest_if_recovery_below"
        )
        or 40,
    }
    if rec.get("rhr_under_recovered") or inputs.get("rhr_under_recovered"):
        recovery["rhr_under_recovered"] = True
    from rt_dashboard.ai_planner import force_requested, public_snapshot

    letter = wo.get("next_session_type") or pack.get("next_session_type")
    result = generate_grok_plans(
        str(user["id"]),
        targets=nut.get("targets") or {},
        consumed=nut.get("today_consumed") or {},
        food_logs_today=nut.get("food_logs_today") or [],
        recovery=recovery,
        sessions_brief=brief,
        sessions=sessions,
        goals=wo.get("goals") or {},
        catalog=wo.get("catalog") or {},
        next_session_type=letter,
        inventory=nut.get("inventory"),
        equipment=wo.get("equipment"),
        as_of=str(day)[:10],
        force=force_requested(query, payload),
        weighins=list((dashboard.get("health") or {}).get("weight") or [])
        if isinstance(dashboard.get("health"), dict)
        else None,
    )
    from rt_dashboard.agent_plan import persist_grok_result
    persist = persist_grok_result(str(user["id"]), str(day)[:10], result)
    result = dict(result)
    result["persist"] = persist
    result["ai_planner"] = public_snapshot(str(user["id"]))
    if not result.get("ok"):
        err = str(result.get("error") or "")
        workout = result.get("workout") if isinstance(result.get("workout"), dict) else None
        if "Connect SuperGrok" not in err:
            from rt_dashboard.agent_plan import fallback_workout

            fallback = fallback_workout(
                {
                    "day": str(day)[:10],
                    "sessions": sessions,
                    "goals": wo.get("goals") or {},
                    "recovery": recovery,
                    "catalog": wo.get("catalog") or {},
                    "equipment": wo.get("equipment") if isinstance(wo.get("equipment"), dict) else None,
                },
                str(letter or "").strip().lower() or None,
                err,
                str(user["id"]),
                str(day)[:10],
            )
            if fallback:
                workout = fallback
        return 200, {
            "ok": False,
            "error": result.get("error"),
            "meal": result.get("meal") or honest_empty_meal(),
            "workout": workout or honest_empty_workout(),
            "persist": persist,
            "ai_planner": result["ai_planner"],
        }
    return 200, result


class handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        from api.workout._util import dispatch_client_route

        parsed = urlparse(getattr(self, "path", "") or "")
        payload = _read_json(self)
        routed = dispatch_client_route(
            self.headers,
            parsed.query,
            "POST",
            payload=payload,
            path=parsed.path,
            client_host=(self.client_address or ("", 0))[0],
        )
        if routed is not None:
            status, body = routed
        else:
            status, body = ask_plan_body(self.headers, payload, query=parsed.query)
        write_json(self, status, body)

    def do_GET(self) -> None:
        from api.workout._util import dispatch_client_route

        parsed = urlparse(getattr(self, "path", "") or "")
        routed = dispatch_client_route(
            self.headers, parsed.query, "GET", payload={}, path=parsed.path
        )
        if routed is not None:
            status, body = routed
            write_json(self, status, body)
            return
        write_json(self, 405, {"ok": False, "error": "method_not_allowed"})

    def log_message(self, format: str, *args) -> None:
        return


app = handler
application = handler
