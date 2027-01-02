"""Client workout-route helpers. Underscore file — not a Vercel function."""

from __future__ import annotations

import json
import logging
from http.server import BaseHTTPRequestHandler

from api.ask._json import auth_required, require_user, write_json
from api.auth.session_util import query_first

PREVIEW_READ_ONLY = {
    "ok": False,
    "error": "preview_read_only",
    "message": "Vercel preview is read-only. Log workouts and edit goals on the Pi FitDash.",
    "readonly": True,
}

_ROUTES = (
    "goals",
    "available",
    "exercise",
    "workouts_finish",
    "workouts_date",
    "workouts",
    "generate",
    "inv_add",
    "inv_remove",
    "inv_stock",
    "inv_update",
    "eq_add",
    "eq_remove",
    "eq_update",
    "meal_plan",
    "meal_generate",
    "meal_swap",
    "meal_grocery",
    "refresh",
    "daily_tasks",
    "daily_tasks_complete",
    "agent_today",
    "agent_generate",
    "trends_export",
    "training_log_pdf",
    "labs",
    "labs_upload",
    "labs_delete",
    "biomarkers",
    "biomarkers_import",
    "biomarkers_context",
    "biomarkers_delete",
    "hsa",
    "lifequest",
    "phase_barometer",
    "targets",
    "restock_retry",
    "restock_cart",
    "restock_confirm",
    "restock",
    "recipes",
    "recipes_delete",
    "recipes_log",
    "recipes_batch",
    "recipes_import",
    "recipes_import_preview",
    "recipes_week",
    "recipes_weeks",
    "agent_grocery",
    "suggestions",
)
_INV_ROUTES = ("inv_add", "inv_remove", "inv_stock", "inv_update")
_EQ_ROUTES = ("eq_add", "eq_remove", "eq_update")
_MEAL_ROUTES = ("meal_plan", "meal_generate")
_LABS_WRITE_ROUTES = ("labs_upload", "labs_delete")
_RESTOCK_WRITE_ROUTES = ("restock_cart", "restock_retry", "restock_confirm")


def read_json(handler: BaseHTTPRequestHandler) -> dict:
    raw_len = handler.headers.get("Content-Length")
    if raw_len is None or raw_len == "":
        length = 0
    else:
        try:
            length = int(raw_len)
        except (TypeError, ValueError):
            return {}
        if length < 0:
            return {}
    raw = handler.rfile.read(length) if length > 0 else b"{}"
    if not raw:
        return {}
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def client_route_name(headers, query: str = "", path: str = "") -> str:
    """Resolve client route from rewrite ?_r= or the original URL."""
    route = query_first(query, "_r")
    if route in _ROUTES:
        return route
    blob = " ".join(
        [
            path or "",
            query or "",
            str((headers or {}).get("x-invoke-path") or ""),
            str((headers or {}).get("X-Invoke-Path") or ""),
            str((headers or {}).get("x-matched-path") or ""),
            str((headers or {}).get("X-Matched-Path") or ""),
            str((headers or {}).get("x-vercel-original-path") or ""),
        ]
    )
    if "/workout/goals" in blob:
        return "goals"
    if "/workout/exercise/available" in blob:
        return "available"
    if "/workout/exercise" in blob:
        return "exercise"
    if "/workout-plan/generate" in blob:
        return "generate"
    if "/api/workouts/finish" in blob:
        return "workouts_finish"
    if "/api/workouts/date" in blob:
        return "workouts_date"
    if "/api/workouts" in blob:
        return "workouts"
    if "/api/inventory/update" in blob:
        return "inv_update"
    if "/api/inventory/add" in blob:
        return "inv_add"
    if "/api/inventory/remove" in blob:
        return "inv_remove"
    if "/api/inventory/stock" in blob:
        return "inv_stock"
    if "/api/equipment/update" in blob:
        return "eq_update"
    if "/api/equipment/add" in blob:
        return "eq_add"
    if "/api/equipment/remove" in blob:
        return "eq_remove"
    if "/api/meal-plan/generate" in blob:
        return "meal_generate"
    if "/api/meal-plan/swap" in blob:
        return "meal_swap"
    if "/api/meal-plan/grocery" in blob:
        return "meal_grocery"
    if "/api/meal-plan" in blob:
        return "meal_plan"
    if "/api/refresh" in blob:
        return "refresh"
    if "/api/daily-tasks/complete" in blob:
        return "daily_tasks_complete"
    if "/api/daily-tasks" in blob:
        return "daily_tasks"
    if "/api/agent/generate-plan" in blob or "/agent/generate-plan" in blob:
        return "agent_generate"
    if "/api/trends/export" in blob or "/trends/export" in blob:
        return "trends_export"
    if "/api/training-log.pdf" in blob or "/training-log.pdf" in blob:
        return "training_log_pdf"
    if "/api/agent/today" in blob:
        return "agent_today"
    if "/api/agent/grocery" in blob:
        return "agent_grocery"
    if "/api/biomarkers/import" in blob:
        return "biomarkers_import"
    if "/api/biomarkers/context" in blob:
        return "biomarkers_context"
    if "/api/biomarkers/delete" in blob:
        return "biomarkers_delete"
    if "/api/biomarkers" in blob:
        return "biomarkers"
    if "/api/labs/upload" in blob:
        return "labs_upload"
    if "/api/labs/delete" in blob:
        return "labs_delete"
    if "/api/labs" in blob:
        return "labs"
    if "/api/hsa" in blob:
        return "hsa"
    if "/api/lifequest" in blob:
        return "lifequest"
    if "/api/phase-barometer" in blob or "/phase-barometer" in blob:
        return "phase_barometer"
    if "/api/targets" in blob:
        return "targets"
    if "/api/restock/retry" in blob:
        return "restock_retry"
    if "/api/restock/cart" in blob:
        return "restock_cart"
    if "/api/restock/confirm" in blob:
        return "restock_confirm"
    if "/api/restock" in blob:
        return "restock"
    if "/api/recipes/delete" in blob:
        return "recipes_delete"
    if "/api/recipes/log" in blob:
        return "recipes_log"
    if "/api/recipes/batch" in blob:
        return "recipes_batch"
    if "/api/recipes/import/preview" in blob:
        return "recipes_import_preview"
    if "/api/recipes/import" in blob:
        return "recipes_import"
    if "/api/recipes/weeks" in blob:
        return "recipes_weeks"
    if "/api/recipes/week" in blob:
        return "recipes_week"
    if "/api/recipes" in blob:
        return "recipes"
    if "/api/muscle-suggestions" in blob:
        return "suggestions"
    return ""


def goals_body(headers):
    user, err = require_user(headers)
    if err:
        return err
    from rt_dashboard.workout_store import load_workspace_goals

    goals, src = load_workspace_goals()
    return 200, {
        "ok": True,
        "goals": goals,
        "source": src,
        "readonly": True,
        "write": {"ok": False, "readonly": True},
    }


def available_body(headers):
    user, err = require_user(headers)
    if err:
        return err
    from rt_dashboard.custom_movements import load_universe_catalog
    from rt_dashboard.library_store import apply_library_overlay, load_library_overlay
    from rt_dashboard.workout_store import (
        apply_goals_volume_caps,
        catalog_names,
        load_workspace_goals,
    )

    uid = str(user.get("id") or "")
    goals, goals_src = load_workspace_goals()
    catalog, cat_srcs = load_universe_catalog(uid)
    overlay, overlay_src = load_library_overlay(uid)
    catalog = apply_library_overlay(catalog, overlay)
    catalog = apply_goals_volume_caps(catalog, goals)
    return 200, {
        "ok": True,
        "readonly": False,
        "catalog": catalog,
        "names": catalog_names(catalog),
        "sources": {
            "catalog": cat_srcs.get("catalog"),
            "custom": cat_srcs.get("custom"),
            "goals": goals_src,
            "library": overlay_src,
        },
        "write": {"ok": False, "readonly": False},
    }


def _loaded_weighins():
    """Weigh-ins when Health loaded. ``None`` means the pull failed — do not guess."""
    from api.dashboard import _load_health

    try:
        health, _errors = _load_health()
    except Exception:  # noqa: BLE001
        return None
    if getattr(health, "error", None):
        return None
    return list(getattr(health, "weight", None) or [])


def _annotate_assisted(sessions, weighins) -> None:
    if sessions is None or weighins is None:
        return
    from rt_dashboard.assisted_load import apply_assisted_effective_loads

    apply_assisted_effective_loads(sessions, weighins)


def training_log_pdf_body(headers, query: str = ""):
    """Signed-in weekly lifts PDF. Same Turso sessions as the dashboard."""
    user, err = require_user(headers)
    if err:
        return err
    from api.dashboard import _load_sessions
    from rt_dashboard.training_log_pdf import training_log_from_store

    sessions, errors, _source = _load_sessions(str(user.get("id") or "default"))
    _annotate_assisted(sessions, _loaded_weighins())
    store_error = "; ".join(str(item) for item in (errors or []) if str(item).strip())
    return training_log_from_store(sessions, query, store_error=store_error)


def workouts_body(headers):
    user, err = require_user(headers)
    if err:
        return err
    from api.dashboard import _load_sessions
    from rt_dashboard.turso_http import turso_enabled

    sessions, errors, source = _load_sessions(str(user.get("id") or "default"))
    _annotate_assisted(sessions, _loaded_weighins())
    out = []
    for s in sessions or []:
        if hasattr(s, "to_dict"):
            out.append(s.to_dict())
        elif isinstance(s, dict):
            out.append(s)
    writable = turso_enabled()
    return 200, {
        "ok": True,
        "readonly": not writable,
        "sessions": out,
        "session_count": len(out),
        "source": source,
        "error": "; ".join(errors) if errors else None,
        "write": {
            "ok": False,
            "readonly": not writable,
            "path": "turso" if writable else None,
            "verified_on_readback": False,
        },
    }


