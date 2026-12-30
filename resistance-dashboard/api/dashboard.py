"""GET /api/dashboard: Turso workouts + Google Health/Hidrate. No local db."""

from __future__ import annotations

import time
from http.server import BaseHTTPRequestHandler
from urllib.parse import urlparse

from api.auth.session_util import json_bytes, query_first, session_from_headers, signing_secret

# Pi cold/force pull. Incremental 14d only applies when a cache exists; Vercel cache is none.
HEALTH_COLD_DAYS = 90


def _auth_required() -> dict:
    return {
        "ok": False,
        "error": "auth_required",
        "message": "Sign in with Google to view your data.",
        "login": "/api/auth/google/start",
    }


def _load_sessions(user_id: str, *, fallback_house: bool = False) -> tuple[list, list[str], str]:
    """Turso sessions for ``user_id``, then ``default``.

    Cookie-less agent reads may pass ``fallback_house=True`` so a claimed
    Google-sub row is still visible after ``claim_legacy_default_workouts``
    emptied ``default``. Signed-in dashboard keeps ``fallback_house=False``.
    """
    from rt_dashboard.turso_repo import list_sessions_detailed, list_workout_user_ids

    errors: list[str] = []
    source = "turso"
    sessions = []
    tried = {str(user_id or "").strip(), "default"}
    try:
        sessions, notes = list_sessions_detailed(user_id)
        errors.extend(notes)
        if not sessions:
            sessions, notes = list_sessions_detailed("default")
            errors.extend(notes)
            if sessions:
                source = "turso-default"
        if not sessions and fallback_house:
            for uid in list_workout_user_ids():
                if uid in tried:
                    continue
                sessions, notes = list_sessions_detailed(uid)
                errors.extend(notes)
                if sessions:
                    source = "turso-house"
                    break
                tried.add(uid)
    except Exception as exc:  # noqa: BLE001
        errors.append(f"sqlite_pull: {type(exc).__name__}")
    return sessions, errors, source


def _load_health(tz_name: str | None = None):
    from rt_dashboard.google_health import GoogleHealthClient
    from rt_dashboard.hidrate_client import overlay_hidrate_hydration
    from rt_dashboard.models import HealthSnapshot

    errors: list[str] = []
    days = HEALTH_COLD_DAYS
    try:
        health = GoogleHealthClient().fetch_health(days=days, tz_name=tz_name)
    except Exception as exc:  # noqa: BLE001
        health = HealthSnapshot(error=f"health_pull: {type(exc).__name__}")
    else:
        try:
            health, meta = overlay_hidrate_hydration(health, days=days)
            hidrate_err = str((meta or {}).get("error") or "").strip()
            if hidrate_err:
                errors.append(f"hidrate: {hidrate_err[:160]}")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"hidrate: {type(exc).__name__}")
    # A dropped stream (nutrition pages up to 40 times) stays on the snapshot
    # while the other streams succeed. Cookie-less /api/agent/today reads
    # ``errors`` only, so copy ``health.error`` or the export looks ok and empty.
    health_err = str(getattr(health, "error", None) or "").strip()
    if health_err:
        errors.append(health_err)
    return health, errors


def _civil_day(value) -> str:
    return str(value or "")[:10]


