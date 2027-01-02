"""FitDash MCP connector (stdio, read-only v1).

Calls the FitDash agent API on prism-gateway (Tailscale Serve) through the
box's tailscaled SOCKS5 proxy. The agent token is read from a file at call
time and is never logged, printed or returned.

Env (all optional):
  FITDASH_API_BASE          default https://prism-gateway.tailb1085a.ts.net:10001
  FITDASH_PROXY             default socks5://127.0.0.1:1055 ("" = direct)
  FITDASH_AGENT_TOKEN       raw bearer token; wins over files when set
  FITDASH_AGENT_TOKEN_FILE  raw-token file. When unset, FITDASH_AGENT_ENV_FILE is used
  FITDASH_AGENT_ENV_FILE    KEY=VALUE file; default ~/.config/fitdash/agent.env
                            when no token file is set. Never logged.
  FITDASH_TIMEOUT           seconds, default 60
"""

from __future__ import annotations

import datetime as dt
import os
from pathlib import Path
from typing import Any, Optional

import httpx
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

DEFAULT_BASE = "https://prism-gateway.tailb1085a.ts.net:10001"
DEFAULT_PROXY = "socks5://127.0.0.1:1055"
DEFAULT_TOKEN_FILE = "/workspace/.fitdash_agent_token"

import logging

logging.getLogger("httpx").setLevel(logging.WARNING)
mcp = MCPServer("fitdash")


class FitDashError(ToolError):
    """Plain, token-free error surfaced to the MCP client."""


def _parse_env_file(path: Path) -> str:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return ""
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        if key.strip() == "FITDASH_AGENT_TOKEN":
            return value.strip().strip('"').strip("'")
    return ""


def _token() -> str:
    env_tok = (os.environ.get("FITDASH_AGENT_TOKEN") or "").strip()
    if env_tok:
        return env_tok
    token_file = (os.environ.get("FITDASH_AGENT_TOKEN_FILE") or "").strip()
    if token_file:
        path = Path(token_file)
        try:
            tok = path.read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise FitDashError(
                f"FitDash agent token file unreadable ({type(exc).__name__})"
            ) from None
        if not tok:
            raise FitDashError("FitDash agent token file is empty")
        return tok
    env_file = (os.environ.get("FITDASH_AGENT_ENV_FILE") or "").strip()
    if not env_file:
        env_file = str(Path.home() / ".config" / "fitdash" / "agent.env")
    tok = _parse_env_file(Path(env_file))
    if tok:
        return tok
    # Last resort for older installs that still use the raw-token file.
    path = Path(DEFAULT_TOKEN_FILE)
    try:
        tok = path.read_text(encoding="utf-8").strip()
    except OSError:
        tok = ""
    if not tok:
        raise FitDashError("FitDash agent token is not configured")
    return tok


def _get(path: str, params: Optional[dict] = None) -> dict:
    base = (os.environ.get("FITDASH_API_BASE") or DEFAULT_BASE).rstrip("/")
    proxy = os.environ.get("FITDASH_PROXY", DEFAULT_PROXY).strip() or None
    if proxy and proxy.startswith("socks5h://"):
        proxy = "socks5://" + proxy[len("socks5h://"):]  # httpx resolves via proxy for socks5
    url = base + path
    try:
        with httpx.Client(proxy=proxy, timeout=float(os.environ.get("FITDASH_TIMEOUT", "60"))) as c:
            r = c.get(url, params=params, headers={"Authorization": f"Bearer {_token()}", "Accept": "application/json"})
    except FitDashError:
        raise
    except httpx.HTTPError as exc:
        raise FitDashError(f"FitDash unreachable: GET {path} failed ({type(exc).__name__}); check tailscaled SOCKS proxy / FITDASH_API_BASE") from None
    if r.status_code == 401:
        raise FitDashError(f"FitDash GET {path} -> 401 Unauthorized (agent token missing, wrong or rotated)")
    if r.status_code >= 400:
        reason = ""
        try:
            body = r.json()
            reason = str(body.get("error") or body.get("message") or "")[:120]
        except ValueError:
            reason = r.text[:120]
        raise FitDashError(f"FitDash GET {path} -> {r.status_code} {r.reason_phrase}: {reason}".rstrip(": "))
    try:
        body = r.json()
    except ValueError:
        raise FitDashError(f"FitDash GET {path} -> {r.status_code} but body is not JSON") from None
    if isinstance(body, dict) and body.get("ok") is False:
        raise FitDashError(f"FitDash GET {path} -> ok:false ({str(body.get('error'))[:120]})")
    return body