def _write_denied(headers):
    user, err = require_user(headers)
    if err:
        return err
    return 403, dict(PREVIEW_READ_ONLY)


def goals_write(headers):
    return _write_denied(headers)


def available_write(headers, payload=None):
    """Apply an explicit library add/remove. Cookie-less 401. Failed persist is 5xx."""
    user, err = require_user(headers)
    if err:
        return err
    payload = payload if isinstance(payload, dict) else {}
    eid = str(payload.get("id") or "").strip()
    if not eid:
        return 400, {"ok": False, "error": "exercise id required"}
    available = bool(payload.get("available", True))
    uid = str(user.get("id") or "")
    from rt_dashboard.custom_movements import load_universe_catalog
    from rt_dashboard.equipment_store import load_preview_equipment
    from rt_dashboard.library_store import (
        apply_library_overlay,
        load_library_overlay,
        save_library_overlay,
        set_library_available,
    )
    from rt_dashboard.workout_planner import movement_feasible, normalize_exercise
    from rt_dashboard.workout_store import apply_goals_volume_caps, load_workspace_goals

    catalog, catalog_srcs = load_universe_catalog(uid)
    match = None
    for raw in catalog.get("exercises") or []:
        if isinstance(raw, dict) and str(raw.get("id") or "") == eid:
            try:
                match = normalize_exercise(raw)
            except ValueError:
                match = None
            break
    if not match:
        return 400, {"ok": False, "error": "exercise not found"}
    if available:
        equipment, _ = load_preview_equipment(uid)
        if not movement_feasible(match, equipment):
            return 400, {
                "ok": False,
                "error": "exercise needs equipment that is not in the inventory",
            }
    try:
        overlay, _src = load_library_overlay(uid)
        updated = set_library_available(overlay, eid, available)
        saved = save_library_overlay(updated, uid)
    except ValueError as exc:
        return 400, {"ok": False, "error": str(exc)}
    except Exception as exc:  # noqa: BLE001
        return 500, {
            "ok": False,
            "error": str(exc) or type(exc).__name__,
            "write": {"ok": False, "source": "turso"},
        }
    goals, _ = load_workspace_goals()
    stamped = apply_goals_volume_caps(apply_library_overlay(catalog, saved), goals)
    return 200, {
        "ok": True,
        "catalog": stamped,
        "library": saved,
        "write": {"ok": True, "source": "turso", "verified_on_readback": True},
        "sources": {
            "catalog": catalog_srcs.get("catalog"),
            "custom": catalog_srcs.get("custom"),
            "library": "turso",
        },
    }


def exercise_write(headers, payload=None):
    """POST /api/workout/exercise — Turso custom universe row + enable.

    Overlay-only enable of an existing catalog.json id is not this path.
    Does not generate or rewrite Today's plan.
    """
    user, err = require_user(headers)
    if err:
        return err
    payload = payload if isinstance(payload, dict) else {}
    uid = str(user.get("id") or "")
    from rt_dashboard.custom_movements import add_library_movement

    try:
        result = add_library_movement(uid, payload)
    except ValueError as exc:
        return 400, {"ok": False, "error": str(exc)}
    except Exception as exc:  # noqa: BLE001
        msg = str(exc) or type(exc).__name__
        if "turso env missing" in msg:
            return 503, {
                "ok": False,
                "error": "turso_env_missing",
                "message": (
                    "Exercise Add needs TURSO_DATABASE_URL and TURSO_AUTH_TOKEN."
                ),
            }
        return 500, {
            "ok": False,
            "error": msg,
            "write": {"ok": False, "source": "turso"},
        }
    return 200, {"ok": True, **result}


def workouts_write(headers, payload=None):
    """POST /api/workouts — Turso upsert. Same shape as inventory_write.

    Cookie-less 401. Failed persist is 5xx. Missing Turso env is a clear
    error (not preview_read_only, not a fake ok).
    """
    user, err = require_user(headers)
    if err:
        return err
    payload = payload if isinstance(payload, dict) else {}
    uid = str(user.get("id") or "default")
    try:
        from api.dashboard import _load_sessions
        from rt_dashboard.pr_detect import apply_auto_prs
        from rt_dashboard.turso_repo import save_preview_session
        from rt_dashboard.workout_log import (
            finalize_logged_session,
            find_same_day_session,
            merge_log_with_history,
            parse_log_body,
        )

        session = parse_log_body(payload)
        history, _hist_err, _hist_src = _load_sessions(uid)
        prior = find_same_day_session(history, session.date, session.session_type)
        submission_id = str(payload.get("submission_id") or "").strip()
        if submission_id and prior is not None and prior.submission_id == submission_id:
            session = prior
        else:
            session = merge_log_with_history(session, history)
            session = finalize_logged_session(
                session,
                existing=prior,
                plan_exercises=payload.get("planned_exercises")
                if isinstance(payload.get("planned_exercises"), list)
                else None,
                submission_id=submission_id,
                week_sessions=history,
            )
        _annotate_assisted([session, *list(history or [])], _loaded_weighins())
        apply_auto_prs(session, history)
        result = save_preview_session(uid, session)
        sessions, errors, source = _load_sessions(uid)
    except ValueError as exc:
        return 400, {"ok": False, "error": str(exc)}
    except Exception as exc:  # noqa: BLE001
        msg = str(exc) or type(exc).__name__
        if "turso env missing" in msg:
            return 503, {
                "ok": False,
                "error": "turso_env_missing",
                "message": (
                    "Workout log needs TURSO_DATABASE_URL and TURSO_AUTH_TOKEN."
                ),
            }
        return 500, {
            "ok": False,
            "error": msg,
            "write": {"ok": False, "source": "turso"},
        }
    pr_names = [e.name for e in session.exercises if e.is_pr]
    head = []
    for s in (sessions or [])[:5]:
        if hasattr(s, "to_dict"):
            head.append(s.to_dict())
        elif isinstance(s, dict):
            head.append(s)
    return 200, {
        "ok": True,
        "write": result,
        "source": source,
        "session_count": len(sessions or []),
        "sessions_head": head,
        "auto_prs": pr_names,
        "session": session.to_dict(),
        "error": "; ".join(errors) if errors else None,
    }


def workouts_finish_write(headers, payload=None):
    """POST /api/workouts/finish — manual override.

    Covered work completes the day and marks the rest skipped. Zero covered
    lifts is a missed session: no streak and no rotation credit. Sets and
    loads already logged are left as they are.
    """
    user, err = require_user(headers)
    if err:
        return err
    payload = payload if isinstance(payload, dict) else {}
    uid = str(user.get("id") or "default")
    try:
        from api.dashboard import _load_sessions
        from rt_dashboard.turso_repo import save_preview_session
        from rt_dashboard.workout_log import finalize_logged_session, find_same_day_session
        from rt_dashboard.session_work import log_day_from_value

        history, _hist_err, _hist_src = _load_sessions(uid)
        tz = str(payload.get("tz") or "") or None
        day = log_day_from_value(payload.get("date") or "", tz_name=tz)
        st = str(payload.get("session_type") or "").lower().strip()
        if st not in ("push", "pull", "legs"):
            return 400, {"ok": False, "error": "session_type must be push, pull, or legs"}
        existing = find_same_day_session(history, day, st)
        if existing is None:
            from rt_dashboard.models import Session

            existing = Session(date=day, session_type=st, exercises=[])
        session = finalize_logged_session(
            existing,
            existing=existing,
            plan_exercises=payload.get("planned_exercises")
            if isinstance(payload.get("planned_exercises"), list)
            else None,
            finish=True,
            week_sessions=history,
        )
        result = save_preview_session(uid, session)
    except ValueError as exc:
        return 400, {"ok": False, "error": str(exc)}
    except Exception as exc:  # noqa: BLE001
        msg = str(exc) or type(exc).__name__
        if "turso env missing" in msg:
            return 503, {
                "ok": False,
                "error": "turso_env_missing",
                "message": "Finish workout needs TURSO_DATABASE_URL and TURSO_AUTH_TOKEN.",
            }
        return 500, {"ok": False, "error": msg, "write": {"ok": False, "source": "turso"}}
    return 200, {
        "ok": True,
        "write": result,
        "session": session.to_dict(),
        "status": session.status,
        "skipped": session.skipped or [],
    }


