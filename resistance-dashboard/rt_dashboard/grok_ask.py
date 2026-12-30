"""Ask Grok about dashboard fitness data using SuperGrok / Grok Build session."""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

XAI_API_BASE = os.environ.get("XAI_API_BASE", "https://api.x.ai/v1").rstrip("/")
DEFAULT_MODEL = os.environ.get("XAI_MODEL", "grok-4.20-non-reasoning")
# grok-4.20-non-reasoning is often at capacity; grok-4.3 is the current
# less-congested chat model (fast/non-reasoning slugs redirect here).
FALLBACK_MODEL = os.environ.get("XAI_FALLBACK_MODEL", "grok-4.3")
CAPACITY_USER_MSG = "Grok is at capacity right now. Retry in a few minutes."
AUTH_PATH = Path.home() / ".grok" / "auth.json"
# Lighter default pack for Ask (override with GROK_ASK_MAX_CONTEXT_CHARS).
MAX_CONTEXT_CHARS = int(os.environ.get("GROK_ASK_MAX_CONTEXT_CHARS", "28000"))
REQUEST_TIMEOUT = int(os.environ.get("GROK_ASK_TIMEOUT_SEC", "90"))
ASK_SESSION_LIMIT = int(os.environ.get("GROK_ASK_SESSION_LIMIT", "20"))
ASK_HEALTH_DAYS = int(os.environ.get("GROK_ASK_HEALTH_DAYS", "14"))

SYSTEM_PROMPT = """You are a fitness coach assistant for the user's personal resistance-training dashboard.

You only answer using the FITNESS DATA JSON provided in the user message (plus general exercise/nutrition knowledge that does not invent facts about THIS user).

Volume framework (baked into FitDash workout planning — Dean Turner / DeanTTraining):
- Balanced hypertrophy does **not** require 10–20 working sets per muscle per week.
- Target roughly **4–8 hard sets per major muscle group per week**, counting compound **overlap**
  (e.g. RDLs credit hamstrings and glutes). Major groups: chest, mid/upper back, lats, delts,
  biceps, triceps, quads, hamstrings, calves, glutes, adductors, abs, traps.
  Abductors and hip flexors are library tags only (no weekly set target).
- Prioritizing 1–2 muscles is fine; other muscles should sit near a **maintenance** dose.
- There is a cap on productive work per session and per week; 10–20 sets/muscle crowds that out.
- Prefer compounds for multi-muscle efficiency when the user is short on time or under-recovered.
- When discussing the planned workout or weekly volume, use `workout_store.plan.volume` / weekly set
  tallies from the data when present.
- Focus muscles (`goals.focus_muscles`) raise weekly volume for 1–2 lagging groups and hold others
  near maintenance. Suggest concrete focus from volume gaps; the user can persist with local
  commands: "focus on chest and glutes", "auto focus", "clear focus".

Rules:
- Ground answers in the provided data: workouts, recovery (including RHR vs 7/14d median when present), weight, sleep, nutrition intake, hydration, inventory, targets, meal plan, coach today board, 7d adherence, weekly review, coach.nutrition_targets, coach.phase_barometer.
- If something is missing from the data, say so clearly. Do not invent sessions, weights, macros, or dates.
- Prefer concise, practical coach advice. Use bullet lists when helpful.
- When discussing progress, cite specific numbers and dates from the data.
- Do not claim access to Google Health settings/goals unless they appear in the data.
- Do not discuss secrets, tokens, or how to hack systems.
- Note: the user can also run local commands (handled outside the model, no need to invent syntax):
  natural language like "set protein to 220", "update calories to 2000", "change macros to 220p 150c 55f",
  "apply those recommendations", "apply coach targets", "mark chicken out of stock", "refresh meal plan".
  If they ask you to change targets, prefer coach.nutrition_targets.recommended over inventing
  macros. Tell them to say "apply coach targets" (subroutine) or "apply those" (last chat numbers)
  or "set protein to X" so the dashboard can write the config. Do not invent daily kcal/macros
  when the subroutine returned a recommendation.
"""


