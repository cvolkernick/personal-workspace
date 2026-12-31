"""Save, read, and list a 7-day recipe week. Grocery reads stay separate.

Generate and save write only ``nutrition_recipe_weeks``. They do not
touch ``nutrition_meal_plan``, pantry stock, carts, holds, or food logs.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import parse_qs

from .recipe_planner import (
    WeekPlanError,
    generate_week_shopping_plan,
    load_week_targets,
    rebuild_week_days,
    cooking_batches_from_days,
)
from .recipe_week_store import STATUS_DRAFT, STATUS_SAVED, default_store


def _iso_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _week_start(raw: Any) -> str:
    text = str(raw or "").strip()[:10]
    try:
        datetime.strptime(text, "%Y-%m-%d")
    except ValueError as exc:
        raise WeekPlanError("week_start must be YYYY-MM-DD", error="invalid_week", status=400) from exc
    return text


def _query_first(query: str, key: str) -> str:
    values = parse_qs(query or "").get(key) or []
    return str(values[0] if values else "").strip()


def _load_recipes(user_id: str, inventory: Optional[dict], posted: Optional[Sequence[dict]] = None) -> List[dict]:
    if posted:
        return [rec for rec in posted if isinstance(rec, dict)]
    from .recipe_store import list_recipes, load_nourish_recipes

    try:
        recipes, _src = list_recipes(str(user_id or ""), inventory)
    except Exception:
        recipes = []
    if recipes:
        return recipes
    return load_nourish_recipes(inventory)


def _public_week(row: dict) -> dict:
    return {
        "ok": True,
        "week_start": row.get("week_start"),
        "revision": row.get("revision"),
        "plan_revision": row.get("plan_revision") or row.get("revision"),
        "status": row.get("status"),
        "targets": row.get("target_snapshot") or {},
        "target_snapshot": row.get("target_snapshot") or {},
        "days": row.get("days") or [],
        "cooking_batches": row.get("cooking_batches") or [],
        "frozen_recipe_quantities": row.get("frozen_recipe_quantities") or {},
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
        "writes_stock": False,
        "wrote_food_log": False,
    }


def generate_week(
    user_id: str,
    body: Optional[dict] = None,
    *,
    inventory: Optional[dict] = None,
    recipes: Optional[Sequence[dict]] = None,
    targets_record: Optional[dict] = None,
    store=None,
) -> dict:
    uid = str(user_id or "").strip()
    if not uid:
        raise WeekPlanError("user_id required", error="auth_required", status=401)
    payload = body if isinstance(body, dict) else {}
    week_start = _week_start(payload.get("week_start") or payload.get("week"))
    targets = load_week_targets(uid, targets_record)
    inv = inventory if isinstance(inventory, dict) else {"ingredients": []}
    lib = _load_recipes(uid, inv, recipes if recipes is not None else payload.get("recipes"))
    recipe_ids = payload.get("recipe_ids") if isinstance(payload.get("recipe_ids"), list) else None
    plan = generate_week_shopping_plan(
        inv,
        targets,
        lib,
        week_start=week_start,
        recipe_ids=recipe_ids,
    )
    plan["ok"] = True
    plan["revision"] = None
    plan["plan_revision"] = None
    return plan


def edit_week(
    user_id: str,
    body: Optional[dict] = None,
    *,
    inventory: Optional[dict] = None,
    recipes: Optional[Sequence[dict]] = None,
    targets_record: Optional[dict] = None,
    store=None,
) -> dict:
    uid = str(user_id or "").strip()
    if not uid:
        raise WeekPlanError("user_id required", error="auth_required", status=401)
    payload = body if isinstance(body, dict) else {}
    week_start = _week_start(payload.get("week_start") or payload.get("week"))
    targets = load_week_targets(uid, targets_record)
    inv = inventory if isinstance(inventory, dict) else {"ingredients": []}
    lib = _load_recipes(uid, inv, recipes if recipes is not None else payload.get("recipes"))
    store = store or default_store()
    existing = None
    if payload.get("revision") is not None:
        existing = store.get(uid, week_start, revision=int(payload.get("revision")))
    if existing is None:
        existing = store.get(uid, week_start)
    days_in = payload.get("days") if isinstance(payload.get("days"), list) else None
    if days_in is None and existing:
        days_in = existing.get("days")
    if not days_in:
        raise WeekPlanError("days required to edit a week", error="missing_days", status=400)
    honest = []
    from .recipe_planner import _honest_week_recipe

    for rec in lib:
        computed = _honest_week_recipe(rec, inv)
        if computed:
            honest.append(computed)
    by_id = {str(rec.get("id") or ""): rec for rec in honest}
    cook_days = payload.get("cook_days")
    if not isinstance(cook_days, list) or len(cook_days) < 2:
        cook_days = (existing or {}).get("cook_days") or [0, 3]
        if existing and existing.get("cooking_batches"):
            cook_days = [int(batch.get("cook_day") or 0) for batch in existing.get("cooking_batches") or []]
    days = rebuild_week_days(days_in, by_id, targets, week_start=week_start, cook_days=cook_days)
    frozen = dict((existing or {}).get("frozen_recipe_quantities") or {})
    from .recipe_planner import _freeze_recipe

    for rec in honest:
        rid = str(rec.get("id") or "")
        if rid and rid not in frozen:
            frozen[rid] = _freeze_recipe(rec)
    batches = cooking_batches_from_days(days, frozen, cook_days)
    return {
        "ok": True,
        "week_start": week_start,
        "status": STATUS_DRAFT,
        "targets": targets,
        "target_snapshot": targets,
        "days": days,
        "cook_days": cook_days,
        "cooking_batches": batches,
        "frozen_recipe_quantities": frozen,
        "writes_stock": False,
        "wrote_food_log": False,
    }


def save_week(
    user_id: str,
    body: Optional[dict] = None,
    *,
    inventory: Optional[dict] = None,
    recipes: Optional[Sequence[dict]] = None,
    targets_record: Optional[dict] = None,
    store=None,
) -> dict:
    uid = str(user_id or "").strip()
    if not uid:
        raise WeekPlanError("user_id required", error="auth_required", status=401)
    payload = body if isinstance(body, dict) else {}
    store = store or default_store()
    if isinstance(payload.get("days"), list) and payload.get("days"):
        plan = edit_week(
            uid,
            payload,
            inventory=inventory,
            recipes=recipes,
            targets_record=targets_record,
            store=store,
        )
    else:
        plan = generate_week(
            uid,
            payload,
            inventory=inventory,
            recipes=recipes,
            targets_record=targets_record,
            store=store,
        )
    week_start = plan["week_start"]
    revision = store.next_revision(uid, week_start)
    now = _iso_now()
    saved = store.put(
        {
            "user_id": uid,
            "week_start": week_start,
            "revision": revision,
            "status": STATUS_SAVED,
            "target_snapshot": plan.get("target_snapshot") or plan.get("targets") or {},
            "days": plan.get("days") or [],
            "cooking_batches": plan.get("cooking_batches") or [],
            "frozen_recipe_quantities": plan.get("frozen_recipe_quantities") or {},
            "created_at": now,
            "updated_at": now,
        }
    )
    out = _public_week(saved)
    out["status"] = STATUS_SAVED
    return out


def read_week(
    user_id: str,
    week_start: str,
    *,
    revision: Optional[int] = None,
    store=None,
) -> dict:
    uid = str(user_id or "").strip()
    if not uid:
        raise WeekPlanError("user_id required", error="auth_required", status=401)
    start = _week_start(week_start)
    store = store or default_store()
    row = store.get(uid, start, revision=revision)
    if not row:
        raise WeekPlanError("week not found", error="not_found", status=404)
    return _public_week(row)


def list_weeks(user_id: str, *, store=None) -> dict:
    uid = str(user_id or "").strip()
    if not uid:
        raise WeekPlanError("user_id required", error="auth_required", status=401)
    store = store or default_store()
    rows = store.list_weeks(uid)
    return {
        "ok": True,
        "weeks": [
            {
                "week_start": row.get("week_start"),
                "revision": row.get("revision"),
                "status": row.get("status"),
                "updated_at": row.get("updated_at"),
            }
            for row in rows
        ],
    }


def respond_week(user_id: str, payload: Optional[dict] = None, *, method: str = "POST", query: str = "", **kwargs) -> Tuple[int, dict]:
    try:
        method = (method or "GET").upper()
        if method == "GET":
            week = _query_first(query, "week")
            listing = str(_query_first(query, "list") or "").lower() in {"1", "true", "yes"}
            if listing or not week:
                return 200, list_weeks(user_id, store=kwargs.get("store"))
            revision = _query_first(query, "revision")
            return 200, read_week(
                user_id,
                week,
                revision=int(revision) if revision else None,
                store=kwargs.get("store"),
            )
        body = payload if isinstance(payload, dict) else {}
        action = str(body.get("action") or "").strip().lower()
        if action in ("", "generate"):
            return 200, generate_week(user_id, body, **kwargs)
        if action == "edit":
            return 200, edit_week(user_id, body, **kwargs)
        if action == "save":
            return 200, save_week(user_id, body, **kwargs)
        raise WeekPlanError("action must be generate, edit, or save", error="invalid_action", status=400)
    except WeekPlanError as exc:
        return exc.status, {"ok": False, "error": exc.error, "message": exc.message}
    except Exception:
        return 500, {
            "ok": False,
            "error": "week_store_error",
            "message": "Could not read the saved week.",
        }


def respond_week_list(user_id: str, **kwargs) -> Tuple[int, dict]:
    try:
        return 200, list_weeks(user_id, store=kwargs.get("store"))
    except WeekPlanError as exc:
        return exc.status, {"ok": False, "error": exc.error, "message": exc.message}
    except Exception:
        return 500, {
            "ok": False,
            "error": "week_store_error",
            "message": "Could not read the saved week.",
        }


def agent_grocery_uid() -> str:
    from .agent_read import agent_inventory_uid, agent_targets_uid

    return agent_targets_uid() or agent_inventory_uid()


def build_agent_grocery(
    *,
    week: Optional[str] = None,
    venue: Optional[str] = None,
    user_id: Optional[str] = None,
    store=None,
    inventory: Optional[dict] = None,
    pantry_as_of: Optional[str] = None,
    restock_items: Optional[Sequence[dict]] = None,
) -> dict:
    from .grocery_list import saved_week_grocery_payload
    from .inventory_store import load_inventory_readonly

    uid = str(user_id if user_id is not None else agent_grocery_uid() or "")
    store = store or default_store()
    saved = None
    if week:
        saved = store.get(uid, _week_start(week), saved_only=True)
    else:
        saved = store.latest_saved(uid)
    if not saved:
        raise WeekPlanError("saved week not found", error="not_found", status=404)
    if inventory is None:
        inventory, _src = load_inventory_readonly(uid)
        if pantry_as_of is None:
            try:
                from .agent_read import read_inventory_record

                rec = read_inventory_record(uid)
                pantry_as_of = rec.get("updated_at")
            except Exception:
                pantry_as_of = None
    return saved_week_grocery_payload(
        saved,
        inventory,
        venue=venue,
        pantry_as_of=pantry_as_of,
        restock_items=restock_items,
    )


def respond_agent_grocery(headers, query: str = "", **kwargs) -> Tuple[int, dict]:
    from .agent_read import agent_read_gate

    denied = agent_read_gate(headers)
    if denied:
        return 401, denied
    try:
        week = _query_first(query, "week") or None
        venue = _query_first(query, "venue") or None
        return 200, build_agent_grocery(week=week, venue=venue, **kwargs)
    except WeekPlanError as exc:
        return exc.status, {"ok": False, "error": exc.error, "message": exc.message}
    except Exception as exc:  # noqa: BLE001
        return 500, {"ok": False, "error": "grocery_failed", "message": type(exc).__name__}