def _today_consumed(health, today: str, *, now=None, tz_name=None, sleep_battery=None) -> dict:
    """Logged kcal/P/C/F for the waking nutrition day when sleep is known."""
    today = _civil_day(today)
    if not today:
        return {}
    if sleep_battery is not None or getattr(health, "sleep_intervals", None):
        from rt_dashboard.nutrition_day import compose_nutrition_today

        composed = compose_nutrition_today(
            now=now,
            tz_name=tz_name,
            sleep_intervals=list(getattr(health, "sleep_intervals", None) or []),
            sleep_battery=sleep_battery,
            daily_sleep=[
                s
                for s in (health.sleep or [])
                if float(getattr(s, "sleep_hours", 0) or 0) > 0
            ],
            food_logs=health.food_logs or [],
            nutrition_rollups=health.nutrition,
            calories_burned=getattr(health, "calories_burned", None),
        )
        out = dict(composed.get("today_consumed") or {})
        if out:
            return out
    from rt_dashboard.nutrition_micros import merge_day_micros
    from rt_dashboard.nutrition_planner import today_consumed_from_nutrition

    logs = [
        f
        for f in (health.food_logs or [])
        if _civil_day(getattr(f, "date", "")) == today
    ]
    day = None
    for n in health.nutrition or []:
        if _civil_day(getattr(n, "date", "")) == today:
            day = n.to_dict() if hasattr(n, "to_dict") else dict(n)
            break
    if day:
        out = {
            "date": today,
            "calories": day.get("calories"),
            "protein_g": day.get("protein_g"),
            "carbs_g": day.get("carbs_g"),
            "fat_g": day.get("fat_g"),
            "source": day.get("source") or "google_health",
            "food_log_count": len(logs),
        }
        if logs and out.get("calories") is None:
            out["calories"] = sum(float(getattr(f, "calories", 0) or 0) for f in logs)
            out["protein_g"] = sum(float(getattr(f, "protein_g", 0) or 0) for f in logs)
            out["carbs_g"] = sum(float(getattr(f, "carbs_g", 0) or 0) for f in logs)
            out["fat_g"] = sum(float(getattr(f, "fat_g", 0) or 0) for f in logs)
            out["source"] = "food_logs"
    elif logs:
        out = {
            "date": today,
            "calories": sum(float(getattr(f, "calories", 0) or 0) for f in logs),
            "protein_g": sum(float(getattr(f, "protein_g", 0) or 0) for f in logs),
            "carbs_g": sum(float(getattr(f, "carbs_g", 0) or 0) for f in logs),
            "fat_g": sum(float(getattr(f, "fat_g", 0) or 0) for f in logs),
            "source": "food_logs",
            "food_log_count": len(logs),
        }
    else:
        return {}

    # Same day-micros merge as Pi ``today_consumed_from_nutrition``. Never invent.
    merged = today_consumed_from_nutrition(
        health.nutrition or [],
        as_of=today,
        food_logs=health.food_logs or [],
    )
    day_nutrients = dict((day or {}).get("nutrients") or {})
    log_maps = [getattr(f, "nutrients", None) or {} for f in logs]
    micros = merged.get("micros") or merge_day_micros(day_nutrients, log_maps)
    nutrients = merged.get("nutrients") or (day_nutrients or None)
    if nutrients:
        out["nutrients"] = dict(nutrients)
    if micros:
        out["micros"] = micros
    return out


def preview_meal_plan(
    inventory,
    targets,
    consumed,
    food_logs_today=None,
    *,
    now=None,
    tz_name=None,
    window_start=None,
    window_end=None,
    eat_slots=None,
    sleep_battery=None,
    recommended_targets=None,
    food_logs=None,
    sleep_intervals=None,
    user_id=None,
    workout_window=None,
    recipe_logs=None,
) -> dict:
    """Same remaining-day planner as Pi ``generate_meal_plan``. In-stock pantry only."""
    from rt_dashboard.nutrition_planner import generate_meal_plan

    return generate_meal_plan(
        inventory or {"ingredients": []},
        targets or {},
        consumed or {},
        food_logs_today=food_logs_today or [],
        now=now,
        tz_name=tz_name,
        window_start=window_start,
        window_end=window_end,
        eat_slots=eat_slots,
        sleep_battery=sleep_battery,
        recommended_targets=recommended_targets,
        food_logs=food_logs if food_logs is not None else food_logs_today or [],
        sleep_intervals=sleep_intervals,
        user_id=str(user_id or "") or None,
        workout_window=workout_window,
        recipe_logs=recipe_logs,
    )


def preview_inventory_carousels(inventory, targets, food_logs=None, consumed=None):
    """Same staples/removals as Pi ``suggest_inventory_*``. Empty pantry stays empty."""
    from rt_dashboard.nutrition_planner import (
        suggest_inventory_removals,
        suggest_inventory_staples,
    )

    inv = inventory if isinstance(inventory, dict) else {}
    if not (inv.get("ingredients") or []):
        empty_h = {
            "level": "muted",
            "kind": "empty_suggestions",
            "text": "No pantry items yet — not inventing catalog staples as stock-on-hand.",
        }
        return (
            {
                "suggestions": [],
                "summary": "No pantry items yet.",
                "count": 0,
                "ranking": "need",
                "log_frequency_positive": False,
                "refresh": "dashboard_load",
                "honesty": [empty_h],
            },
            {
                "suggestions": [],
                "summary": "No inventory items to review.",
                "count": 0,
                "honesty": [empty_h],
            },
        )
    suggestions = suggest_inventory_staples(
        inv,
        targets=targets or {},
        food_logs=food_logs or [],
        consumed=consumed or {},
    )
    removals = suggest_inventory_removals(
        inv,
        targets=targets or {},
        food_logs=food_logs or [],
        paired_adds=(suggestions or {}).get("suggestions") or [],
    )
    return suggestions, removals