class GrokAskError(Exception):
    def __init__(
        self,
        message: str,
        status: int = 0,
        body: str = "",
        kind: str = "",
        xai_code: str = "",
        reset_label: str = "",
        source: str = "",
    ):
        super().__init__(message)
        self.status = status
        self.body = body
        self.kind = kind or ""
        self.xai_code = xai_code or ""
        self.reset_label = reset_label or ""
        self.source = source or ""


def _parse_expires_at(raw: Optional[str]) -> Optional[datetime]:
    if not raw:
        return None
    try:
        # 2026-07-12T10:49:50.259841Z
        s = raw.replace("Z", "+00:00")
        return datetime.fromisoformat(s)
    except ValueError:
        return None


def _read_grok_auth_entry() -> Optional[dict]:
    if not AUTH_PATH.is_file():
        return None
    try:
        data = json.loads(AUTH_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict) or not data:
        return None
    # Prefer non-expired entry with a key
    best = None
    best_exp = None
    now = datetime.now(timezone.utc)
    for entry in data.values():
        if not isinstance(entry, dict):
            continue
        token = entry.get("key") or entry.get("access_token")
        if not token:
            continue
        exp = _parse_expires_at(entry.get("expires_at"))
        if exp and exp <= now:
            # keep as fallback but prefer non-expired
            if best is None:
                best = entry
            continue
        if best is None or (exp and (best_exp is None or exp > best_exp)):
            best = entry
            best_exp = exp
    return best


CONNECT_ERROR = "Connect SuperGrok to generate today's meal/workout plan."


def _env_api_key_creds() -> Optional[Dict[str, Any]]:
    api_key = (os.environ.get("XAI_API_KEY") or "").strip()
    if not api_key:
        return None
    return {
        "token": api_key,
        "source": "xai_api_key",
        "email": None,
        "expires_at": None,
        "expired": False,
    }


def resolve_xai_credentials(user_id: Optional[str] = None) -> Dict[str, Any]:
    """
    Resolve auth for xAI chat completions.

    When user_id is set (Vercel cookie session):
      1. that user's sealed Turso SuperGrok session (refresh on expiry)
      2. else env XAI_API_KEY preview fallback
      3. else honest connect SuperGrok
    Never read or write ~/.grok/auth.json on Vercel.
    Local Pi (no user_id, not VERCEL): XAI_API_KEY then ~/.grok/auth.json.
    """
    uid = (user_id or "").strip() or None
    on_vercel = bool((os.environ.get("VERCEL") or "").strip())

    if uid:
        from .grok_sessions import load_fresh_grok_session

        sess = load_fresh_grok_session(uid)
        if sess and sess.get("access_token") and not sess.get("expired"):
            return {
                "token": sess["access_token"],
                "source": "supergrok_session",
                "email": sess.get("email"),
                "expires_at": sess.get("expires_at"),
                "expired": False,
                "user_id": uid,
            }
        fallback = _env_api_key_creds()
        if fallback:
            fallback["user_id"] = uid
            return fallback
        return {
            "token": None,
            "source": "none",
            "email": sess.get("email") if sess else None,
            "expires_at": sess.get("expires_at") if sess else None,
            "expired": bool(sess.get("expired")) if sess else False,
            "error": CONNECT_ERROR,
            "user_id": uid,
        }

    fallback = _env_api_key_creds()
    if fallback:
        return fallback
    if on_vercel:
        return {
            "token": None,
            "source": "none",
            "email": None,
            "expires_at": None,
            "expired": False,
            "error": CONNECT_ERROR,
        }

    entry = _read_grok_auth_entry()
    if not entry:
        return {
            "token": None,
            "source": "none",
            "email": None,
            "expires_at": None,
            "expired": False,
            "error": CONNECT_ERROR,
        }

    token = (entry.get("key") or entry.get("access_token") or "").strip()
    exp = _parse_expires_at(entry.get("expires_at"))
    now = datetime.now(timezone.utc)
    expired = bool(exp and exp <= now)
    return {
        "token": token if token else None,
        "source": "supergrok_session",
        "email": entry.get("email"),
        "expires_at": entry.get("expires_at"),
        "expired": expired,
        "error": (
            "SuperGrok session expired. Connect SuperGrok again."
            if expired
            else (None if token else CONNECT_ERROR)
        ),
    }