def _check_date(name: str, value: Optional[str]) -> Optional[str]:
    if value is None or value == "":
        return None
    try:
        return dt.date.fromisoformat(value).isoformat()
    except ValueError:
        raise FitDashError(f"{name} must be YYYY-MM-DD") from None


def _today_et() -> dt.date:
    from zoneinfo import ZoneInfo

    return dt.datetime.now(ZoneInfo("America/New_York")).date()


def _num(v: Any) -> Optional[float]:
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


@mcp.tool()
def get_today() -> dict:
    """Today's FitDash brief: date, bodyweight, steps, calories/protein vs targets, workout plan and
    logged exercises, hydration, sleep battery, main-lift trend summary, guardrails, and the weekly
    coach recommendation. Trimmed from GET /api/agent/today."""
    b = _get("/api/agent/today")
    t = b.get("today") or {}
    wo = t.get("workout") or {}
    nut = t.get("nutrition") or {}
    week = b.get("week") or {}
    lifts = {}
    for name, pts in (b.get("main_lifts") or {}).items():
        if pts:
            last = pts[-1]
            lifts[name] = {"last_date": last.get("date"), "e1rm": round(last.get("best_e1rm") or 0, 1), "top_set": last.get("top_set"), "sessions_90d": len(pts)}
    gr = b.get("guardrails") or {}
    card = b.get("coach_card") or {}
    return {
        "date": t.get("date"),
        # FF-4: the endpoint sends bodyweight_lbs (the old "bodyweight" key never existed, so it was always null).
        "bodyweight": t.get("bodyweight_lbs"),
        "bodyweight_date": t.get("bodyweight_date"),
        "body_fat_pct": t.get("body_fat_pct"),
        "body_fat_date": t.get("body_fat_date"),
        "body_fat_14d_avg": t.get("body_fat_14d_avg"),
        "steps": t.get("steps"),
        "nutrition": {"calories": nut.get("calories"), "protein_g": nut.get("protein_g"), "targets": nut.get("targets"), "meals": [m.get("label") for m in nut.get("meals") or []]},
        "workout": {
            "session_type": wo.get("session_type"), "is_rest_day": wo.get("is_rest_day"), "next_session_type": wo.get("next_session_type"),
            "session_closed_today": wo.get("session_closed_today"), "message": wo.get("message"),
            "plan": [{k: e.get(k) for k in ("name", "sets", "reps", "weight_lbs", "target") if k in e} for e in wo.get("plan_exercises") or []],
            "logged": [{k: e.get(k) for k in ("name", "sets", "volume") if k in e} for e in wo.get("logged_exercises") or []],
        },
        "hydration": {k: (t.get("hydration_wake") or {}).get(k) for k in ("consumed", "target", "status")},
        "wake_window": {k: (t.get("wake_window") or {}).get(k) for k in ("pct_charged", "summary", "hours_until_empty")},
        "week": {"start": week.get("start"), "end": week.get("end"), "nutrition_total": {k: (week.get("nutrition") or {}).get(k) for k in ("calories", "protein_g")},
                 "sessions_logged": len(week.get("logged_sessions") or []), "daily_bodyweight": week.get("daily_bodyweight"), "daily_steps": week.get("daily_steps")},
        "main_lifts": lifts,
        "phase": (b.get("phase_barometer") or {}).get("phase"),
        "guardrails": {"flag": gr.get("flag"), "tiles": [{k: x.get(k) for k in ("id", "status", "value", "reason")} for x in gr.get("tiles") or []]},
        "coach_recommendation": card.get("recommendation"),
    }