def workouts_date_write(headers, payload=None):
    """POST /api/workouts/date — move civil date of an existing log in place."""
    user, err = require_user(headers)
    if err:
        return err
    payload = payload if isinstance(payload, dict) else {}
    uid = str(user.get("id") or "default")
    try:
        from api.dashboard import _load_sessions
        from rt_dashboard.turso_repo import relocate_session
        from rt_dashboard.workout_log import (
            find_same_day_session,
            plan_session_date_move,
        )
        from rt_dashboard.workout_planner import next_session_type, ppl_logged_on_day
        from rt_dashboard.workout_store import load_workspace_goals

        history, _hist_err, _hist_src = _load_sessions(uid)
        from_date = str(payload.get("from_date") or payload.get("date") or "")
        to_date = str(payload.get("to_date") or payload.get("new_date") or "")
        session_type = str(payload.get("session_type") or "")
        dest_occupied = (
            str(from_date)[:10] != str(to_date)[:10]
            and find_same_day_session(history, to_date, session_type) is not None
        )
        moved = plan_session_date_move(
            history,
            session_type=session_type,
            from_date=from_date,
            to_date=to_date,
            tz_name=str(payload.get("tz") or "") or None,
        )
        result = relocate_session(uid, moved, from_date)
        sessions, errors, source = _load_sessions(uid)
        goals, _ = load_workspace_goals()
    except ValueError as exc:
        msg = str(exc)
        if msg == "session not found":
            return 404, {"ok": False, "error": msg}
        if msg == "target date already has that session":
            return 409, {"ok": False, "error": msg}
        return 400, {"ok": False, "error": msg}
    except Exception as exc:  # noqa: BLE001
        msg = str(exc) or type(exc).__name__
        if "turso env missing" in msg:
            return 503, {
                "ok": False,
                "error": "turso_env_missing",
                "message": (
                    "Workout date edit needs TURSO_DATABASE_URL and TURSO_AUTH_TOKEN."
                ),
            }
        return 500, {
            "ok": False,
            "error": msg,
            "write": {"ok": False, "source": "turso"},
        }
    head = []
    for s in (sessions or [])[:5]:
        if hasattr(s, "to_dict"):
            head.append(s.to_dict())
        elif isinstance(s, dict):
            head.append(s)
    old_day = str(payload.get("from_date") or "")[:10]
    return 200, {
        "ok": True,
        "write": result,
        "source": source,
        "session_count": len(sessions or []),
        "sessions_head": head,
        "session": moved.to_dict(),
        "from_date": old_day,
        "to_date": moved.date,
        "merged": bool(dest_occupied),
        "old_day_logged": ppl_logged_on_day(sessions or [], old_day),
        "new_day_logged": ppl_logged_on_day(sessions or [], moved.date),
        "next_session_type": next_session_type(sessions or [], goals),
        "error": "; ".join(errors) if errors else None,
    }


def agent_generate_plan_body(headers, payload=None, query: str = "", client_host=None):
    """Cookie-less POST /api/agent/generate-plan. SuperGrok only. No public unauth."""
    from api.auth.session_util import session_from_headers
    from rt_dashboard.agent_plan import ensure_today_grok_plan, house_plan_user_id
    from rt_dashboard.service_auth import service_auth_denied, service_auth_ok

    user = session_from_headers(headers)
    if not user and not service_auth_ok(headers, client_host):
        return 401, service_auth_denied("generate-plan")
    uid = str((user or {}).get("id") or house_plan_user_id())
    force = False
    if isinstance(payload, dict):
        force = bool(payload.get("force"))
    result = ensure_today_grok_plan(
        uid, auto=False, force=force, headers=headers, query=query
    )
    body = {
        "ok": bool(result.get("ok")),
        "skipped": result.get("skipped"),
        "generated": bool(result.get("generated")),
        "plan": result.get("workout") or {},
        "workout": result.get("workout") or {},
        "persist": result.get("persist"),
        "error": result.get("error"),
        "meal": result.get("meal"),
    }
    if result.get("model"):
        body["model"] = result.get("model")
    return 200, body


def generate_body(headers, payload=None):
    """Same Grok/honest-empty workout as /api/ask/plan, keyed as plan."""
    user, err = require_user(headers)
    if err:
        return err
    from api.ask.plan import ask_plan_body

    status, body = ask_plan_body(headers, payload)
    if status != 200:
        return status, body
    plan = body.get("workout") if isinstance(body, dict) else None
    if not isinstance(plan, dict):
        plan = {}
    return 200, {
        "ok": True,
        "plan": plan,
        "error": body.get("error") if isinstance(body, dict) else None,
        "meal": body.get("meal") if isinstance(body, dict) else None,
    }


def meal_plan_body(headers, payload=None):
    """GET/POST /api/meal-plan and /api/meal-plan/generate — Pi generate_meal_plan."""
    user, err = require_user(headers)
    if err:
        return err
    from api.dashboard import dashboard_body

    status, dashboard = dashboard_body(headers)
    if status != 200:
        return status, dashboard
    nut = dashboard.get("nutrition_store") or {}
    plan = nut.get("meal_plan") or {}
    src = nut.get("sources") or {}
    return 200, {
        "ok": True,
        "plan": plan,
        "action": "refresh_meal_plan",
        "sources": {
            "inventory": src.get("inventory"),
            "inventory_sot": src.get("inventory_sot"),
            "inventory_fallback": src.get("inventory_fallback"),
        },
    }


def refresh_body(headers, payload=None):
    """GET/POST /api/refresh — Pi reloads dashboard (which regenerates the meal plan)."""
    user, err = require_user(headers)
    if err:
        return err
    from api.dashboard import dashboard_body

    return dashboard_body(headers)


def stamp_quest_list_ids(daily):
    """Copy a known list_id onto leaves that already have a task_id.

    Does not invent quests or task ids. Vercel/GT payloads sometimes hoist
    list_id to the group or daily root only; Today needs it on the leaf.
    """
    if not isinstance(daily, dict):
        return daily
    root_lid = str(daily.get("list_id") or "").strip() or None
    for group in daily.get("groups") or []:
        if not isinstance(group, dict):
            continue
        group_lid = str(group.get("list_id") or "").strip() or root_lid
        if group_lid and not group.get("list_id"):
            group["list_id"] = group_lid
        for key in ("items", "open_items"):
            for item in group.get(key) or []:
                if not isinstance(item, dict):
                    continue
                if not item.get("task_id"):
                    continue
                if not str(item.get("list_id") or "").strip() and group_lid:
                    item["list_id"] = group_lid
    return daily


def daily_tasks_body(headers, payload=None):
    """GET /api/daily-tasks — ensure_daily_tasks against the GT Fitness list.

    Vercel uses the Google login session (Tasks scope). Pi keeps the file token.
    Missing Tasks permission fails honest (error + local leaves, no invented ids).
    """
    user, err = require_user(headers)
    if err:
        return err
    from api.auth.session_util import session_google_from_headers
    from api.dashboard import dashboard_body
    from rt_dashboard.daily_plan_tasks import ensure_daily_tasks
    from rt_dashboard.gtasks_session import bound_session_google

    status, dashboard = dashboard_body(headers)
    if status != 200:
        return status, dashboard
    today = ((dashboard.get("coach") or {}).get("today")) or {}
    day = today.get("date") or (dashboard.get("meta") or {}).get("local_today")
    bat = dashboard.get("sleep_battery") or (dashboard.get("recovery") or {}).get(
        "sleep_battery"
    )
    google = session_google_from_headers(headers) or {}
    plan_uid = str((user or {}).get("user_id") or (user or {}).get("id") or "") or None
    with bound_session_google(google):
        result = stamp_quest_list_ids(
            ensure_daily_tasks(
                today,
                day=day,
                sleep_battery=bat if isinstance(bat, dict) else None,
                user_id=plan_uid,
            )
        )
    if not result.get("ok"):
        return 200, {
            "ok": False,
            "error": result.get("error") or "Google Tasks not configured",
            "source": result.get("source") or "local_preview",
            "daily_tasks": result,
        }
    return 200, {"ok": True, "daily_tasks": result}


def daily_tasks_complete_body(headers, payload=None, method="POST"):
    """POST /api/daily-tasks/complete — Pi complete_leaf (GT or local).

    Same signed-in gate as GET /api/daily-tasks. Failed complete is 4xx/5xx
    JSON (not a silent 200). Cookie-less is 401, never HTML 404.
    GT-less FitDash-owned quests (``FITDASH_QUEST_GT_SYNC=0``) complete via
    slug + group + date without list_id/task_id.
    """
    user, err = require_user(headers)
    if err:
        return err
    if (method or "POST").upper() != "POST":
        return 405, {"ok": False, "error": "method_not_allowed"}
    payload = payload if isinstance(payload, dict) else {}
    list_id = str(payload.get("list_id") or "").strip()
    task_id = str(payload.get("task_id") or "").strip()
    completed = payload.get("completed", True)
    if isinstance(completed, str):
        completed = completed.lower() in ("1", "true", "yes")
    parent_id = payload.get("parent_id")
    parent_id = str(parent_id).strip() if parent_id else None
    sibling_all_done = payload.get("sibling_all_done")
    from api.auth.session_util import session_google_from_headers
    from rt_dashboard.daily_plan_tasks import complete_leaf
    from rt_dashboard.gtasks_session import bound_session_google

    google = session_google_from_headers(headers) or {}
    try:
        with bound_session_google(google):
            result = complete_leaf(
                list_id,
                task_id,
                completed=bool(completed),
                parent_id=parent_id,
                sibling_all_done=sibling_all_done
                if sibling_all_done is None
                else bool(sibling_all_done),
                group=str(payload.get("group") or "").strip() or None,
                slug=str(payload.get("slug") or "").strip() or None,
                date=str(payload.get("quest_day") or payload.get("date") or "").strip()[:10] or None,
                title=str(payload.get("title") or "").strip() or None,
            )
    except Exception as exc:  # noqa: BLE001
        return 500, {"ok": False, "error": str(exc) or type(exc).__name__}
    if not isinstance(result, dict):
        return 500, {"ok": False, "error": "complete_failed"}
    if not result.get("ok"):
        return 400, result
    from rt_dashboard.quest_inventory_stock import attach_shopping_quest_stock
    from rt_dashboard.quest_workout_log import attach_lift_quest_log, quest_log_context

    uid = str(user.get("id") or "default")
    day, sessions, today_workout = quest_log_context(
        uid, payload, headers=headers, completed=bool(completed)
    )
    result = attach_lift_quest_log(
        result,
        payload,
        bool(completed),
        user_id=uid,
        sessions=sessions,
        today=day,
        today_workout=today_workout,
        headers=headers,
        use_server_clock=True,
    )
    result = attach_shopping_quest_stock(
        result,
        payload,
        bool(completed),
        user_id=uid,
    )
    return 200, result