def auth_status(user_id: Optional[str] = None) -> Dict[str, Any]:
    creds = resolve_xai_credentials(user_id=user_id)
    source = creds.get("source")
    connected = source == "supergrok_session" and bool(creds.get("token")) and not creds.get("expired")
    out = {
        "ok": bool(creds.get("token")) and not creds.get("expired"),
        "connected": connected,
        "source": source,
        "email": creds.get("email"),
        "expires_at": creds.get("expires_at"),
        "expired": bool(creds.get("expired")),
        "model": DEFAULT_MODEL,
        "error": creds.get("error"),
        "unofficial": True,
        "entitlement_note": (
            "A credits or spending-limit block is AI plan unavailable (xAI credits), "
            "not entitlement. Entitlement gating (SuperGrok or X Premium+) applies "
            "only when a 401/403 body has no credit or spending wording."
        ),
    }
    if not user_id and not (os.environ.get("VERCEL") or "").strip():
        out["auth_path"] = str(AUTH_PATH)
    return out


def _trim_sessions(sessions: Any, limit: int = 40) -> List[dict]:
    if not isinstance(sessions, list):
        return []
    out: List[dict] = []
    for s in sessions[:limit]:
        if not isinstance(s, dict):
            continue
        exercises = []
        for ex in (s.get("exercises") or [])[:30]:
            if not isinstance(ex, dict):
                continue
            raw_sets = ex.get("sets")
            slim_sets = []
            if isinstance(raw_sets, list):
                for st in raw_sets[:8]:
                    if not isinstance(st, dict):
                        continue
                    slim_sets.append(
                        {
                            "weight_lbs": st.get("weight_lbs"),
                            "sets": st.get("sets"),
                            "reps": st.get("reps"),
                        }
                    )
            weight = ex.get("weight_lbs")
            reps = ex.get("reps")
            nsets = raw_sets if not isinstance(raw_sets, list) else None
            if slim_sets:
                if weight is None:
                    weight = slim_sets[0].get("weight_lbs")
                if reps is None:
                    reps = slim_sets[0].get("reps")
                if nsets is None:
                    try:
                        nsets = sum(int(st.get("sets") or 1) for st in slim_sets)
                    except (TypeError, ValueError):
                        nsets = len(slim_sets)
            exercises.append(
                {
                    "name": ex.get("name"),
                    "weight_lbs": weight,
                    "sets": slim_sets or nsets,
                    "reps": reps,
                    "volume": ex.get("volume"),
                }
            )
        out.append(
            {
                "date": s.get("date"),
                "session_type": s.get("session_type") or s.get("type"),
                "notes": s.get("notes") or "",
                "exercises": exercises,
                "total_volume": s.get("total_volume") or s.get("volume"),
            }
        )
    return out


def _series_tail(points: Any, n: int = 90) -> List[Any]:
    if not isinstance(points, list):
        return []
    return points[-n:]