@mcp.tool()
def get_coach_card(as_of: Optional[str] = None) -> dict:
    """Weekly cut/cycle coach card for the last completed Mon-Sun week: weekly averages (kcal, steps,
    bodyweight) with week-over-week deltas, rate vs band, 4-week trend, TDEE estimate, strength trip
    status, protein chip, and exactly ONE recommendation. as_of: optional YYYY-MM-DD (default today ET)."""
    a = _check_date("as_of", as_of)
    b = _get("/api/agent/coach_card", {"as_of": a} if a else None)
    card = dict(b.get("coach_card") or b.get("card") or {})
    card.pop("weeks", None)
    return {"card": card, "state": b.get("state")}


def _logs(from_date: str, to_date: str) -> dict:
    return (_get("/api/agent/logs", {"from": from_date, "to": to_date}).get("data") or {})


@mcp.tool()
def get_macros_30d(end_date: Optional[str] = None) -> dict:
    """Daily calories / protein / carbs / fat totals for the 30 days ending end_date (YYYY-MM-DD,
    default today ET), summed from logged meals, plus 30-day averages over logged days and current
    targets. Days with no food logs are omitted (not zero)."""
    end = dt.date.fromisoformat(_check_date("end_date", end_date) or _today_et().isoformat())
    start = end - dt.timedelta(days=29)
    data = _logs(start.isoformat(), end.isoformat())
    days: dict = {}
    for m in data.get("meals") or []:
        d = str(m.get("date") or "")[:10]
        row = days.setdefault(d, {"date": d, "calories": 0.0, "protein_g": 0.0, "carbs_g": 0.0, "fat_g": 0.0, "meals": 0})
        row["meals"] += 1
        for k in ("calories", "protein_g", "carbs_g", "fat_g"):
            row[k] += _num(m.get(k)) or 0.0
    rows = [{k: (round(v, 1) if isinstance(v, float) else v) for k, v in days[d].items()} for d in sorted(days)]
    avg = {k: (round(sum(r[k] for r in rows) / len(rows), 1) if rows else None) for k in ("calories", "protein_g", "carbs_g", "fat_g")}
    try:
        tg = (_get("/api/agent/targets").get("data") or {})
        targets = {"phase": tg.get("phase"), "kcal": tg.get("kcal"), "macros": tg.get("macros"), "applied_at": tg.get("applied_at")}
    except FitDashError as exc:
        targets = {"error": str(exc)}
    return {"from": start.isoformat(), "to": end.isoformat(), "days_logged": len(rows), "average_per_logged_day": avg, "targets": targets, "days": rows, "as_of": data.get("meals_as_of")}


@mcp.tool()
def get_recent_food_logs(days: int = 3, limit: int = 60) -> dict:
    """Meal-level food logs for the last `days` days (1-30, default 3), newest first, capped at
    `limit` entries (1-200): date, time, name, meal type, kcal, protein/carbs/fat, serving."""
    if not 1 <= days <= 30:
        raise FitDashError("days must be 1-30")
    if not 1 <= limit <= 200:
        raise FitDashError("limit must be 1-200")
    end = _today_et()
    data = _logs((end - dt.timedelta(days=days - 1)).isoformat(), end.isoformat())
    meals = sorted(data.get("meals") or [], key=lambda m: (str(m.get("date") or ""), str(m.get("time") or "")), reverse=True)
    keep = ("date", "time", "name", "meal_type", "calories", "protein_g", "carbs_g", "fat_g", "serving_label")
    return {"from": data.get("from"), "to": data.get("to"), "count": len(meals), "returned": min(len(meals), limit),
            "meals": [{k: m.get(k) for k in keep} for m in meals[:limit]], "as_of": data.get("meals_as_of")}