def inventory_write(headers, route: str, payload=None):
    """Kitchen add/remove/stock/update to Turso. Cookie-less 401. Failed persist is 5xx.

    Agent stock writes use a Chris-bound ``FITDASH_INVENTORY_AGENT_TOKEN``
    (same Bearer / X-FitDash-Service-Token headers). House
    ``FITDASH_SERVICE_TOKEN`` is not enough. Body ``userId`` is not trusted.
    """
    payload = payload if isinstance(payload, dict) else {}
    from rt_dashboard.inventory_store import (
        inventory_principal_uid,
        load_preview_inventory,
        save_preview_inventory,
    )
    from rt_dashboard.nutrition_planner import (
        add_ingredient,
        remove_ingredient,
        set_stock,
        stock_from_write_payload,
        update_ingredient,
    )
    from rt_dashboard.service_auth import (
        account_hint_mismatch,
        inventory_agent_denied,
        inventory_agent_principal,
        inventory_forbidden,
        inventory_session_uid,
    )

    user, err = require_user(headers)
    if err:
        user = inventory_agent_principal(headers)
        if not user:
            return 401, inventory_agent_denied()
        if route != "inv_stock":
            return 403, inventory_forbidden("inventory agent is stock-write only")
        try:
            uid = inventory_principal_uid(inventory_session_uid(user))
        except ValueError:
            return 401, inventory_agent_denied()
    else:
        uid = inventory_session_uid(user)

    mismatch = account_hint_mismatch(uid, payload)
    if mismatch:
        return mismatch

    try:
        current, _src = load_preview_inventory(uid)
        if route == "inv_add":
            updated = add_ingredient(current, payload)
        elif route == "inv_remove":
            from rt_dashboard.recipe_store import (
                IngredientInUseError,
                assert_ingredient_not_in_use,
                mark_recipes_stale_for_ingredient,
            )

            iid = str(payload.get("id") or "").strip()
            force = bool(payload.get("force"))
            if iid and not force:
                try:
                    assert_ingredient_not_in_use(uid, iid)
                except IngredientInUseError as exc:
                    return 409, {
                        "ok": False,
                        "error": exc.error_code,
                        "message": str(exc),
                        "recipes": [
                            {"id": r.get("id"), "name": r.get("name")}
                            for r in exc.recipes
                        ],
                    }
            if iid and force:
                mark_recipes_stale_for_ingredient(uid, iid)
            updated = remove_ingredient(
                current,
                ingredient_id=iid,
                name=str(payload.get("name") or ""),
            )
        elif route == "inv_stock":
            stock = stock_from_write_payload(payload)
            updated = set_stock(
                current,
                ingredient_id=str(payload.get("id") or ""),
                stock=stock,
            )
        elif route == "inv_update":
            updated = update_ingredient(current, payload)
        else:
            return 400, {"ok": False, "error": "unknown_inventory_route"}
        saved = save_preview_inventory(updated, uid)
    except ValueError as exc:
        msg = str(exc)
        if msg == "inventory user_id required":
            return 401, inventory_agent_denied()
        if msg == "ingredient not found":
            if route == "inv_stock":
                return 404, {"ok": False, "error": "not_found", "message": msg}
            return 400, {"ok": False, "error": msg}
        return 400, {"ok": False, "error": msg}
    except Exception as exc:  # noqa: BLE001
        return 500, {
            "ok": False,
            "error": str(exc) or type(exc).__name__,
            "write": {"ok": False, "source": "turso"},
        }
    return 200, {
        "ok": True,
        "inventory": saved,
        "write": {"ok": True, "source": "turso", "verified_on_readback": True},
        "user_id": uid,
    }


def biomarkers_body(headers):
    """GET /api/biomarkers — store view (no session context; the dashboard
    payload carries the full view). Cookie-less 401."""
    user, err = require_user(headers)
    if err:
        return err
    from rt_dashboard.biomarkers_view import load_view
    from rt_dashboard.timeutil import local_today_iso

    return 200, {"ok": True, "biomarkers": load_view(user_id=str(user.get("id") or ""),
                                                      today=local_today_iso())}


def biomarkers_write(headers, route: str, payload=None):
    """POST /api/biomarkers/import|context|delete — shared with Pi server.py."""
    user, err = require_user(headers)
    if err:
        return err
    from rt_dashboard.biomarkers_api import handle_post

    try:
        return handle_post(route, payload if isinstance(payload, dict) else {},
                           user_id=str(user.get("id") or ""))
    except Exception as e:  # noqa: BLE001
        return 500, {"ok": False, "error": f"biomarkers: {type(e).__name__}"}


def labs_body(headers):
    """GET /api/labs — Turso when live, else Pi config. Cookie-less 401."""
    user, err = require_user(headers)
    if err:
        return err
    from rt_dashboard.labs_store import load_labs

    labs = load_labs(user_id=str(user.get("id") or ""))
    return 200, {"ok": True, "labs": labs}


def labs_write(headers, route: str, payload=None):
    """POST /api/labs/upload|delete — same parse/store as Pi server.py.

    Cookie-less 401. Vercel Hobby FS is not a PHI store; parsed markers
    persist in Turso (no PDF). Missing Turso on Vercel is 5xx, not a
    one-response memory flash.
    """
    user, err = require_user(headers)
    if err:
        return err
    payload = payload if isinstance(payload, dict) else {}
    uid = str(user.get("id") or "")
    from rt_dashboard.labs_parse import LabParseError, MAX_PDF_BYTES, parse_lab_pdf
    from rt_dashboard.labs_store import delete_panel, save_panel

    try:
        if route == "labs_delete":
            date = str(payload.get("date") or "")
            if not date:
                return 400, {"ok": False, "error": "date required"}
            labs = delete_panel(
                date=date,
                lab=str(payload.get("lab") or ""),
                order_id=str(payload.get("order_id") or ""),
                user_id=uid,
            )
            return 200, {
                "ok": True,
                "labs": labs,
                "write": {
                    "ok": True,
                    "source": labs.get("storage") or "",
                    "verified_on_readback": True,
                },
            }
        if route != "labs_upload":
            return 400, {"ok": False, "error": "unknown_labs_route"}
        import base64

        filename = str(payload.get("filename") or "lab.pdf")
        b64 = str(payload.get("content_base64") or "").strip()
        if not b64:
            return 400, {"ok": False, "error": "Missing content_base64."}
        try:
            raw = base64.b64decode(b64)
        except Exception as exc:  # noqa: BLE001
            return 400, {"ok": False, "error": f"Invalid base64: {exc}"}
        if len(raw) > MAX_PDF_BYTES:
            return 400, {"ok": False, "error": "Upload too large (8 MB PDF max)."}
        panel = parse_lab_pdf(raw, filename=filename)
        labs = save_panel(panel, user_id=uid, pdf_bytes=raw)
        markers = panel.get("markers") or {}
        return 200, {
            "ok": True,
            "panel": panel,
            "labs": labs,
            "marker_count": len(markers),
            "write": {
                "ok": True,
                "source": labs.get("storage") or "",
                "verified_on_readback": True,
            },
        }
    except (LabParseError, ValueError) as exc:
        return 400, {"ok": False, "error": str(exc)}
    except Exception as exc:  # noqa: BLE001
        return 500, {
            "ok": False,
            "error": str(exc) or type(exc).__name__,
            "write": {"ok": False, "source": "turso"},
        }


def _hsa_view_for(uid: str, store=None):
    from rt_dashboard.hsa import build_hsa_view
    from rt_dashboard.hsa_store import load_hsa
    from rt_dashboard.dashboard_cache import load_health_cache

    snap, _at, _meta = load_health_cache()
    steps = list(getattr(snap, "steps", None) or []) if snap is not None else []
    return build_hsa_view(
        store if store is not None else load_hsa(uid),
        steps=steps,
        user_id=uid,
    )


def lifequest_body(headers):
    """GET /api/lifequest — read-only Life Quest view. Recomputes XP from sources."""
    user, err = require_user(headers)
    if err:
        return err
    uid = str(user.get("id") or "")
    try:
        from rt_dashboard.lifequest import build_lifequest_view

        return 200, {"ok": True, "lifequest": build_lifequest_view(uid)}
    except Exception as exc:  # noqa: BLE001
        return 500, {"ok": False, "error": str(exc) or type(exc).__name__}


def hsa_body(headers):
    """GET /api/hsa — SOUND HSA view. Cookie-less 401."""
    user, err = require_user(headers)
    if err:
        return err
    uid = str(user.get("id") or "")
    try:
        return 200, {"ok": True, "hsa": _hsa_view_for(uid)}
    except Exception as exc:  # noqa: BLE001
        return 500, {"ok": False, "error": str(exc) or type(exc).__name__}