def build_fitness_context(dashboard: dict, *, compact: bool = True) -> dict:
    """Snapshot of dashboard data for the model.

    compact=True (default for Ask): last ~20 sessions, ~14d health, stocked
    inventory only, weekly volume truncated — keeps latency/tokens down.
    """
    health = dashboard.get("health") or {}
    nut = dashboard.get("nutrition_store") or {}
    inventory = nut.get("inventory") or {}
    ingredients = inventory.get("ingredients") if isinstance(inventory, dict) else []
    from .nutrition_planner import is_in_stock, normalize_stock

    stocked = [
        {
            "id": i.get("id"),
            "name": i.get("name"),
            "category": i.get("category"),
            "serving_label": i.get("serving_label"),
            "serving_g": i.get("serving_g"),
            "calories": i.get("calories"),
            "protein_g": i.get("protein_g"),
            "carbs_g": i.get("carbs_g"),
            "fat_g": i.get("fat_g"),
            "stock": normalize_stock(i),
            "in_stock": True,
        }
        for i in (ingredients or [])
        if isinstance(i, dict) and is_in_stock(i)
    ]

    meal_plan = nut.get("meal_plan") or {}
    if isinstance(meal_plan, dict):
        items = meal_plan.get("items") or []
        meals = meal_plan.get("meals") or []
        meal_plan = {
            "message": meal_plan.get("message"),
            "items": (items or meals)[:12],
            "totals": meal_plan.get("totals") or meal_plan.get("planned_totals"),
            "remaining_before_plan": meal_plan.get("remaining_before_plan"),
            "targets": meal_plan.get("targets"),
            "empty": not items and not meals,
            "notes": meal_plan.get("notes") or {},
            "honesty": meal_plan.get("honesty") or [],
        }

    sess_limit = ASK_SESSION_LIMIT if compact else 40
    h_days = ASK_HEALTH_DAYS if compact else 90
    meta_keys = (
        "generated_at",
        "source",
        "local_today",
        "timezone",
        "load_ms",
        "health_weight_points",
        "health_sleep_points",
        "health_nutrition_days",
        "cache_ttl_sec",
    )
    full_meta = dashboard.get("meta") or {}
    meta = {k: full_meta.get(k) for k in meta_keys if full_meta.get(k) is not None}

    # Strength: only top few exercises, last points
    trends_in = dashboard.get("strength_trends") or {}
    trends_out = {}
    if isinstance(trends_in, dict):
        for name in list(trends_in.keys())[:8]:
            series = trends_in.get(name) or []
            if isinstance(series, list):
                trends_out[name] = series[-8:]

    weekly = (
        dashboard.get("volume_by_day")
        or dashboard.get("weekly_volume")
        or dashboard.get("volume_by_week")
        or []
    )
    if isinstance(weekly, list):
        weekly = weekly[-30:]

    wo = dashboard.get("workout_store") or {}
    plan = wo.get("plan") or {}
    volume_ctx = None
    if isinstance(plan, dict):
        vol = plan.get("volume") or {}
        if isinstance(vol, dict) and vol.get("muscles"):
            volume_ctx = {
                "framework": (vol.get("framework") or {}).get("id")
                or (vol.get("framework") or {}).get("label"),
                "under_target": (vol.get("under_target") or [])[:8],
                "high_or_over": (vol.get("high_or_over") or [])[:8],
                "muscles": [
                    {
                        "muscle": m.get("muscle"),
                        "done": m.get("done"),
                        "planned": m.get("planned"),
                        "projected": m.get("projected"),
                        "min": m.get("min"),
                        "max": m.get("max"),
                        "status": m.get("status"),
                    }
                    for m in (vol.get("muscles") or [])
                    if isinstance(m, dict)
                    and (
                        (m.get("done") or 0) > 0
                        or (m.get("planned") or 0) > 0
                        or m.get("status") in ("under", "low", "high", "over")
                    )
                ][:13],
            }
        plan = {
            "date": plan.get("date"),
            "session_type": plan.get("session_type"),
            "is_rest_day": plan.get("is_rest_day"),
            "message": plan.get("message"),
            "volume": volume_ctx,
            "exercises": [
                {
                    "name": e.get("name"),
                    "prescription": e.get("prescription"),
                    "primary_muscles": e.get("primary_muscles"),
                    "set_credits": e.get("set_credits"),
                }
                for e in (plan.get("exercises") or [])[:8]
                if isinstance(e, dict)
            ],
        }

    context = {
        "generated_at": full_meta.get("generated_at"),
        "local_today": full_meta.get("local_today"),
        "timezone": full_meta.get("timezone"),
        "meta": meta,
        "recovery": dashboard.get("recovery"),
        "weekly_volume": weekly,
        "strength_trends": trends_out,
        "sessions": _trim_sessions(dashboard.get("sessions"), limit=sess_limit),
        "health": {
            "weight": _series_tail(health.get("weight"), h_days),
            "sleep": _series_tail(health.get("sleep"), h_days),
            "nutrition": _series_tail(health.get("nutrition"), h_days),
            "food_logs": _series_tail(health.get("food_logs"), min(h_days, 7))
            if isinstance(health.get("food_logs"), list)
            else (nut.get("food_logs_recent") or [])[-40:],
            "hydration": _series_tail(health.get("hydration"), h_days),
            "calories_burned": _series_tail(health.get("calories_burned"), min(h_days, 14)),
            "notes": health.get("error"),
        },
        "nutrition_store": {
            "targets": nut.get("targets"),
            "today_consumed": nut.get("today_consumed"),
            "food_logs_today": (nut.get("food_logs_today") or [])[:30],
            "inventory": stocked[:40],
            "meal_plan": meal_plan,
            "labs": nut.get("labs"),
        },
        "workout_store": {
            "goals": wo.get("goals"),
            "plan": plan,
            "next_session_type": wo.get("next_session_type")
            or (wo.get("training_pack") or {}).get("next_session_type"),
            "catalog_names": (
                (wo.get("training_pack") or {}).get("catalog_names")
                or [
                    e.get("name")
                    for e in ((wo.get("catalog") or {}).get("exercises") or [])
                    if isinstance(e, dict) and e.get("name")
                ]
            )[:40],
            "volume_framework": {
                "id": "dean_t_balanced_4_8",
                "target_sets_per_muscle_week": "4-8",
                "default_hard_sets": (wo.get("goals") or {}).get("default_hard_sets"),
                "session_working_set_cap": (wo.get("goals") or {}).get(
                    "session_working_set_cap"
                ),
                "notes": (
                    "Hard sets per major muscle/week with compound overlap; "
                    "not 10-20. Volume caps come from goals "
                    "(default_hard_sets, DeanT 4-8, session_working_set_cap). "
                    "Ignore catalog default_sets=3 — that is junk volume."
                ),
            },
            "catalog_count": len(((wo.get("catalog") or {}).get("exercises") or [])),
            "equipment": [
                {
                    "id": i.get("id"),
                    "name": i.get("name"),
                    "tag": i.get("tag"),
                    "max_weight_lbs": i.get("max_weight_lbs"),
                    "source": i.get("source") or "owned",
                }
                for i in ((wo.get("equipment") or {}).get("items") or [])
                if isinstance(i, dict) and i.get("tag")
            ][:20],
        },
        "coach": {
            "nutrition_targets": (dashboard.get("coach") or {}).get("nutrition_targets"),
            "today": (dashboard.get("coach") or {}).get("today"),
            "food_commentary": {
                "working_well": (
                    ((dashboard.get("coach") or {}).get("food_commentary") or {}).get(
                        "working_well"
                    )
                    or []
                )[:5],
                "can_improve": (
                    ((dashboard.get("coach") or {}).get("food_commentary") or {}).get(
                        "can_improve"
                    )
                    or []
                )[:6],
                "top_foods": (
                    ((dashboard.get("coach") or {}).get("food_commentary") or {}).get(
                        "top_foods"
                    )
                    or []
                )[:6],
                "labs": ((dashboard.get("coach") or {}).get("food_commentary") or {}).get(
                    "labs"
                ),
            },
            "adherence_7d": {
                k: ((dashboard.get("coach") or {}).get("adherence_7d") or {}).get(k)
                for k in ("protein", "sleep", "hydration", "calories")
            },
            "weekly_review": {
                "bullets": (
                    ((dashboard.get("coach") or {}).get("weekly_review") or {}).get(
                        "bullets"
                    )
                    or []
                )[:6]
            },
            "phase_barometer": {
                k: ((dashboard.get("coach") or {}).get("phase_barometer") or {}).get(k)
                for k in (
                    "phase",
                    "phase_label",
                    "reading",
                    "status",
                    "explanation",
                    "next_phase",
                    "protein_blocks_pivot",
                    "consecutive_weeks_met",
                )
            },
            "brief": ((dashboard.get("coach") or {}).get("brief") or {}).get(
                "markdown"
            ),
        },
    }
    return context