@mcp.tool()
def get_recent_workouts(days: int = 14, limit: int = 10) -> dict:
    """Logged workout sessions for the last `days` days (1-92, default 14), newest first, capped at
    `limit` sessions (1-50): date, session type, volume, and per-exercise sets."""
    if not 1 <= days <= 92:
        raise FitDashError("days must be 1-92")
    if not 1 <= limit <= 50:
        raise FitDashError("limit must be 1-50")
    end = _today_et()
    data = _logs((end - dt.timedelta(days=days - 1)).isoformat(), end.isoformat())
    sess = sorted(data.get("sessions") or [], key=lambda s: str(s.get("date") or ""), reverse=True)
    return {"from": data.get("from"), "to": data.get("to"), "count": len(sess), "returned": min(len(sess), limit),
            "sessions": sess[:limit], "as_of": data.get("sessions_as_of")}


@mcp.tool()
def get_steps_history(weeks: int = 8, end_date: Optional[str] = None) -> dict:
    """Daily steps (null = not logged), 7-day rolling avg, Mon-Sun weekly averages matching the coach
    card, and the coach's current step target. weeks: 1-13 (default 8); end_date: optional YYYY-MM-DD
    (default today ET). Read-only, from GET /api/agent/steps_history."""
    if not isinstance(weeks, int) or not 1 <= weeks <= 13:
        raise FitDashError("weeks must be an integer 1-13")
    params = {"weeks": str(weeks)}
    e = _check_date("end_date", end_date)
    if e:
        params["end"] = e
    b = _get("/api/agent/steps_history", params)
    return {k: b.get(k) for k in ("schema", "tz", "as_of", "from", "to", "days", "weeks", "step_target", "coverage")}


@mcp.tool()
def fitdash_grocery(week: Optional[str] = None, venue: Optional[str] = None) -> dict:
    """Saved week's grocery list for GVG. week: optional YYYY-MM-DD (latest saved week if omitted).
    venue: optional walmart, costco, or other. Read-only GET /api/agent/grocery. Writes nothing."""
    params = {}
    w = _check_date("week", week)
    if w:
        params["week"] = w
    if venue:
        venue_norm = str(venue).strip().lower()
        if venue_norm not in ("walmart", "costco", "other"):
            raise FitDashError("venue must be walmart, costco, or other")
        params["venue"] = venue_norm
    return _get("/api/agent/grocery", params or None)


@mcp.tool()
def fitdash_logs(from_date: Optional[str] = None, to_date: Optional[str] = None) -> dict:
    """Food logs and workout sessions between from_date and to_date (YYYY-MM-DD;
    default last 7 days, max 92). Read-only GET /api/agent/logs. Writes nothing."""
    f, t = _check_date("from_date", from_date), _check_date("to_date", to_date)
    if f and t and f > t:
        raise FitDashError("from_date must be on or before to_date")
    params = {}
    if f:
        params["from"] = f
    if t:
        params["to"] = t
    return _get("/api/agent/logs", params or None)


@mcp.tool()
def get_sleep_history(from_date: Optional[str] = None, to_date: Optional[str] = None) -> dict:
    """Nightly sleep hours between from_date and to_date (YYYY-MM-DD; default last
    7 days, max 92). Read-only GET /api/agent/sleep_history. Writes nothing."""
    f, t = _check_date("from_date", from_date), _check_date("to_date", to_date)
    params = {}
    if f:
        params["from"] = f
    if t:
        params["to"] = t
    return _get("/api/agent/sleep_history", params or None)