def hsa_write(headers, payload=None):
    """POST /api/hsa — save settings, add/delete ledger rows, CSV import."""
    user, err = require_user(headers)
    if err:
        return err
    payload = payload if isinstance(payload, dict) else {}
    uid = str(user.get("id") or "")
    action = str(payload.get("action") or "save").strip().lower()
    from rt_dashboard.hsa_store import (
        apply_csv,
        apply_settings,
        delete_entry,
        load_hsa,
        save_hsa,
        upsert_entry,
    )

    try:
        store = load_hsa(uid)
        if action in ("save", "settings"):
            store = apply_settings(store, payload)
        elif action in ("add_entry", "add"):
            kind = str(payload.get("kind") or "")
            entry = payload.get("entry") if isinstance(payload.get("entry"), dict) else payload
            store = upsert_entry(store, kind, entry)
        elif action in ("delete_entry", "delete"):
            store = delete_entry(
                store,
                str(payload.get("kind") or ""),
                str(payload.get("id") or payload.get("entry_id") or ""),
            )
        elif action in ("import_csv", "import"):
            text = str(payload.get("csv") or payload.get("csv_text") or "")
            store, counts = apply_csv(store, text)
            saved = save_hsa(store, uid)
            view = _hsa_view_for(uid, saved)
            return 200, {
                "ok": True,
                "action": "import_csv",
                "imported": counts,
                "hsa": view,
                "write": {
                    "ok": True,
                    "source": saved.get("storage") or "",
                    "verified_on_readback": True,
                },
            }
        else:
            return 400, {"ok": False, "error": "unknown_action", "action": action}
        saved = save_hsa(store, uid)
        view = _hsa_view_for(uid, saved)
        return 200, {
            "ok": True,
            "action": action,
            "hsa": view,
            "write": {
                "ok": True,
                "source": saved.get("storage") or "",
                "verified_on_readback": True,
            },
        }
    except ValueError as exc:
        return 400, {"ok": False, "error": str(exc)}
    except Exception as exc:  # noqa: BLE001
        return 500, {
            "ok": False,
            "error": str(exc) or type(exc).__name__,
            "write": {"ok": False, "source": "turso"},
        }


def phase_barometer_write(headers, payload=None):
    """POST /api/phase-barometer — dismiss banner (disk) or switch phase."""
    user, err = require_user(headers)
    if err:
        return err
    payload = payload if isinstance(payload, dict) else {}
    uid = str(user.get("id") or "")
    action = str(payload.get("action") or "").strip().lower()
    if action == "dismiss":
        from rt_dashboard.phase_barometer import dismiss_banner

        store = dismiss_banner(user_id=uid)
        return 200, {
            "ok": True,
            "action": "dismiss",
            "dismiss_banner_until": store.get("dismiss_banner_until"),
        }
    if action == "undismiss":
        from rt_dashboard.phase_barometer import undismiss_banner

        store = undismiss_banner(user_id=uid)
        return 200, {
            "ok": True,
            "action": "undismiss",
            "dismiss_banner_until": store.get("dismiss_banner_until"),
        }
    if action == "switch_phase":
        return 400, dict(PREVIEW_READ_ONLY)
    if action == "dismiss_bf_banner":
        from body_fat_phase import dismiss_bf_banner

        dismissed = dismiss_bf_banner(user_id=uid)
        return 200, {"ok": True, "action": "dismiss_bf_banner", **dismissed}
    return 400, {"ok": False, "error": "unknown_action", "action": action}


def targets_write(headers, payload=None):
    """POST /api/targets — apply coach rec or save macros. Cookie-less 401 JSON."""
    user, err = require_user(headers)
    if err:
        return err
    payload = payload if isinstance(payload, dict) else {}
    from rt_dashboard.github_client import GitHubLiftClient
    from rt_dashboard.nutrition_planner import update_targets
    from rt_dashboard.nutrition_store import (
        applied_targets_write,
        load_preview_targets,
    )
    from rt_dashboard.nutrition_targets import (
        merge_recommended_into_applied,
        preserve_applied_kcal_macros,
    )

    client = GitHubLiftClient()
    uid = str(user.get("id") or "")
    try:
        if payload.get("apply_coach"):
            from api.dashboard import dashboard_body

            status, dash = dashboard_body(headers)
            if status != 200 or not isinstance(dash, dict):
                err_body = dash if isinstance(dash, dict) else {"ok": False}
                err_body.setdefault("ok", False)
                err_body.setdefault("error", "dashboard_failed")
                return status, err_body
            rec = ((dash.get("coach") or {}).get("nutrition_targets") or {})
            if not rec.get("recommended"):
                return 400, {
                    "ok": False,
                    "action": "apply_coach_targets",
                    "error": "Coach has no recommendation to apply",
                    "reasons": rec.get("reasons") or [],
                    "recommendation": rec,
                }
            current, _src = load_preview_targets(uid)
            merged = merge_recommended_into_applied(current or {}, rec)
            # Kcal track off: Apply must not move calories or macros. Micros still apply.
            merged = preserve_applied_kcal_macros(merged, current or {})
            updated = update_targets(merged)
            stuck, err, write, persisted = applied_targets_write(
                updated,
                uid,
                file_client=client,
                message="nutrition: apply coach targets",
            )
            body = {
                "ok": stuck,
                "action": "apply_coach_targets",
                "targets": persisted,
                "recommendation": rec,
                "write": write,
            }
            if not stuck:
                body["error"] = err
                return 502, body
            return 200, body
        updated = update_targets(payload)
        stuck, err, write, persisted = applied_targets_write(
            updated,
            uid,
            file_client=client,
            message="nutrition: update daily macro targets",
        )
        body = {"ok": stuck, "targets": persisted, "write": write}
        if not stuck:
            body["error"] = err
            return 502, body
        return 200, body
    except ValueError as exc:
        logging.getLogger("fitdash.targets").exception("POST /api/targets failed")
        return 400, {"ok": False, "error": str(exc)}
    except Exception as exc:  # noqa: BLE001
        logging.getLogger("fitdash.targets").exception("POST /api/targets failed")
        return 500, {
            "ok": False,
            "error": str(exc) or type(exc).__name__,
        }


def equipment_write(headers, route: str, payload=None):
    """Add/update/remove owned gear + max load. Cookie-less 401. Failed persist is 5xx."""
    user, err = require_user(headers)
    if err:
        return err
    payload = payload if isinstance(payload, dict) else {}
    from rt_dashboard.equipment_store import (
        add_equipment_item,
        load_preview_equipment,
        remove_equipment_item,
        save_preview_equipment,
        update_equipment_item,
    )

    uid = str(user.get("id") or "")
    try:
        current, _src = load_preview_equipment(uid)
        if route == "eq_add":
            updated = add_equipment_item(current, payload)
        elif route == "eq_remove":
            updated = remove_equipment_item(
                current,
                equipment_id=str(payload.get("id") or ""),
                tag=str(payload.get("tag") or ""),
                name=str(payload.get("name") or ""),
            )
        elif route == "eq_update":
            updated = update_equipment_item(current, payload)
        else:
            return 400, {"ok": False, "error": "unknown_equipment_route"}
        saved = save_preview_equipment(updated, uid)
    except ValueError as exc:
        return 400, {"ok": False, "error": str(exc)}
    except Exception as exc:  # noqa: BLE001
        return 500, {
            "ok": False,
            "error": str(exc) or type(exc).__name__,
            "write": {"ok": False, "source": "turso"},
        }
    return 200, {
        "ok": True,
        "equipment": saved,
        "write": {"ok": True, "source": "turso", "verified_on_readback": True},
    }


route_name = client_route_name
goals_read = goals_body
available_read = available_body
workouts_read = workouts_body


def trends_export_body(headers, query: str = "", client_host=None):
    """Read-only 90-day chart export. Service token, loopback, or a session."""
    from api.auth.session_util import session_from_headers
    from api.dashboard import _load_health
    from rt_dashboard.service_auth import trends_export_gate
    from rt_dashboard.trends_export import respond_trends_export

    user = session_from_headers(headers)
    denied = trends_export_gate(
        headers,
        client_host,
        session_ok=bool(user),
        auth_required=True,
    )
    if denied:
        return 401, denied
    try:
        health, errors = _load_health()
    except Exception as exc:  # noqa: BLE001
        return 500, {
            "ok": False,
            "error": "trends_export_failed",
            "message": str(exc) or type(exc).__name__,
            "alert": "fitdash_trends_health",
        }
    extra = "; ".join(str(item) for item in (errors or []) if str(item).strip())
    from api.dashboard import _load_sessions
    from rt_dashboard.workout_store import load_workspace_goals

    uid = ""
    if isinstance(user, dict):
        uid = str(user.get("user_id") or user.get("id") or "")
    sessions = None
    goals = None
    try:
        sessions, _sess_err, _source = _load_sessions(uid or "default", fallback_house=True)
        goals, _src = load_workspace_goals()
        if not getattr(health, "error", None):
            _annotate_assisted(sessions, list(getattr(health, "weight", None) or []))
    except Exception:  # noqa: BLE001
        # Calorie rows still export. Skip lift series rather than show
        # an empty main-lift list that was never read.
        sessions = None
        goals = None
    phase = None
    try:
        from rt_dashboard.nutrition_store import load_preview_targets

        targets, _src = load_preview_targets(uid or "default")
        if isinstance(targets, dict):
            phase = targets.get("phase")
    except Exception:  # noqa: BLE001
        phase = None
    return respond_trends_export(
        headers,
        query,
        health,
        extra_error=extra,
        sessions=sessions,
        goals=goals,
        phase=phase,
    )


def agent_today_body(headers, query: str = "", client_host=None):
    """Today brief. Service token / loopback may fill. Agent read token is read-only."""
    from api.auth.session_util import session_from_headers
    from rt_dashboard.agent_today import export_agent_today
    from rt_dashboard.service_auth import agent_today_principal, service_auth_denied

    user = session_from_headers(headers)
    principal = agent_today_principal(headers, client_host, session_user=user)
    if principal == "deny":
        return 401, service_auth_denied("agents")
    if user:
        from api.dashboard import dashboard_body

        status, payload = dashboard_body(headers, query)
        if status != 200:
            return status, payload
        return 200, export_agent_today(payload)
    return _agent_today_from_stores(
        headers, query, read_only=(principal == "agent")
    )