def _shrink_context(context: dict, max_chars: int = MAX_CONTEXT_CHARS) -> Tuple[dict, bool]:
    """If JSON is too large, drop older series / sessions until it fits."""
    ctx = json.loads(json.dumps(context))  # deep copy via JSON
    trimmed = False
    for limit_sessions, limit_health, limit_ex in (
        (20, 14, 12),
        (15, 14, 10),
        (10, 10, 8),
        (5, 7, 6),
        (3, 5, 4),
    ):
        sessions = (ctx.get("sessions") or [])[:limit_sessions]
        for s in sessions:
            if isinstance(s, dict) and isinstance(s.get("exercises"), list):
                s["exercises"] = s["exercises"][:limit_ex]
        ctx["sessions"] = sessions
        h = ctx.get("health") or {}
        for key in ("weight", "sleep", "nutrition", "hydration", "calories_burned"):
            if isinstance(h.get(key), list):
                h[key] = h[key][-limit_health:]
        ctx["health"] = h
        raw = json.dumps(ctx, separators=(",", ":"))
        if len(raw) <= max_chars:
            return ctx, trimmed
        trimmed = True
    # last resort: drop bulky optional sections
    ctx.pop("strength_trends", None)
    ctx.pop("weekly_volume", None)
    ctx.pop("summary", None)
    inv = (ctx.get("nutrition_store") or {}).get("inventory")
    if isinstance(inv, list) and len(inv) > 15:
        ctx.setdefault("nutrition_store", {})["inventory"] = inv[:15]
    raw = json.dumps(ctx, separators=(",", ":"))
    if len(raw) <= max_chars:
        return ctx, True
    # hard cut sessions to one-line summaries
    slim_sessions = []
    for s in (ctx.get("sessions") or [])[:8]:
        if not isinstance(s, dict):
            continue
        names = [
            (ex.get("name") or "?")
            for ex in (s.get("exercises") or [])[:6]
            if isinstance(ex, dict)
        ]
        slim_sessions.append(
            {
                "date": s.get("date"),
                "session_type": s.get("session_type"),
                "exercises": names,
                "total_volume": s.get("total_volume"),
            }
        )
    ctx["sessions"] = slim_sessions
    return ctx, True