def preview_workout_plan(
    catalog,
    goals,
    sessions,
    *,
    recovery_label=None,
    recovery_score=None,
    recovery_sparse=False,
    recovery_rhr_under=False,
    as_of=None,
    equipment=None,
    train_parent_completed=False,
    last_wake_at=None,
    now=None,
    weighins=None,
    training_objective=None,
) -> dict:
    """Same local planner as Pi ``generate_workout_plan``. Fail is explicit."""
    from rt_dashboard.workout_planner import generate_workout_plan

    return generate_workout_plan(
        catalog or {"exercises": []},
        goals or {},
        sessions or [],
        recovery_label=recovery_label,
        recovery_score=recovery_score,
        recovery_sparse=bool(recovery_sparse),
        recovery_rhr_under=bool(recovery_rhr_under),
        as_of=as_of,
        equipment=equipment,
        train_parent_completed=bool(train_parent_completed),
        last_wake_at=last_wake_at,
        now=now,
        weighins=weighins,
        training_objective=training_objective,
    )


def request_tz_name(headers, query: str = "") -> str:
    """Viewer IANA zone: ?tz= or X-Viewer-TZ / X-Dashboard-TZ, else env fallback.

    Never uses process TZ (Vercel TZ=UTC). Garbage names are ignored.
    """
    from rt_dashboard.timeutil import resolve_tz_name

    raw = query_first(query, "tz")
    if not raw and headers:
        raw = str(
            headers.get("X-Viewer-TZ")
            or headers.get("X-Dashboard-TZ")
            or headers.get("x-viewer-tz")
            or headers.get("x-dashboard-tz")
            or ""
        ).strip()
    return resolve_tz_name(raw)