def _agent_today_from_stores(headers, query: str = "", *, read_only: bool = False):
    """Cookie-less service path: Turso + Hidrate + optional Health. No invented ml."""
    import os

    from api.dashboard import _load_health, _load_sessions, _today_consumed, request_tz_name
    from rt_dashboard.agent_today import assemble_dashboard_slice, export_agent_today
    from rt_dashboard.google_health import GoogleHealthClient
    from rt_dashboard.hidrate_client import hidrate_bottle_charge, hidrate_hydration_samples
    from rt_dashboard.hydration_bars import build_hydration_bars_payload, rules_target_ml
    from rt_dashboard.models import HealthSnapshot
    from rt_dashboard.recovery import compute_recovery_status
    from rt_dashboard.sleep_battery import sleep_battery_from_fitdash_sleep
    from rt_dashboard.sleep_series import expand_sleep_calendar
    from rt_dashboard.timeutil import local_now, local_today_iso
    from rt_dashboard.workout_store import load_workspace_goals

    uid = (os.environ.get("FITDASH_USER_ID") or "default").strip() or "default"
    tz_name = request_tz_name(headers, query)
    now = local_now(tz_name)
    today = local_today_iso(tz_name, now=now)
    errors: list[str] = []

    sessions, sess_err, _source = _load_sessions(uid, fallback_house=True)
    errors.extend(sess_err)

    health = HealthSnapshot()
    try:
        if GoogleHealthClient().credentials_present():
            health, health_err = _load_health(tz_name=tz_name)
            errors.extend(health_err)
    except Exception as exc:  # noqa: BLE001
        errors.append(f"health_pull: {type(exc).__name__}")

    sleep_battery = None
    try:
        real_sleep = [
            s
            for s in (health.sleep or [])
            if float(getattr(s, "sleep_hours", 0) or 0) > 0
            and str(getattr(s, "source", "") or "") != "implied_zero"
        ]
        if real_sleep or list(getattr(health, "sleep_intervals", None) or []):
            sleep_battery = sleep_battery_from_fitdash_sleep(
                real_sleep,
                now=now,
                tz_name=tz_name,
                sleep_target_hours=8.0,
                sleep_intervals=list(getattr(health, "sleep_intervals", None) or []),
            )
    except Exception as exc:  # noqa: BLE001
        errors.append(f"sleep_battery: {type(exc).__name__}")
        sleep_battery = None

    hydration_bars: dict = {"pacing": None}
    try:
        hydration_bars = build_hydration_bars_payload(
            hydration=health.hydration or [],
            samples=hidrate_hydration_samples(),
            weight=health.weight or [],
            sleep_battery=sleep_battery,
            as_of=today,
            now=now,
            tz_name=tz_name,
            target_ml_override=rules_target_ml(),
        )
    except Exception as exc:  # noqa: BLE001
        errors.append(f"hydration_bars: {type(exc).__name__}")

    bottle = hidrate_bottle_charge()
    if isinstance(hydration_bars, dict):
        hydration_bars["bottle"] = bottle

    goals, _src = load_workspace_goals()
    had_real_sleep = any(
        float(getattr(s, "sleep_hours", 0) or 0) > 0
        and str(getattr(s, "source", "") or "") != "implied_zero"
        for s in (health.sleep or [])
    )
    recovery_dict: dict = {}
    try:
        from rt_dashboard.training_day import last_wake_from, training_day_iso

        _sleep_iv = list(getattr(health, "sleep_intervals", None) or [])
        last_wake = last_wake_from(sleep_battery=sleep_battery)
        train_day = training_day_iso(
            now=now, last_wake_at=last_wake, tz_name=tz_name
        )
        sleep_for_recovery = expand_sleep_calendar(
            health.sleep or [],
            as_of=today,
            window_days=90,
            fill_hours=0.0,
            fill_source="implied_zero",
        )
        recovery = compute_recovery_status(
            weight=health.weight or [],
            sleep=sleep_for_recovery,
            sessions=sessions,
            as_of=train_day,
            rhr=health.resting_heart_rate or [],
            sleep_battery=sleep_battery if isinstance(sleep_battery, dict) else None,
            sleep_intervals=_sleep_iv,
            now=now,
            last_wake_at=last_wake,
            tz_name=tz_name,
        )
        recovery_dict = recovery.to_dict() if hasattr(recovery, "to_dict") else {}
        recovery_dict["sparse"] = not had_real_sleep
    except Exception as exc:  # noqa: BLE001
        errors.append(f"recovery: {type(exc).__name__}")
        recovery_dict = {"sparse": not had_real_sleep}

    from rt_dashboard.agent_plan import house_plan_user_id, stamp_and_fill_workout

    plan_uid = house_plan_user_id()
    from rt_dashboard.training_day import current_plan_day, last_wake_from

    workout_day = current_plan_day(
        now=now,
        last_wake_at=last_wake_from(sleep_battery=sleep_battery),
        tz_name=tz_name,
    )
    workout = stamp_and_fill_workout(
        plan_uid,
        day=workout_day,
        sessions=sessions,
        goals=goals,
        recovery=recovery_dict,
        headers=headers,
        query=query,
        read_only=read_only,
    )

    nutrition_store: dict = {}
    try:
        from rt_dashboard.meal_plan_store import load_last_good_meal_plan
        from rt_dashboard.nutrition_store import load_preview_targets

        targets, _t_src = load_preview_targets(uid)
        consumed = _today_consumed(health, today)
        meal_plan = None
        try:
            meal_plan = load_last_good_meal_plan(uid, today)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"meal_plan: {type(exc).__name__}")
            meal_plan = None
        nutrition_store = {
            "targets": targets,
            "today_consumed": consumed or None,
            "meal_plan": meal_plan if isinstance(meal_plan, dict) else {},
        }
    except Exception as exc:  # noqa: BLE001
        errors.append(f"nutrition: {type(exc).__name__}")

    slice_payload = assemble_dashboard_slice(
        date=today,
        sessions=sessions,
        workout=workout,
        workout_plan=workout,
        hydration_bars=hydration_bars,
        hidrate_bottle=bottle,
        sleep_battery=sleep_battery,
        health=health,
        nutrition_store=nutrition_store,
        goals=goals,
        recovery=recovery_dict,
        meta_error="; ".join(errors) if errors else None,
    )
    return 200, export_agent_today(slice_payload)


def _restock_auth(headers, client_host=None):
    """Signed-in session or service token / loopback (same as agent/today)."""
    from api.auth.session_util import session_from_headers
    from rt_dashboard.service_auth import service_auth_denied, service_auth_ok

    user = session_from_headers(headers)
    if user:
        return user, None
    if service_auth_ok(headers, client_host):
        return {"id": "service", "service": True}, None
    return None, (401, service_auth_denied("restock"))


def restock_list_body(headers, client_host=None):
    """GET /api/restock — venue-tagged restock SoT. No Google Tasks."""
    user, err = _restock_auth(headers, client_host)
    if err:
        return err
    from api.dashboard import dashboard_body
    from rt_dashboard.restock_cart import purchases_from_board, restock_list

    if user and not user.get("service"):
        status, dashboard = dashboard_body(headers)
        if status != 200:
            return status, dashboard
        today = ((dashboard.get("coach") or {}).get("today")) or {}
        payload = restock_list(purchases_from_board(today))
        payload["source"] = "fitdash"
        return 200, payload
    import os

    from rt_dashboard.inventory_store import load_preview_inventory
    from rt_dashboard.nutrition_planner import suggest_inventory_staples

    uid = (os.environ.get("FITDASH_USER_ID") or "default").strip() or "default"
    inv, _src = load_preview_inventory(uid)
    sug = suggest_inventory_staples(inv if isinstance(inv, dict) else {})
    payload = restock_list(sug.get("suggestions") or [])
    payload["source"] = "fitdash"
    return 200, payload


def restock_cart_body(headers, payload=None, method="POST", client_host=None):
    """POST /api/restock/cart — add venue-tagged items to retailer carts. No checkout."""
    user, err = _restock_auth(headers, client_host)
    if err:
        return err
    if (method or "POST").upper() != "POST":
        return 405, {"ok": False, "error": "method_not_allowed"}
    from api.dashboard import dashboard_body
    from rt_dashboard.restock_cart import purchases_from_board, push_items, restock_list

    body = payload if isinstance(payload, dict) else {}
    items = body.get("items")
    if not isinstance(items, list):
        if user and not user.get("service"):
            status, dashboard = dashboard_body(headers)
            if status != 200:
                return status, dashboard
            today = ((dashboard.get("coach") or {}).get("today")) or {}
            items = purchases_from_board(today)
        else:
            items = restock_list([]).get("items") or []
    return 200, push_items(items)


def restock_retry_body(headers, payload=None, method="POST", client_host=None):
    """POST /api/restock/retry — replay Keep/hold items into carts."""
    _, err = _restock_auth(headers, client_host)
    if err:
        return err
    if (method or "POST").upper() != "POST":
        return 405, {"ok": False, "error": "method_not_allowed"}
    from rt_dashboard.restock_cart import retry_held

    return 200, retry_held()