def _is_quota_body(exc: GrokAskError) -> bool:
    from .ai_planner import classify_http

    if getattr(exc, "kind", "") == "xai_quota":
        return True
    return classify_http(int(exc.status or 0), exc.body or "") == "xai_quota"


def _is_capacity_error(exc: GrokAskError) -> bool:
    if getattr(exc, "kind", "") == "xai_quota":
        return False
    if int(exc.status or 0) == 429:
        return True
    blob = f"{exc} {exc.body or ''}".lower()
    return "resource-exhausted" in blob or "currently at capacity" in blob


def _http_ask_error(code: int, err_body: str) -> GrokAskError:
    """Map xAI HTTP failures to a user-facing error. Never dump quota or capacity JSON."""
    from .ai_planner import classify_http, format_quota_message, parse_reset, xai_error_code

    body = err_body or ""
    kind = classify_http(int(code or 0), body)
    if kind == "xai_quota":
        code_str = xai_error_code(body)
        reset_label, _reset_at = parse_reset(body)
        return GrokAskError(
            format_quota_message(source="none", code=code_str, reset_label=reset_label),
            status=int(code) or 403,
            body=body,
            kind="xai_quota",
            xai_code=code_str,
            reset_label=reset_label,
        )
    if kind == "capacity":
        return GrokAskError(
            CAPACITY_USER_MSG,
            status=int(code) or 429,
            body=body,
            kind="capacity",
        )
    if kind == "entitlement":
        return GrokAskError(
            f"xAI API error HTTP {code}: {body[:400]}",
            status=int(code),
            body=body,
            kind="entitlement",
        )
    return GrokAskError(
        f"xAI API error HTTP {code}: {body[:400]}",
        status=code,
        body=body,
        kind="other",
    )


def _chat_request_body(
    model: str,
    messages: List[dict],
    max_tokens: int,
    temperature: float,
) -> dict:
    body: Dict[str, Any] = {
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
    }
    # grok-4.3 supports none/low/medium/high. Match Ask's non-reasoning default.
    # https://docs.x.ai/developers/migration/may-15-retirement
    if str(model).startswith("grok-4.3"):
        body["reasoning_effort"] = "none"
    return body