@mcp.tool()
def get_workout_plans(from_date: Optional[str] = None, to_date: Optional[str] = None) -> dict:
    """Stored workout plans between from_date and to_date (YYYY-MM-DD; default last
    7 days, max 92). Does not generate a plan. Read-only GET /api/agent/workout_plans."""
    f, t = _check_date("from_date", from_date), _check_date("to_date", to_date)
    params = {}
    if f:
        params["from"] = f
    if t:
        params["to"] = t
    return _get("/api/agent/workout_plans", params or None)


@mcp.tool()
def get_labs() -> dict:
    """Current FitDash lab panels. Read-only GET /api/agent/labs. Writes nothing."""
    return _get("/api/agent/labs")


@mcp.tool()
def fitdash_weight(from_date: Optional[str] = None, to_date: Optional[str] = None) -> dict:
    """Daily weigh-ins between from_date and to_date (YYYY-MM-DD; default last 7 days, max 92 days):
    date, weight_lb, and source when the sample has one. One row per day; the first sample listed that
    day is the morning weigh-in. Read-only, from GET /api/agent/weight (FitDash PR #1469)."""
    f, t = _check_date("from_date", from_date), _check_date("to_date", to_date)
    if f and t:
        if f > t:
            raise FitDashError("from_date must be on or before to_date")
        if (dt.date.fromisoformat(t) - dt.date.fromisoformat(f)).days + 1 > 92:
            raise FitDashError("weight range is at most 92 days")
    params = {}
    if f:
        params["from"] = f
    if t:
        params["to"] = t
    return _get("/api/agent/weight", params or None)


COACHING_BOUNDS = {"steps": (1000, 30000), "kcal": (1200, 6000), "hydration_ml": (500, 8000)}


def _validate_coaching_target(target: str, value: Any) -> Optional[int]:
    if target not in COACHING_BOUNDS:
        raise FitDashError("target must be steps, kcal, or hydration_ml")
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or (isinstance(value, float) and not value.is_integer()):
        raise FitDashError(f"{target} must be an integer or null")
    n = int(value)
    lo, hi = COACHING_BOUNDS[target]
    if not lo <= n <= hi:
        raise FitDashError(f"{target} must be between {lo} and {hi}")
    return n


def _post(path: str, body: dict) -> dict:
    base = (os.environ.get("FITDASH_API_BASE") or DEFAULT_BASE).rstrip("/")
    proxy = os.environ.get("FITDASH_PROXY", DEFAULT_PROXY).strip() or None
    if proxy and proxy.startswith("socks5h://"):
        proxy = "socks5://" + proxy[len("socks5h://"):]
    try:
        with httpx.Client(proxy=proxy, timeout=float(os.environ.get("FITDASH_TIMEOUT", "60"))) as c:
            r = c.post(base + path, json=body, headers={"Authorization": f"Bearer {_token()}", "Accept": "application/json"})
    except FitDashError:
        raise
    except httpx.HTTPError as exc:
        raise FitDashError(f"FitDash unreachable: POST {path} failed ({type(exc).__name__})") from None
    if r.status_code == 401:
        raise FitDashError(f"FitDash POST {path} -> 401 Unauthorized (agent token missing, wrong or rotated)")
    try:
        out = r.json()
    except ValueError:
        raise FitDashError(f"FitDash POST {path} -> {r.status_code} but body is not JSON") from None
    if r.status_code >= 400 or (isinstance(out, dict) and out.get("ok") is False):
        msg = str(out.get("error") or out.get("message") or "")[:160] if isinstance(out, dict) else ""
        raise FitDashError(f"FitDash POST {path} -> {r.status_code}: {msg}")
    return out


@mcp.tool()
def get_coaching_targets(as_of: Optional[str] = None) -> dict:
    """Effective coaching targets (steps, kcal, hydration_ml). A settings override wins when set;
    otherwise the phase calendar, or coach rules. as_of: optional YYYY-MM-DD. GET /api/agent/coaching_targets."""
    a = _check_date("as_of", as_of)
    return _get("/api/agent/coaching_targets", {"as_of": a} if a else None)