def dashboard_body(headers, query: str = "") -> tuple[int, dict]:
    if not signing_secret() or not session_from_headers(headers):
        return 401, _auth_required()

    from rt_dashboard.analytics import dashboard_payload
    from rt_dashboard.calorie_bars import build_calorie_bars_payload
    from rt_dashboard.coach import build_coach_payload
    from rt_dashboard.daily_plan_tasks import plan_preview, quest_gt_sync_enabled
    from rt_dashboard.day_constraints import export_day_constraints_from_dashboard
    from rt_dashboard.hidrate_client import hidrate_bottle_charge, hidrate_hydration_samples
    from rt_dashboard.hydration_bars import build_hydration_bars_payload, rules_target_ml
    from rt_dashboard.equipment_store import load_preview_equipment
    from rt_dashboard.inventory_store import (
        inventory_source_fields,
        load_preview_inventory,
    )
    from rt_dashboard.labs_store import load_labs
    from rt_dashboard.nutrition_store import load_preview_targets, targets_source_fields
    from rt_dashboard.grok_planner import dashboard_plan_slots
    from rt_dashboard.workout_store import (
        apply_goals_volume_caps,
        apply_rest_gate,
        build_training_pack,
        load_workspace_catalog,
        load_workspace_goals,
        next_session_brief,
        rest_gate,
        stamp_today_session,
    )
    from rt_dashboard.recovery import compute_recovery_status
    from rt_dashboard.sleep_battery import sleep_battery_from_fitdash_sleep
    from rt_dashboard.sleep_series import expand_sleep_calendar
    from rt_dashboard.timeutil import local_now, local_today_iso

    user = session_from_headers(headers) or {}
    t0 = time.perf_counter()
    tz_name = request_tz_name(headers, query)
    sessions, sess_err, source = _load_sessions(str(user.get("id") or "default"))
    health, health_err = _load_health(tz_name=tz_name)
    now = local_now(tz_name)
    today = local_today_iso(tz_name, now=now)
    had_real_sleep = any(
        float(getattr(s, "sleep_hours", 0) or 0) > 0
        and str(getattr(s, "source", "") or "") != "implied_zero"
        for s in (health.sleep or [])
    )
    _sleep_iv = list(getattr(health, "sleep_intervals", None) or [])
    sleep_battery = sleep_battery_from_fitdash_sleep(
        [s for s in (health.sleep or []) if float(s.sleep_hours or 0) > 0],
        now=now,
        tz_name=tz_name,
        sleep_target_hours=8.0,
        sleep_intervals=_sleep_iv,
    )
    health.sleep = expand_sleep_calendar(
        health.sleep or [],
        as_of=today,
        window_days=HEALTH_COLD_DAYS,
        fill_hours=0.0,
        fill_source="implied_zero",
    )
    from rt_dashboard.training_day import last_wake_from, training_day_iso

    last_wake = last_wake_from(sleep_battery=sleep_battery)
    train_day = training_day_iso(
        now=now, last_wake_at=last_wake, tz_name=tz_name
    )
    recovery = compute_recovery_status(
        weight=health.weight or [],
        sleep=health.sleep or [],
        sessions=sessions,
        as_of=train_day,
        rhr=health.resting_heart_rate or [],
        sleep_battery=sleep_battery,
        sleep_intervals=_sleep_iv,
        now=now,
        last_wake_at=last_wake,
        tz_name=tz_name,
    )
    recovery_dict = recovery.to_dict()
    recovery_dict["sleep_battery"] = sleep_battery
    recovery_dict["sparse"] = not had_real_sleep

    from rt_dashboard.nutrition_day import compose_nutrition_today, publish_civil_inout_chart

    _sleep_iv = list(getattr(health, "sleep_intervals", None) or [])
    _daily_sleep = [s for s in (health.sleep or []) if float(s.sleep_hours or 0) > 0]
    composed = compose_nutrition_today(
        now=now,
        tz_name=tz_name,
        sleep_intervals=_sleep_iv,
        sleep_battery=sleep_battery,
        daily_sleep=_daily_sleep,
        food_logs=health.food_logs or [],
        nutrition_rollups=health.nutrition,
        calories_burned=health.calories_burned,
    )
    nd = composed["nutrition_day"]
    day_key = str(nd.get("day_id") or today)
    # Today cards + planner consumed: ET calendar day (midnight → now), the
    # same totals as calories-in-vs-out "in" (approved t368u). Same as Pi.
    from rt_dashboard.nutrition_day import compose_civil_today

    civil_today = compose_civil_today(health.food_logs or [], now=now, tz_name=tz_name)
    consumed = civil_today["today_consumed"]
    today_logs = civil_today["food_logs_today"]
    burned_today = composed.get("calories_burned_today")

    errors = list(sess_err + health_err)
    health_msg = str(getattr(health, "error", None) or "").strip()
    if health_msg and health_msg not in errors:
        errors.append(health_msg)

    from rt_dashboard.meal_plan_store import resolve_dashboard_meal_plan

    uid = str(user.get("id") or "")
    targets, targets_src = load_preview_targets(uid)
    inventory, inventory_src = load_preview_inventory(uid)
    inv_fields = inventory_source_fields(inventory_src)
    tgt_fields = targets_source_fields(targets_src)
    inv_suggestions, inv_removals = preview_inventory_carousels(
        inventory,
        targets,
        food_logs=health.food_logs or [],
        consumed=consumed,
    )
    from rt_dashboard.nutrition_targets import recommend_nutrition_targets

    rec_nt = recommend_nutrition_targets(health=health, targets=targets, as_of=today)
    # Recipe-card logs for the ET calendar date, read once, before the planner,
    # so leftovers use the same total as Logged today (#1448). Read-only.
    from rt_dashboard.recipe_store import list_recipe_logs

    _log_day = str(civil_today.get("date") or today)
    _uid = str(user.get("id") or "")
    recipe_logs_today = list_recipe_logs(_uid, _log_day) if _uid else []
    generated_plan = preview_meal_plan(
        inventory,
        targets,
        consumed,
        food_logs_today=today_logs,
        now=now,
        tz_name=tz_name,
        sleep_battery=sleep_battery,
        recommended_targets=(rec_nt or {}).get("recommended"),
        food_logs=health.food_logs or [],
        sleep_intervals=_sleep_iv,
        user_id=uid or None,
        recipe_logs=recipe_logs_today,
    )
    meal_plan = resolve_dashboard_meal_plan(
        str(user.get("id") or ""),
        day_key,
        generated_plan,
        inventory,
    )
    from rt_dashboard.recipe_store import overlay_recipes_on_nutrition

    recipe_overlay = overlay_recipes_on_nutrition(
        user_id=str(user.get("id") or ""),
        day=str(day_key or ""),
        inventory=inventory,
        meal_plan=meal_plan,
        consumed=consumed,
        food_logs_today=today_logs,
        # Recipe logs are stored under the ET calendar date (t371u).
        log_day=_log_day,
        recipe_logs=recipe_logs_today,
    )
    meal_plan = recipe_overlay.get("meal_plan") or meal_plan
    consumed = recipe_overlay.get("today_consumed") or consumed
    today_logs = recipe_overlay.get("food_logs_today") or today_logs
    labs = load_labs(
        user_id=str(user.get("id") or ""),
        targets=targets,
        as_of=today,
    )

    payload = dashboard_payload(sessions)
    payload["health"] = health.to_dict()
    publish_civil_inout_chart(
        payload["health"],
        food_logs=health.food_logs or [],
        calories_burned=health.calories_burned,
        nutrition_rollups=health.nutrition,
        now=now,
        tz_name=tz_name,
    )
    payload["recovery"] = recovery_dict
    try:
        from rt_dashboard.biomarkers_view import load_view as _load_biomarkers
        from rt_dashboard.nutrition_targets import infer_phase as _infer_phase

        _w = list(health.weight or [])
        payload["biomarkers"] = _load_biomarkers(
            user_id=str(user.get("id") or ""),
            sessions=sessions,
            weights=_w,
            phase=_infer_phase(targets or {}, float(_w[-1].weight_lbs) if _w else None),
            today=today,
        )
    except Exception as e:  # noqa: BLE001
        payload["biomarkers"] = {"has_data": False, "error": f"biomarkers: {type(e).__name__}",
                                 "flagged_count": 0, "groups": []}
    payload["sleep_battery"] = sleep_battery
    payload["nutrition_day"] = nd
    payload["nutrition_store"] = {
        "targets": targets,
        "inventory": inventory,
        "sources": {
            **inv_fields,
            **tgt_fields,
            "meal_plan": meal_plan.get("source") or "generate",
        },
        "meal_plan": meal_plan,
        "inventory_suggestions": inv_suggestions,
        "inventory_removals": inv_removals,
        "labs": labs,
        "recipes": recipe_overlay.get("recipes") or [],
        "recipes_sot": recipe_overlay.get("recipes_sot"),
        "recipe_shopping": recipe_overlay.get("recipe_shopping") or [],
        "grocery_week": recipe_overlay.get("grocery_week") or [],
        "recipe_logs_today": recipe_overlay.get("recipe_logs_today") or [],
        "food_logs": [f.to_dict() for f in (health.food_logs or [])],
        "food_logs_today": today_logs,
        "food_logs_recent": [f.to_dict() for f in (health.food_logs or [])[-80:]],
        "today_consumed": consumed or None,
        "last_nutrition_date": (
            max(
                (
                    _civil_day(getattr(n, "date", ""))
                    for n in (health.nutrition or [])
                    if _civil_day(getattr(n, "date", ""))
                ),
                default="",
            )
            or max(
                (
                    _civil_day(getattr(f, "date", ""))
                    for f in (health.food_logs or [])
                    if _civil_day(getattr(f, "date", ""))
                ),
                default="",
            )
            or None
        ),
    }
    try:
        from rt_dashboard.nutrition_targets import recommend_nutrition_targets

        rec_nt = recommend_nutrition_targets(
            health=health, targets=targets, as_of=today
        )
        payload["calorie_bars"] = build_calorie_bars_payload(
            today_consumed=consumed,
            targets=targets,
            sleep_battery=sleep_battery,
            calories_burned_today=burned_today,
            food_logs=health.food_logs or [],
            now=now,
            tz_name=tz_name,
            recommended_targets=(rec_nt or {}).get("recommended"),
            sleep_intervals=_sleep_iv,
            calories_burned=health.calories_burned,
            nutrition_day=nd,
            daily_sleep=_daily_sleep,
            recipe_logs=recipe_overlay.get("recipe_logs_today") or [],
        )
    except Exception as exc:  # noqa: BLE001
        errors.append(f"calorie_bars: {type(exc).__name__}")
        payload["calorie_bars"] = {"pacing": None, "delta": None}
    try:
        payload["hydration_bars"] = build_hydration_bars_payload(
            hydration=health.hydration or [],
            samples=hidrate_hydration_samples(),
            weight=health.weight or [],
            sleep_battery=sleep_battery,
            as_of=today,
            target_ml_override=rules_target_ml(),
            now=now,
            tz_name=tz_name,
        )
    except Exception as exc:  # noqa: BLE001
        errors.append(f"hydration_bars: {type(exc).__name__}")
        payload["hydration_bars"] = {"pacing": None}
    bottle = hidrate_bottle_charge()
    payload["hidrate_bottle"] = bottle
    if isinstance(payload.get("hydration_bars"), dict):
        payload["hydration_bars"]["bottle"] = bottle
    # Meal slot is Pi generate_meal_plan + last-good persist. SuperGrok does not invent meals.
    meal_plan = payload["nutrition_store"]["meal_plan"]
    goals, goals_src = load_workspace_goals()
    catalog, catalog_src = load_workspace_catalog()
    uid = str(user.get("id") or "")
    equipment, equipment_src = load_preview_equipment(uid)
    from rt_dashboard.custom_movements import load_custom_movements, merge_custom_universe
    from rt_dashboard.library_groom import (
        suggest_library_additions,
        suggest_library_removals,
    )
    from rt_dashboard.library_store import apply_library_overlay, load_library_overlay

    custom, custom_src = load_custom_movements(uid)
    catalog = merge_custom_universe(catalog, custom)
    overlay, library_src = load_library_overlay(uid)
    catalog = apply_library_overlay(catalog, overlay)
    # Frankenfit: catalog names/movements only. Set caps from goals, never default_sets=3.
    catalog = apply_goals_volume_caps(catalog, goals)
    library_suggestions = suggest_library_additions(
        catalog, equipment, sessions
    )
    library_removals = suggest_library_removals(catalog, equipment, sessions)
    from rt_dashboard.training_day import last_wake_from, training_day_iso

    last_wake = last_wake_from(
        recovery=recovery_dict, sleep_battery=sleep_battery
    )
    train_day = training_day_iso(
        now=now, last_wake_at=last_wake, tz_name=tz_name
    )
    train_parent_done = False
    try:
        from rt_dashboard.daily_plan_tasks import (
            train_parent_completed_for_planning,
        )

        train_parent_done = bool(
            train_parent_completed_for_planning(
                train_day,
                sessions=sessions,
                last_wake_at=last_wake,
                now=now,
                tz_name=tz_name,
            )
        )
    except Exception:
        train_parent_done = False
    from rt_dashboard.daily_plan_tasks import cached_training_objective

    training_objective = cached_training_objective(today) or cached_training_objective(
        train_day
    )
    try:
        workout_plan = preview_workout_plan(
            catalog,
            goals,
            sessions,
            recovery_label=recovery_dict.get("label"),
            recovery_score=recovery_dict.get("score"),
            recovery_sparse=not had_real_sleep,
            recovery_rhr_under=bool(
                (recovery_dict.get("inputs") or {}).get("rhr_under_recovered")
            ),
            as_of=today,
            equipment=equipment,
            train_parent_completed=train_parent_done,
            last_wake_at=last_wake,
            now=now,
            weighins=list(health.weight or []),
            training_objective=training_objective,
        )
    except Exception as exc:  # noqa: BLE001
        errors.append(f"workout_plan: {type(exc).__name__}")
        workout_plan = {
            "message": f"Workout plan failed: {exc}",
            "exercises": [],
        }
    effective_goals = dict(goals or {})
    if isinstance(workout_plan.get("goals"), dict):
        effective_goals = {
            **effective_goals,
            **{
                k: v
                for k, v in workout_plan["goals"].items()
                if not str(k).startswith("_")
            },
        }
    gate = rest_gate(effective_goals, recovery_dict)
    nxt = next_session_brief(sessions, effective_goals)
    workout_plan = apply_rest_gate(workout_plan, effective_goals, recovery_dict)
    # Hybrid Today slot: session_type + continuity even when exercises stay [].
    # SuperGrok Generate still owns the exercise list + cues.
    _, today_workout = dashboard_plan_slots(
        str(user.get("id") or "default"),
        sessions=sessions,
        goals=effective_goals,
        recovery=recovery_dict,
        as_of=today,
        train_parent_completed=train_parent_done,
    )
    workout_plan = stamp_today_session(
        workout_plan,
        sessions,
        effective_goals,
        recovery_dict,
        as_of=today,
        fill_rest=bool(workout_plan.get("is_rest_day"))
        or not (workout_plan.get("exercises") or []),
        next_st_override=nxt.get("next_session_type"),
        train_parent_completed=train_parent_done,
        last_wake_at=last_wake,
        now=now,
        training_objective=training_objective,
    )
    from rt_dashboard.priority_ramp import present_served_workout

    workout_plan = present_served_workout(
        workout_plan,
        goals=effective_goals,
        sessions=sessions,
        as_of=today,
        recovery=recovery_dict,
    ) or workout_plan
    pack = build_training_pack(
        effective_goals, catalog, sessions, next_brief=nxt, limit=5
    )
    pack["rest_gate"] = gate
    pack["training_continuity"] = today_workout.get("training_continuity")
    payload["workout"] = today_workout
    payload["workout_store"] = {
        "plan": workout_plan,
        "catalog": catalog,
        "equipment": equipment,
        "goals": effective_goals,
        "library_suggestions": library_suggestions,
        "library_removals": library_removals,
        "sources": {
            "catalog": catalog_src,
            "custom": custom_src,
            "goals": goals_src,
            "equipment": equipment_src,
            "library": library_src,
        },
        "next_session_type": nxt["next_session_type"],
        "training_continuity": today_workout.get("training_continuity"),
        "training_pack": pack,
    }
    try:
        from rt_dashboard.muscle_suggestions import install_suggestions

        install_suggestions(
            payload["workout_store"],
            sessions,
            user_id=str(user.get("id") or ""),
            as_of=today,
            recovery_score=recovery_dict.get("score"),
            recovery_sparse=not had_real_sleep,
            rhr_under=bool(
                (recovery_dict.get("inputs") or {}).get("rhr_under_recovered")
            ),
            weighins=list(health.weight or []),
        )
    except Exception as exc:  # noqa: BLE001
        errors.append(f"muscle_suggestions: {type(exc).__name__}")
    try:
        payload["coach"] = build_coach_payload(
            health=health,
            sessions=sessions,
            recovery=recovery,
            targets=targets,
            consumed=consumed,
            meal_plan=meal_plan,
            workout_plan=workout_plan,
            as_of=today,
            sleep_battery=sleep_battery,
            calorie_bars=payload.get("calorie_bars"),
            inventory=inventory,
            inventory_suggestions=inv_suggestions,
            inventory_removals=inv_removals,
            inventory_dark=not bool((inventory or {}).get("ingredients")),
            labs=labs,
        )
    except Exception as exc:  # noqa: BLE001
        errors.append(f"coach: {type(exc).__name__}")
        payload["coach"] = {}
    if isinstance(payload.get("coach"), dict) and consumed:
        today_board = payload["coach"].setdefault("today", {})
        nut = today_board.setdefault("nutrition", {})
        prev = nut.get("consumed") if isinstance(nut.get("consumed"), dict) else {}
        if prev.get("calories") is None and consumed.get("calories") is not None:
            nut["consumed"] = consumed
        elif not prev:
            nut["consumed"] = consumed
    today_board = {}
    if isinstance(payload.get("coach"), dict):
        today_board = payload["coach"].get("today") or {}
    try:
        daily = plan_preview(today_board, day=today)
        daily["needs_sync"] = quest_gt_sync_enabled()
        payload["daily_tasks"] = daily
        if isinstance(payload.get("coach"), dict) and isinstance(
            payload["coach"].get("today"), dict
        ):
            payload["coach"]["today"]["daily_tasks"] = daily
    except Exception as exc:  # noqa: BLE001
        errors.append(f"daily_tasks: {type(exc).__name__}")
        _needs_sync = quest_gt_sync_enabled()
        payload["daily_tasks"] = {
            "ok": False,
            "error": type(exc).__name__,
            "groups": [],
            "summary": {"done": 0, "total": 0},
            "needs_sync": _needs_sync,
            "quest_gt_sync": _needs_sync,
        }
    try:
        payload["day_constraints"] = export_day_constraints_from_dashboard(
            payload,
            workspace=None,
            sessions=sessions,
            sleep=health.sleep or [],
            write=False,
        )
    except Exception as exc:  # noqa: BLE001
        errors.append(f"day_constraints: {type(exc).__name__}")
        payload["day_constraints"] = None
    try:
        from rt_dashboard.phase_barometer import attach_phase_barometer

        attach_phase_barometer(payload, user_id=str(user.get("id") or "") or None)
    except Exception as exc:  # noqa: BLE001
        errors.append(f"phase_barometer: {type(exc).__name__}")
    try:
        from rt_dashboard.guardrails import attach_guardrails

        attach_guardrails(payload, as_of=today)
    except Exception as exc:  # noqa: BLE001
        errors.append(f"guardrails: {type(exc).__name__}")
    try:
        from rt_dashboard.muscle_sets import attach_muscle_sets

        attach_muscle_sets(payload, as_of=today)
    except Exception as exc:  # noqa: BLE001
        errors.append(f"muscle_sets: {type(exc).__name__}")
    try:
        from rt_dashboard.hsa import attach_hsa

        attach_hsa(
            payload,
            user_id=str(user.get("id") or "") or None,
            health=health,
            as_of=today,
        )
    except Exception as exc:  # noqa: BLE001
        errors.append(f"hsa: {type(exc).__name__}")
    try:
        from rt_dashboard.calorie_bars import apply_phase_aware_delta_color

        apply_phase_aware_delta_color(payload)
    except Exception as exc:  # noqa: BLE001
        errors.append(f"calorie_delta_phase_color: {type(exc).__name__}")
    payload["meta"] = {
        "role": "vercel-preview",
        "source": source,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "load_ms": int((time.perf_counter() - t0) * 1000),
        "cache": "none",
        "timezone": tz_name,
        "local_today": today,
        "training_day": train_day,
        "health_days": HEALTH_COLD_DAYS,
        "error": "; ".join(errors) if errors else None,
        "user_id": str(user.get("id") or ""),
    }
    try:
        from rt_dashboard.cut_coach import attach_coach_card

        attach_coach_card(payload, as_of=today)
    except Exception as exc:  # noqa: BLE001
        errors.append(f"coach_card: {type(exc).__name__}")
        payload["coach_card"] = None
        payload["meta"]["error"] = "; ".join(errors) if errors else None
    return 200, payload