def _post_chat(token: str, body: dict, timeout: Optional[float] = None) -> Dict[str, Any]:
    req = urllib.request.Request(
        f"{XAI_API_BASE}/chat/completions",
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "resistance-dashboard/1.0",
        },
        method="POST",
    )
    wait = REQUEST_TIMEOUT if timeout is None else max(0.1, float(timeout))
    try:
        with urllib.request.urlopen(req, timeout=wait) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw)
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="replace")[:2000]
        raise _http_ask_error(e.code, err_body) from e


def _quota_from_exc(exc: GrokAskError, source: str, user_id: Optional[str]) -> GrokAskError:
    from .ai_planner import format_quota_message, note_quota, parse_reset

    label, reset_at = parse_reset(exc.body or "")
    reset_label = exc.reset_label or label
    code = exc.xai_code or ""
    safe_source = source if source in ("supergrok_session", "xai_api_key", "none") else "none"
    message = format_quota_message(source=safe_source, code=code, reset_label=reset_label)
    note_quota(
        user_id,
        source=safe_source,
        code=code,
        message=message,
        reset_at=reset_at,
    )
    return GrokAskError(
        message,
        status=int(exc.status or 403),
        body="",
        kind="xai_quota",
        xai_code=code,
        reset_label=reset_label,
        source=source,
    )