def restock_confirm_body(headers, payload=None, method="POST", client_host=None):
    """POST /api/restock/confirm — pantry in-stock after a received order. No GT."""
    if (method or "POST").upper() != "POST":
        return 405, {"ok": False, "error": "method_not_allowed"}
    from rt_dashboard.inventory_store import (
        inventory_principal_uid,
        load_preview_inventory,
        save_preview_inventory,
    )
    from rt_dashboard.restock_cart import confirm_received
    from rt_dashboard.service_auth import (
        inventory_agent_denied,
        inventory_agent_principal,
        inventory_session_uid,
    )

    user, err = require_user(headers)
    if err:
        user = inventory_agent_principal(headers)
        if not user:
            return 401, inventory_agent_denied()
        try:
            uid = inventory_principal_uid(inventory_session_uid(user))
        except ValueError:
            return 401, inventory_agent_denied()
    else:
        uid = inventory_session_uid(user)
    body = payload if isinstance(payload, dict) else {}
    items = body.get("items") if isinstance(body.get("items"), list) else []
    current, _src = load_preview_inventory(uid)
    result = confirm_received(items, inventory=current)
    if result.get("wrote") and isinstance(result.get("inventory"), dict):
        saved = save_preview_inventory(result["inventory"], uid)
        result["inventory"] = saved if isinstance(saved, dict) else result["inventory"]
        result["write"] = {"ok": True}
    return 200, result


def recipes_weeks_body(headers, query=""):
    """GET /api/recipes/weeks — list saved weeks. Cookie-less 401."""
    user, err = require_user(headers)
    if err:
        return err
    uid = str(user.get("id") or "")
    from rt_dashboard.recipe_week import respond_week_list

    return respond_week_list(uid)


def recipes_week_body(headers, payload=None, method="GET", query=""):
    """GET/POST /api/recipes/week — generate, edit, save, or read a week."""
    user, err = require_user(headers)
    if err:
        return err
    uid = str(user.get("id") or "")
    from rt_dashboard.inventory_store import load_inventory_readonly
    from rt_dashboard.recipe_week import respond_week

    inventory, _src = load_inventory_readonly(uid)
    return respond_week(
        uid,
        payload if isinstance(payload, dict) else {},
        method=method,
        query=query,
        inventory=inventory,
    )


def recipes_body(headers, payload=None, method="GET", query=""):
    """GET/POST /api/recipes — list/get or upsert. Cookie-less 401."""
    user, err = require_user(headers)
    if err:
        return err
    uid = str(user.get("id") or "")
    from rt_dashboard.inventory_store import load_preview_inventory
    from rt_dashboard.recipe_store import get_recipe, list_recipes, upsert_recipe

    inventory, _src = load_preview_inventory(uid)
    method = (method or "GET").upper()
    if method == "GET":
        rid = str(query_first(query, "id") or "").strip()
        if rid:
            rec = get_recipe(uid, rid, inventory=inventory)
            if not rec:
                return 404, {"ok": False, "error": "not_found"}
            return 200, {"ok": True, "recipe": rec}
        recipes, src = list_recipes(uid, inventory=inventory)
        return 200, {"ok": True, "recipes": recipes, "source": src}
    if method != "POST":
        return 405, {"ok": False, "error": "method_not_allowed"}
    try:
        saved = upsert_recipe(uid, payload if isinstance(payload, dict) else {}, inventory=inventory)
    except ValueError as exc:
        return 400, {"ok": False, "error": str(exc)}
    except Exception as exc:  # noqa: BLE001
        return 500, {"ok": False, "error": str(exc) or type(exc).__name__}
    return 200, {"ok": True, "recipe": saved}


def recipes_delete_body(headers, payload=None):
    user, err = require_user(headers)
    if err:
        return err
    uid = str(user.get("id") or "")
    from rt_dashboard.recipe_store import delete_recipe

    try:
        delete_recipe(uid, str((payload or {}).get("id") or ""))
    except ValueError as exc:
        return 400, {"ok": False, "error": str(exc)}
    except Exception as exc:  # noqa: BLE001
        return 500, {"ok": False, "error": str(exc) or type(exc).__name__}
    return 200, {"ok": True}


def recipes_log_body(headers, payload=None):
    user, err = require_user(headers)
    if err:
        return err
    uid = str(user.get("id") or "")
    body = payload if isinstance(payload, dict) else {}
    from rt_dashboard.inventory_store import load_preview_inventory
    from rt_dashboard.recipe_store import log_recipe_servings
    from rt_dashboard.timeutil import local_today_iso

    inventory, _src = load_preview_inventory(uid)
    try:
        servings = float(body.get("servings") or 0)
    except (TypeError, ValueError):
        return 400, {"ok": False, "error": "servings must be > 0"}
    try:
        entry = log_recipe_servings(
            uid,
            str(body.get("recipe_id") or body.get("id") or ""),
            servings,
            day=str(body.get("date") or local_today_iso())[:10],
            inventory=inventory,
        )
    except ValueError as exc:
        return 400, {"ok": False, "error": str(exc)}
    except Exception as exc:  # noqa: BLE001
        return 500, {"ok": False, "error": str(exc) or type(exc).__name__}
    return 200, {"ok": True, "log": entry}


def _import_user(headers):
    user, err = require_user(headers)
    if err:
        return None, err
    uid = str(user.get("id") or "")
    if not uid:
        return None, (401, {"ok": False, "error": "auth_required"})
    return uid, None


def _import_payload_too_large(payload) -> bool:
    from rt_dashboard.recipe_import import MAX_IMPORT_BODY_BYTES
    from rt_dashboard.recipe_import_media import MAX_SCREENSHOT_BYTES

    data = payload if isinstance(payload, dict) else {}
    screenshot = data.get("screenshot_bytes")
    if isinstance(screenshot, (bytes, bytearray)) and len(screenshot) > MAX_SCREENSHOT_BYTES:
        return True
    check = {k: v for k, v in data.items() if k != "screenshot_bytes"}
    try:
        raw = json.dumps(check, separators=(",", ":"), default=str)
    except (TypeError, ValueError):
        return True
    return len(raw.encode("utf-8")) > MAX_IMPORT_BODY_BYTES


def recipes_import_preview_body(headers, payload=None):
    """POST /api/recipes/import/preview — parse and fit. Writes no recipe."""
    uid, err = _import_user(headers)
    if err:
        return err
    if _import_payload_too_large(payload):
        return 413, {"ok": False, "error": "body_too_large", "message": "Request body too large."}
    from rt_dashboard.inventory_store import load_inventory_readonly
    from rt_dashboard.recipe_import import respond_preview

    inventory, _src = load_inventory_readonly(uid)
    return respond_preview(uid, payload if isinstance(payload, dict) else {}, inventory=inventory)


def recipes_import_body(headers, payload=None, method="GET", query=""):
    """GET/POST /api/recipes/import — read a draft or save the edited preview."""
    uid, err = _import_user(headers)
    if err:
        return err
    method = (method or "GET").upper()
    from rt_dashboard.recipe_import import respond_get, respond_save

    if method == "GET":
        import_id = str(query_first(query, "id") or "").strip()
        if not import_id:
            return 400, {"ok": False, "error": "id required"}
        return respond_get(uid, import_id)
    if method != "POST":
        return 405, {"ok": False, "error": "method_not_allowed"}
    if _import_payload_too_large(payload):
        return 413, {"ok": False, "error": "body_too_large", "message": "Request body too large."}
    from rt_dashboard.inventory_store import load_inventory_readonly

    inventory, _src = load_inventory_readonly(uid)
    return respond_save(uid, payload if isinstance(payload, dict) else {}, inventory=inventory)


def recipes_batch_body(headers, payload=None):
    """POST /api/recipes/batch — cooked batch becomes a prepared pantry row."""
    user, err = require_user(headers)
    if err:
        return err
    uid = str(user.get("id") or "")
    body = payload if isinstance(payload, dict) else {}
    from rt_dashboard.inventory_store import load_preview_inventory, persist_inventory_result
    from rt_dashboard.recipe_planner import cooked_batch
    from rt_dashboard.recipe_store import get_recipe

    inventory, _src = load_preview_inventory(uid)
    recipe = get_recipe(
        uid, str(body.get("recipe_id") or body.get("id") or ""), inventory
    )
    if not recipe:
        return 404, {"ok": False, "error": "recipe not found"}
    try:
        servings = float(body.get("servings") or 1)
    except (TypeError, ValueError):
        return 400, {"ok": False, "error": "servings must be > 0"}
    try:
        updated = cooked_batch(inventory, recipe, servings)
    except ValueError as exc:
        return 400, {"ok": False, "error": str(exc)}
    write = persist_inventory_result(updated, uid, message="nutrition: cooked batch")
    if not write.get("ok"):
        return 500, {
            "ok": False,
            "error": write.get("error") or "inventory persist failed",
            "recipe_id": recipe.get("id"),
        }
    return 200, {
        "ok": True,
        "inventory": write.get("inventory") or updated,
        "recipe_id": recipe.get("id"),
    }


def meal_swap_body(headers, payload=None):
    """POST /api/meal-plan/swap — next legal library recipe for one slot."""
    user, err = require_user(headers)
    if err:
        return err
    uid = str(user.get("id") or "")
    body = payload if isinstance(payload, dict) else {}
    from rt_dashboard.inventory_store import load_preview_inventory
    from rt_dashboard.recipe_planner import swap_recipe_slot
    from rt_dashboard.recipe_store import list_recipes, seed_nourish_recipes
    from rt_dashboard.timeutil import local_now, local_tz_name

    inventory, _src = load_preview_inventory(uid)
    try:
        seed_nourish_recipes(uid, inventory)
    except Exception:
        pass
    try:
        recipes, _sot = list_recipes(uid, inventory)
    except Exception:
        recipes = []
    try:
        slot = int(
            body.get("slot")
            if body.get("slot") is not None
            else body.get("slot_index") or 0
        )
    except (TypeError, ValueError):
        return 400, {"ok": False, "error": "slot must be an index"}
    plan = swap_recipe_slot(
        inventory,
        body.get("targets") or {},
        body.get("consumed") or {},
        recipes,
        body.get("meals") or [],
        slot,
        now=local_now(),
        tz_name=local_tz_name(),
        workout_window=body.get("workout_window"),
    )
    if not plan:
        return 409, {"ok": False, "error": "no alternate recipe"}
    return 200, {"ok": True, "plan": plan}