@mcp.tool()
def set_coaching_target(target: str, value: Optional[int] = None) -> dict:
    """Set one coaching-target override; pass null to clear it. target: steps (1000-30000),
    kcal (1200-6000), or hydration_ml (500-8000). POST /api/agent/coaching_targets."""
    n = _validate_coaching_target(target, value)
    return _post("/api/agent/coaching_targets", {"target": target, "value": n})


# ---------------------------------------------------------------- ingredient inventory
# list / create / edit / delete pantry ingredients. See inventory_tools.py.
import sys as _sys

_sys.path.insert(0, str(Path(__file__).resolve().parent))
import inventory_tools as _inv  # noqa: E402


def _inventory_client() -> "_inv.InventoryClient":
    base = os.environ.get("FITDASH_API_BASE") or DEFAULT_BASE
    proxy = os.environ.get("FITDASH_PROXY", DEFAULT_PROXY).strip() or None
    if proxy and proxy.startswith("socks5h://"):
        proxy = "socks5://" + proxy[len("socks5h://"):]
    return _inv.InventoryClient(base, proxy, float(os.environ.get("FITDASH_TIMEOUT", "60")), _token)


def _inv_call(fn, *args, **kwargs) -> dict:
    try:
        return fn(*args, **kwargs)
    except _inv.InventoryToolError as exc:
        raise FitDashError(str(exc)) from None


@mcp.tool()
def list_ingredients(stock: Optional[str] = None, query: Optional[str] = None,
                     ingredient_id: Optional[str] = None) -> dict:
    """List FitDash pantry ingredients (read-only). Each item: id, name, category, stock
    (in|low|out, the app's stock flag), in_stock, qty, unit, updated_at, last_used_at.
    Optional filters: stock (in|low|out), query (name/id substring), ingredient_id (read one;
    errors if not found). GET /api/agent/inventory."""
    c = _inventory_client()
    return _inv_call(c.list_ingredients, stock=stock, query=query, ingredient_id=ingredient_id)


@mcp.tool()
def create_ingredient(name: str, stock: Optional[str] = None, qty: Optional[float] = None,
                      unit: Optional[str] = None, category: Optional[str] = None,
                      serving_g: Optional[float] = None, serving_label: Optional[str] = None) -> dict:
    """Create a brand-new pantry ingredient. Fails (409) if the id or name already exists.
    stock: in|low|out (default in). qty: number >= 0. unit: short text for what qty counts
    (e.g. cans, lb, g). POST /api/agent/inventory/items."""
    c = _inventory_client()
    return _inv_call(c.create_ingredient, name, stock=stock, qty=qty, unit=unit, category=category,
                     serving_g=serving_g, serving_label=serving_label)


@mcp.tool()
def edit_ingredient(ingredient_id: str, name: Optional[str] = None, stock: Optional[str] = None,
                    qty: Optional[float] = None, unit: Optional[str] = None,
                    clear_qty: bool = False, clear_unit: bool = False) -> dict:
    """Edit one pantry ingredient by id: name, stock (in|low|out), qty (number >= 0) and/or
    unit. Omitted fields stay as they are. clear_qty / clear_unit set that field to empty.
    PATCH /api/agent/inventory/items/<id>."""
    c = _inventory_client()
    return _inv_call(c.edit_ingredient, ingredient_id, name=name, stock=stock, qty=qty, unit=unit,
                     clear_qty=clear_qty, clear_unit=clear_unit)


@mcp.tool()
def delete_ingredient(ingredient_id: str) -> dict:
    """Delete one pantry ingredient by id. Fails if the id is unknown, or if saved recipes
    still use it. DELETE /api/agent/inventory/items/<id>."""
    c = _inventory_client()
    return _inv_call(c.delete_ingredient, ingredient_id)

if __name__ == "__main__":
    mcp.run()