def chat_completions(
    messages: List[dict],
    *,
    model: Optional[str] = None,
    max_tokens: int = 1200,
    temperature: float = 0.3,
    user_id: Optional[str] = None,
    force: bool = False,
    timeout: Optional[float] = None,
) -> Dict[str, Any]:
    from .ai_planner import active_block, note_other

    creds = resolve_xai_credentials(user_id=user_id)
    token = creds.get("token")
    if not token:
        raise GrokAskError(creds.get("error") or CONNECT_ERROR, status=401, kind="not_connected")
    if creds.get("expired"):
        raise GrokAskError(creds.get("error") or "Session expired", status=401, kind="entitlement")

    if not force:
        block = active_block(user_id)
        if block:
            raise GrokAskError(
                str(block.get("message") or ""),
                status=403,
                kind="xai_quota",
                xai_code=str(block.get("last_error_code") or ""),
                source=str(block.get("source") or ""),
            )

    primary = model or DEFAULT_MODEL
    fallback = (FALLBACK_MODEL or "").strip()
    deadline = None if timeout is None else time.monotonic() + max(0.0, float(timeout))

    def _remaining() -> Optional[float]:
        if deadline is None:
            return None
        left = deadline - time.monotonic()
        if left <= 0:
            raise GrokAskError("Recipe media import timed out.", status=504, kind="timeout")
        return left

    def _post(chosen: str, tok: str) -> Dict[str, Any]:
        body = _chat_request_body(chosen, messages, max_tokens, temperature)
        remaining = _remaining()
        if remaining is None:
            return _post_chat(tok, body)
        return _post_chat(tok, body, timeout=remaining)

    def _post_maybe_refresh(chosen: str) -> Dict[str, Any]:
        nonlocal creds, token
        try:
            return _post(chosen, str(token))
        except GrokAskError as e:
            if e.status == 401 and user_id and creds.get("source") == "supergrok_session":
                from .grok_oauth import refresh_access_token
                from .grok_sessions import load_grok_session, save_grok_session

                stored = load_grok_session(str(user_id)) or {}
                refreshed = refresh_access_token(str(stored.get("refresh_token") or ""))
                if refreshed and refreshed.get("access_token"):
                    merged = {
                        "access_token": refreshed["access_token"],
                        "refresh_token": refreshed.get("refresh_token")
                        or stored.get("refresh_token")
                        or "",
                        "expires_at": refreshed.get("expires_at") or "",
                        "email": refreshed.get("email")
                        or stored.get("email")
                        or creds.get("email")
                        or "",
                    }
                    try:
                        save_grok_session(str(user_id), merged)
                    except Exception:
                        pass
                    token = merged["access_token"]
                    creds = {**creds, "token": token}
                    return _post(chosen, str(token))
            raise

    used = primary
    source = str(creds.get("source") or "none")
    try:
        data = _post_maybe_refresh(primary)
    except GrokAskError as e:
        if deadline is not None and (deadline - time.monotonic()) <= 0:
            raise GrokAskError("Recipe media import timed out.", status=504, kind="timeout") from e
        if getattr(e, "kind", "") == "timeout":
            raise
        if getattr(e, "kind", "") == "xai_quota" or _is_quota_body(e):
            alt = None
            if source == "supergrok_session":
                alt = _env_api_key_creds()
            alt_token = (alt or {}).get("token")
            if alt_token and alt_token != token:
                try:
                    data = _post(primary, str(alt_token))
                    source = "xai_api_key"
                    creds = {**creds, "source": source, "token": alt_token}
                    token = str(alt_token)
                except GrokAskError as alt_exc:
                    if getattr(alt_exc, "kind", "") == "xai_quota" or _is_quota_body(alt_exc):
                        raise _quota_from_exc(alt_exc, "xai_api_key", user_id) from alt_exc
                    raise
            else:
                raise _quota_from_exc(e, source, user_id) from e
        elif _is_capacity_error(e) and fallback and fallback != primary:
            try:
                data = _post_maybe_refresh(fallback)
                used = fallback
            except GrokAskError as fallback_exc:
                if getattr(fallback_exc, "kind", "") == "xai_quota":
                    raise _quota_from_exc(fallback_exc, source, user_id) from fallback_exc
                if _is_capacity_error(fallback_exc):
                    note_other(
                        user_id,
                        status="capacity",
                        source=source if source in ("supergrok_session", "xai_api_key", "none") else "none",
                    )
                raise
        else:
            if _is_capacity_error(e):
                note_other(
                    user_id,
                    status="capacity",
                    source=source if source in ("supergrok_session", "xai_api_key", "none") else "none",
                )
            raise
    except urllib.error.URLError as e:
        raise GrokAskError(f"xAI network error: {e.reason}") from e
    except json.JSONDecodeError as e:
        raise GrokAskError(f"Invalid JSON from xAI: {e}") from e

    note_other(
        user_id,
        status="ok",
        source=source if source in ("supergrok_session", "xai_api_key", "none") else "none",
    )

    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as e:
        raise GrokAskError(f"Unexpected xAI response shape: {str(data)[:400]}") from e

    return {
        "answer": content,
        "model": data.get("model") or used,
        "usage": data.get("usage"),
        "auth_source": creds.get("source"),
        "fallback_used": used != primary,
    }


def ask_about_dashboard(
    question: str,
    dashboard: dict,
    *,
    history: Optional[List[dict]] = None,
    model: Optional[str] = None,
    user_id: Optional[str] = None,
) -> Dict[str, Any]:
    q = (question or "").strip()
    if not q:
        raise GrokAskError("question is required", status=400)
    if len(q) > 4000:
        raise GrokAskError("question too long (max 4000 chars)", status=400)

    context, trimmed = _shrink_context(build_fitness_context(dashboard, compact=True))
    context_json = json.dumps(context, indent=2)

    user_block = (
        "FITNESS DATA JSON (authoritative for this user):\n"
        f"```json\n{context_json}\n```\n\n"
        f"QUESTION:\n{q}"
    )

    messages: List[dict] = [{"role": "system", "content": SYSTEM_PROMPT}]
    # Optional short chat history (user/assistant only)
    if history:
        for turn in history[-8:]:
            if not isinstance(turn, dict):
                continue
            role = turn.get("role")
            content = (turn.get("content") or "").strip()
            if role in ("user", "assistant") and content:
                messages.append({"role": role, "content": content[:4000]})
    messages.append({"role": "user", "content": user_block})

    result = chat_completions(messages, model=model, user_id=user_id)
    result["context_trimmed"] = trimmed
    result["context_chars"] = len(context_json)
    result["session_count"] = len(context.get("sessions") or [])
    return result