def _write_dashboard(handler, status: int, body: dict) -> None:
    pdf = body.get("pdf") if isinstance(body, dict) else None
    if status == 200 and isinstance(pdf, (bytes, bytearray)):
        from rt_dashboard.training_log_pdf import write_pdf_response

        write_pdf_response(
            handler,
            bytes(pdf),
            str(body.get("filename") or "fitdash-training-log.pdf"),
        )
        return
    raw = json_bytes(body)
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("Content-Length", str(len(raw)))
    handler.end_headers()
    handler.wfile.write(raw)


class handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        parsed = urlparse(getattr(self, "path", "") or "")
        from api.workout._util import dispatch_client_route

        routed = dispatch_client_route(
            self.headers,
            parsed.query,
            "GET",
            path=parsed.path,
            client_host=(self.client_address or ("", 0))[0],
        )
        if routed is not None:
            status, body = routed
        else:
            status, body = dashboard_body(self.headers, parsed.query)
        _write_dashboard(self, status, body)

    def do_POST(self) -> None:
        parsed = urlparse(getattr(self, "path", "") or "")
        from api.workout._util import dispatch_client_route, read_json

        raw_len = self.headers.get("Content-Length")
        path = parsed.path or ""
        if path in ("/api/recipes/import", "/api/recipes/import/preview"):
            try:
                length = 0 if raw_len in (None, "") else int(raw_len)
            except (TypeError, ValueError):
                _write_dashboard(
                    self,
                    400,
                    {"ok": False, "error": "invalid Content-Length"},
                )
                return
            if length < 0:
                _write_dashboard(
                    self,
                    400,
                    {"ok": False, "error": "invalid Content-Length"},
                )
                return
        else:
            try:
                length = int(raw_len or 0)
            except (TypeError, ValueError):
                length = 0
        if path == "/api/recipes/import" and length > 256 * 1024:
            _write_dashboard(
                self,
                413,
                {"ok": False, "error": "body_too_large", "message": "Request body too large."},
            )
            return
        if path == "/api/recipes/import/preview":
            from rt_dashboard.recipe_import import RecipeImportError, read_preview_request
            from rt_dashboard.recipe_import_media import MAX_SCREENSHOT_JSON_BYTES

            if length > MAX_SCREENSHOT_JSON_BYTES:
                _write_dashboard(
                    self,
                    413,
                    {"ok": False, "error": "body_too_large", "message": "Request body too large."},
                )
                return
            try:
                payload = read_preview_request(self)
            except RecipeImportError as exc:
                _write_dashboard(
                    self,
                    exc.status,
                    {"ok": False, "error": exc.error, "message": exc.message},
                )
                return
        else:
            payload = read_json(self)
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
            _write_dashboard(self, status, body)
            return
        _write_dashboard(self, 405, {"ok": False, "error": "method_not_allowed"})

    def do_HEAD(self) -> None:
        self.send_response(501)
        self.send_header("Content-Type", "application/json")
        self.end_headers()

    def log_message(self, format: str, *args) -> None:
        return


app = handler
application = handler