def meal_grocery_body(headers, payload=None):
    """POST /api/meal-plan/grocery — 7-day list minus pantry qty. Does not write stock."""
    user, err = require_user(headers)
    if err:
        return err
    uid = str(user.get("id") or "")
    body = payload if isinstance(payload, dict) else {}
    from rt_dashboard.grocery_list import grocery_http

    result = grocery_http(uid, body)
    if not result.get("ok"):
        return 500, result
    return 200, result


def suggestions_write(headers, payload=None):
    """Add, dismiss, or answer an equipment prompt. Cookie-less 401."""
    user, err = require_user(headers)
    if err:
        return err
    body = payload if isinstance(payload, dict) else {}
    uid = str(user.get("id") or "")
    from api.dashboard import dashboard_body

    status, data = dashboard_body(headers, "")
    if status != 200 or not isinstance(data, dict):
        if isinstance(data, dict):
            return status, data
        return status, {"ok": False, "error": "dashboard_unavailable"}
    from rt_dashboard.equipment_store import save_preview_equipment
    from rt_dashboard.muscle_suggestions import commit_from_dashboard

    try:
        result = commit_from_dashboard(uid, body, data)
    except ValueError as exc:
        return 400, {"ok": False, "error": str(exc)}
    except Exception as exc:  # noqa: BLE001
        return 500, {"ok": False, "error": str(exc) or type(exc).__name__}
    equipment = result.get("equipment")
    if equipment is not None:
        try:
            result["equipment"] = save_preview_equipment(equipment, uid)
            result["write"] = {"ok": True, "source": "turso"}
        except RuntimeError as exc:
            if "turso env missing" not in str(exc):
                return 500, {"ok": False, "error": str(exc)}
            result["write"] = {
                "ok": False,
                "source": "unpersisted",
                "error": "turso env missing",
            }
            result["message"] = (
                str(result.get("message") or "Updated").rstrip(".")
                + ". Shown on this page. Not saved — Turso is off."
            )
        except Exception as exc:  # noqa: BLE001
            return 500, {"ok": False, "error": str(exc) or type(exc).__name__}
    result.pop("state", None)
    return 200, result


def dispatch_client_route(
    headers, query: str, method: str, payload=None, path: str = "", client_host=None
):
    """Existing dashboard/ask functions serve client paths via rewrite."""
    route = client_route_name(headers, query, path)
    method = (method or "GET").upper()
    if route == "goals":
        return goals_write(headers) if method == "POST" else goals_body(headers)
    if route == "available":
        return (
            available_write(headers, payload)
            if method == "POST"
            else available_body(headers)
        )
    if route == "exercise":
        if method != "POST":
            return 405, {"ok": False, "error": "method_not_allowed"}
        return exercise_write(headers, payload)
    if route == "workouts_finish":
        if method != "POST":
            return 405, {"ok": False, "error": "method_not_allowed"}
        return workouts_finish_write(headers, payload)
    if route == "workouts":
        return (
            workouts_write(headers, payload)
            if method == "POST"
            else workouts_body(headers)
        )
    if route == "workouts_date":
        if method != "POST":
            return 405, {"ok": False, "error": "method_not_allowed"}
        return workouts_date_write(headers, payload)
    if route == "generate":
        return generate_body(headers, payload)
    if route == "agent_generate":
        if method != "POST":
            return 405, {"ok": False, "error": "method_not_allowed"}
        return agent_generate_plan_body(
            headers, payload, query, client_host=client_host
        )
    if route in _MEAL_ROUTES:
        return meal_plan_body(headers, payload)
    if route == "refresh":
        return refresh_body(headers, payload)
    if route == "daily_tasks":
        return daily_tasks_body(headers, payload)
    if route == "daily_tasks_complete":
        return daily_tasks_complete_body(headers, payload, method)
    if route in _INV_ROUTES:
        if method != "POST":
            return 405, {"ok": False, "error": "method_not_allowed"}
        return inventory_write(headers, route, payload or {})
    if route in _EQ_ROUTES:
        if method != "POST":
            return 405, {"ok": False, "error": "method_not_allowed"}
        return equipment_write(headers, route, payload or {})
    if route == "agent_grocery":
        from rt_dashboard.recipe_week import respond_agent_grocery

        return respond_agent_grocery(headers, query)
    if route == "agent_today":
        if method != "GET":
            return 405, {"ok": False, "error": "method_not_allowed"}
        return agent_today_body(headers, query, client_host=client_host)
    if route == "trends_export":
        if method != "GET":
            return 405, {"ok": False, "error": "method_not_allowed"}
        return trends_export_body(headers, query, client_host=client_host)
    if route == "training_log_pdf":
        if method != "GET":
            return 405, {"ok": False, "error": "method_not_allowed"}
        return training_log_pdf_body(headers, query)
    if route == "biomarkers":
        if method != "GET":
            return 405, {"ok": False, "error": "method_not_allowed"}
        return biomarkers_body(headers)
    if route in ("biomarkers_import", "biomarkers_context", "biomarkers_delete"):
        if method != "POST":
            return 405, {"ok": False, "error": "method_not_allowed"}
        return biomarkers_write(headers, route, payload or {})
    if route == "labs":
        if method != "GET":
            return 405, {"ok": False, "error": "method_not_allowed"}
        return labs_body(headers)
    if route in _LABS_WRITE_ROUTES:
        if method != "POST":
            return 405, {"ok": False, "error": "method_not_allowed"}
        return labs_write(headers, route, payload or {})
    if route == "hsa":
        if method == "GET":
            return hsa_body(headers)
        if method != "POST":
            return 405, {"ok": False, "error": "method_not_allowed"}
        return hsa_write(headers, payload or {})
    if route == "lifequest":
        if method != "GET":
            return 405, {"ok": False, "error": "method_not_allowed"}
        return lifequest_body(headers)
    if route == "phase_barometer":
        if method != "POST":
            return 405, {"ok": False, "error": "method_not_allowed"}
        return phase_barometer_write(headers, payload or {})
    if route == "targets":
        if method != "POST":
            return 405, {"ok": False, "error": "method_not_allowed"}
        return targets_write(headers, payload or {})
    if route == "restock":
        if method != "GET":
            return 405, {"ok": False, "error": "method_not_allowed"}
        return restock_list_body(headers, client_host=client_host)
    if route == "restock_cart":
        return restock_cart_body(
            headers, payload, method, client_host=client_host
        )
    if route == "restock_retry":
        return restock_retry_body(
            headers, payload, method, client_host=client_host
        )
    if route == "restock_confirm":
        return restock_confirm_body(
            headers, payload, method, client_host=client_host
        )
    if route == "recipes_weeks":
        return recipes_weeks_body(headers, query)
    if route == "recipes_week":
        return recipes_week_body(headers, payload, method, query)
    if route == "recipes":
        return recipes_body(headers, payload, method, query)
    if route == "recipes_delete":
        if method != "POST":
            return 405, {"ok": False, "error": "method_not_allowed"}
        return recipes_delete_body(headers, payload or {})
    if route == "recipes_log":
        if method != "POST":
            return 405, {"ok": False, "error": "method_not_allowed"}
        return recipes_log_body(headers, payload or {})
    if route == "recipes_batch":
        if method != "POST":
            return 405, {"ok": False, "error": "method_not_allowed"}
        return recipes_batch_body(headers, payload or {})
    if route == "recipes_import_preview":
        if method != "POST":
            return 405, {"ok": False, "error": "method_not_allowed"}
        return recipes_import_preview_body(headers, payload or {})
    if route == "recipes_import":
        return recipes_import_body(headers, payload, method, query)
    if route == "meal_swap":
        if method != "POST":
            return 405, {"ok": False, "error": "method_not_allowed"}
        return meal_swap_body(headers, payload or {})
    if route == "meal_grocery":
        if method != "POST":
            return 405, {"ok": False, "error": "method_not_allowed"}
        return meal_grocery_body(headers, payload or {})
    if route == "suggestions":
        if method != "POST":
            return 405, {"ok": False, "error": "method_not_allowed"}
        return suggestions_write(headers, payload or {})
    return None


__all__ = [
    "PREVIEW_READ_ONLY",
    "auth_required",
    "available_body",
    "available_read",
    "available_write",
    "exercise_write",
    "agent_today_body",
    "agent_generate_plan_body",
    "client_route_name",
    "dispatch_client_route",
    "generate_body",
    "goals_body",
    "equipment_write",
    "inventory_write",
    "biomarkers_body",
    "biomarkers_write",
    "labs_body",
    "labs_write",
    "hsa_body",
    "hsa_write",
    "phase_barometer_write",
    "targets_write",
    "daily_tasks_body",
    "daily_tasks_complete_body",
    "stamp_quest_list_ids",
    "meal_plan_body",
    "refresh_body",
    "restock_list_body",
    "restock_cart_body",
    "restock_retry_body",
    "restock_confirm_body",
    "suggestions_write",
    "goals_read",
    "goals_write",
    "read_json",
    "require_user",
    "workouts_body",
    "workouts_date_write",
    "workouts_read",
    "workouts_write",
    "write_json",
]
