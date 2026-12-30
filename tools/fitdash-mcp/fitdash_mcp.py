"""FitDash MCP server: stdio wrapper over the FitDash agent API.

Slice 2 of #1281. The section tools issue a single GET against
/api/agent/<section> and return the JSON body unchanged (including
generated_at / as_of).

Coaching targets (#1370) add one read and one narrow write, both with the
same agent token:

  get_coaching_targets  GET  /api/agent/coaching_targets
  get_coach_card        GET  /api/agent/coach_card
  get_phase             GET  /api/agent/phase
  set_coaching_target   POST /api/agent/coaching_targets

A settings override wins. Otherwise the phase calendar (coach rules when
the calendar does not set that target). steps must be 1000–30000.

Env:
  FITDASH_AGENT_TOKEN       bearer token (else read from FITDASH_AGENT_TOKEN_FILE)
  FITDASH_AGENT_TOKEN_FILE  default /workspace/.fitdash_agent_token
  FITDASH_API_BASE          default https://prism-gateway.tailb1085a.ts.net:10001
  FITDASH_PROXY             e.g. socks5h://127.0.0.1:1055 (remote DNS); empty = direct
  FITDASH_TIMEOUT           seconds, default 20
"""
from __future__ import annotations

import datetime as _dt
import os
from pathlib import Path
from typing import Any

import httpx

DEFAULT_BASE = "https://prism-gateway.tailb1085a.ts.net:10001"
DEFAULT_TOKEN_FILE = "/workspace/.fitdash_agent_token"
SECTIONS = ("targets", "inventory", "logs", "weight", "plan", "training", "recovery")
MAX_LOG_DAYS = 92

# Returned-data notes for the More-tab catalog. Keep each ``returns`` string
# identical to the sentence in resistance-dashboard/static/index.html.
TOOL_CATALOG = (
    {
        "name": "fitdash_targets",
        "access": "read",
        "returns": (
            "Applied nutrition targets: phase, kcal, macros (protein_g, carbs_g, fat_g, "
            "fiber_g, sugar_g, sodium_mg), updated_at, applied_at, recommended, updated_by, source, and note."
        ),
    },
    {
        "name": "fitdash_inventory",
        "access": "read",
        "returns": (
            "Pantry rows: id, name, category, qty, in_stock, updated_at, last_used_at, "
            "plus count, in_stock_count, and the pantry source."
        ),
    },
    {
        "name": "fitdash_logs",
        "access": "read",
        "returns": (
            "Food logs and workout sessions between from and to (default last 7 days, max 92): "
            "meal date, time, name, meal_type, calories, protein_g, carbs_g, fat_g, serving_label, source, log_id; "
            "session date, session_type, closed_at, volume, and exercise name, sets, and volume."
        ),
    },
    {
        "name": "fitdash_weight",
        "access": "read",
        "returns": (
            "Daily weigh-ins between from and to (default last 7 days, max 92): "
            "date, weight_lb, and source when the sample has one. "
            "One row per day; the first sample listed that day is the morning weigh-in."
        ),
    },
    {
        "name": "fitdash_plan",
        "access": "read",
        "returns": (
            "Stored plan only: today's date, workout, meal_plan, and nutrition, plus the week start, end, "
            "workout_plan, goals, and week nutrition. It does not generate a plan."
        ),
    },
    {
        "name": "fitdash_training",
        "access": "read",
        "returns": (
            "Today and week training payload, including muscle_sets (sets, budget, coach, rolling 7-day window) "
            "and guardrails."
        ),
    },
    {
        "name": "fitdash_recovery",
        "access": "read",
        "returns": (
            "Latest sleep (date, sleep_hours, efficiency_pct, source), readiness label, score, and reasons, "
            "and hydration consumed_ml, target_ml, and status."
        ),
    },
    {
        "name": "fitdash_grocery",
        "access": "read",
        "returns": (
            "Saved week's grocery list: week_start, plan_revision, generated_at, pantry_as_of, store, "
            "lines with item, quantity, grams needed minus pantry, Walmart or Costco venue, and status, "
            "plus check and staples sections, estimated_total, and pickup_split. Read-only."
        ),
    },
    {
        "name": "get_coaching_targets",
        "access": "read",
        "returns": (
            "Effective steps, kcal, and hydration_ml for as_of, each with its value and whether a settings "
            "override or the phase calendar supplied it."
        ),
    },
    {
        "name": "get_coach_card",
        "access": "read",
        "returns": (
            "Coach card JSON, including phase_report: phase (cut or bulk), median_7d, hits, hits_needed, "
            "counted, counted_needed, median_14d, thin, paused, flip_applied, flip_date, flip_trigger, "
            "and targets (calories, protein_g, carbs_g, fat_g, phase), and phase_check (Phase check card: "
            "hits of hits_needed, counted, median_7d, median_14d, bf_avg_14d, earliest_switch_date, on_switch "
            "and ramp calories from the live TDEE, weight_rate, lifts, labs, and applies_automatically: true, "
            "meaning FitDash switches the phase by itself when the rule is met)."
        ),
    },
    {
        "name": "get_phase",
        "access": "read",
        "returns": (
            "phase (cut or bulk), median_7d, hits, hits_needed, counted, counted_needed, median_14d, "
            "thin, paused, flip_applied, flip_date, flip_trigger, status, threshold_label, auto_flip, as_of, "
            "and targets (calories, protein_g, carbs_g, fat_g, phase), plus the same phase_check block "
            "(applies_automatically: true: the switch happens automatically)."
        ),
    },
    {
        "name": "set_coaching_target",
        "access": "write",
        "returns": (
            "Writes one override for steps, kcal, or hydration_ml (null clears it) and returns the updated "
            "effective targets. This page does not call it."
        ),
    },
)


class FitDashError(RuntimeError):
    """Error safe to surface to the MCP client (never contains the token)."""


def _base_url() -> str:
    return os.environ.get("FITDASH_API_BASE", DEFAULT_BASE).rstrip("/")


def _proxy() -> str | None:
    p = os.environ.get("FITDASH_PROXY", "").strip()
    if not p:
        return None
    # httpx's SOCKS transport already resolves hostnames on the proxy side,
    # so socks5h:// (curl --socks5-hostname) maps to socks5://.
    if p.startswith("socks5h://"):
        p = "socks5://" + p[len("socks5h://"):]
    return p


def _token() -> str:
    tok = os.environ.get("FITDASH_AGENT_TOKEN", "").strip()
    if tok:
        return tok
    path = Path(os.environ.get("FITDASH_AGENT_TOKEN_FILE", DEFAULT_TOKEN_FILE))
    try:
        tok = path.read_text().strip()
    except OSError:
        tok = ""
    if not tok:
        raise FitDashError(
            "No FitDash agent token: set FITDASH_AGENT_TOKEN or FITDASH_AGENT_TOKEN_FILE"
        )
    return tok


def _check_date(name: str, value: str | None) -> _dt.date | None:
    if value in (None, ""):
        return None
    try:
        return _dt.date.fromisoformat(value)
    except ValueError:
        raise FitDashError(f"{name} must be YYYY-MM-DD, got {value!r}") from None


def fetch(section: str, params: dict[str, str] | None = None,
          transport: httpx.BaseTransport | None = None, *,
          path: str | None = None) -> Any:
    """GET /api/agent/<section> and return the decoded JSON as-is."""
    if path is None:
        if section not in SECTIONS:
            raise FitDashError(f"unknown section {section!r}")
        path = f"/api/agent/{section}"
        label = section
    else:
        label = path
    url = f"{_base_url()}{path}"
    headers = {"Authorization": f"Bearer {_token()}", "Accept": "application/json"}
    kwargs: dict[str, Any] = {"timeout": float(os.environ.get("FITDASH_TIMEOUT", "20"))}
    if transport is not None:
        kwargs["transport"] = transport
    elif _proxy():
        kwargs["proxy"] = _proxy()
    try:
        with httpx.Client(**kwargs) as client:
            resp = client.get(url, params=params or None, headers=headers)
    except httpx.TimeoutException:
        raise FitDashError(f"FitDash API timed out: {url}") from None
    except (httpx.TransportError, OSError) as exc:
        raise FitDashError(
            f"FitDash API unreachable at {url} ({type(exc).__name__}); "
            "check FITDASH_API_BASE / FITDASH_PROXY and that the tailnet proxy is up"
        ) from None
    if resp.status_code == 401:
        raise FitDashError(
            "FitDash API returned 401 Unauthorized: agent token missing, wrong or rotated"
        )
    if resp.status_code == 403:
        raise FitDashError("FitDash API returned 403 Forbidden")
    if resp.status_code >= 400:
        detail = resp.text[:300].replace(headers["Authorization"], "Bearer ***")
        raise FitDashError(f"FitDash API {label} returned HTTP {resp.status_code}: {detail}")
    try:
        return resp.json()
    except ValueError:
        raise FitDashError(f"FitDash API {label} returned non-JSON body") from None


def _window_params(section: str, from_: str | None, to: str | None) -> dict[str, str]:
    f, t = _check_date("from", from_), _check_date("to", to)
    if f and t:
        if f > t:
            raise FitDashError("from must be on or before to")
        if (t - f).days + 1 > MAX_LOG_DAYS:
            raise FitDashError(f"{section} range is at most {MAX_LOG_DAYS} days")
    return {k: v.isoformat() for k, v in (("from", f), ("to", t)) if v}


def fetch_logs(from_: str | None = None, to: str | None = None,
               transport: httpx.BaseTransport | None = None) -> Any:
    return fetch("logs", _window_params("logs", from_, to), transport=transport)


def fetch_weight(from_: str | None = None, to: str | None = None,
                 transport: httpx.BaseTransport | None = None) -> Any:
    return fetch("weight", _window_params("weight", from_, to), transport=transport)


# Keep these aligned with rt_dashboard.coaching_targets.BOUNDS.
COACHING_BOUNDS = {
    "steps": (1000, 30000),
    "kcal": (1200, 6000),
    "hydration_ml": (500, 8000),
}


def validate_coaching_target(target: str, value: int | None) -> int | None:
    """Reject a target outside the server bounds before the request is sent."""
    if target not in COACHING_BOUNDS:
        raise FitDashError("target must be steps, kcal, or hydration_ml")
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise FitDashError(f"{target} must be an integer or null")
    if isinstance(value, float) and not float(value).is_integer():
        raise FitDashError(f"{target} must be an integer or null")
    number = int(value)
    lo, hi = COACHING_BOUNDS[target]
    if number < lo or number > hi:
        raise FitDashError(f"{target} must be between {lo} and {hi}")
    return number


def post_json(path: str, body: dict, transport: httpx.BaseTransport | None = None) -> Any:
    """POST JSON with the same agent token and error wording as GET."""
    url = f"{_base_url()}{path}"
    headers = {
        "Authorization": f"Bearer {_token()}",
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    kwargs: dict[str, Any] = {"timeout": float(os.environ.get("FITDASH_TIMEOUT", "20"))}
    if transport is not None:
        kwargs["transport"] = transport
    elif _proxy():
        kwargs["proxy"] = _proxy()
    try:
        with httpx.Client(**kwargs) as client:
            resp = client.post(url, json=body, headers=headers)
    except httpx.TimeoutException:
        raise FitDashError(f"FitDash API timed out: {url}") from None
    except (httpx.TransportError, OSError) as exc:
        raise FitDashError(
            f"FitDash API unreachable at {url} ({type(exc).__name__}); "
            "check FITDASH_API_BASE / FITDASH_PROXY and that the tailnet proxy is up"
        ) from None
    if resp.status_code == 401:
        raise FitDashError(
            "FitDash API returned 401 Unauthorized: agent token missing, wrong or rotated"
        )
    if resp.status_code == 403:
        raise FitDashError("FitDash API returned 403 Forbidden")
    if resp.status_code >= 400:
        detail = resp.text[:300].replace(headers["Authorization"], "Bearer ***")
        raise FitDashError(f"FitDash API {path} returned HTTP {resp.status_code}: {detail}")
    try:
        return resp.json()
    except ValueError:
        raise FitDashError(f"FitDash API {path} returned non-JSON body") from None


def fetch_coaching_targets(as_of: str | None = None,
                           transport: httpx.BaseTransport | None = None) -> Any:
    _check_date("as_of", as_of)
    params = {"as_of": as_of} if as_of else None
    return fetch("", params, transport=transport, path="/api/agent/coaching_targets")


def fetch_phase(as_of: str | None = None,
                transport: httpx.BaseTransport | None = None) -> Any:
    _check_date("as_of", as_of)
    params = {"as_of": as_of} if as_of else None
    return fetch("", params, transport=transport, path="/api/agent/phase")


def fetch_coach_card(as_of: str | None = None,
                     transport: httpx.BaseTransport | None = None) -> Any:
    _check_date("as_of", as_of)
    params = {"as_of": as_of} if as_of else None
    return fetch("", params, transport=transport, path="/api/agent/coach_card")


def fetch_grocery(week: str | None = None, venue: str | None = None,
                  transport: httpx.BaseTransport | None = None) -> Any:
    _check_date("week", week)
    params = {}
    if week:
        params["week"] = week
    if venue:
        venue_norm = str(venue).strip().lower()
        if venue_norm not in ("walmart", "costco", "other"):
            raise FitDashError("venue must be walmart, costco, or other")
        params["venue"] = venue_norm
    return fetch("", params or None, transport=transport, path="/api/agent/grocery")


def post_coaching_target(target: str, value: int | None,
                         transport: httpx.BaseTransport | None = None) -> Any:
    number = validate_coaching_target(target, value)
    return post_json(
        "/api/agent/coaching_targets",
        {"target": target, "value": number},
        transport=transport,
    )


def build_server():
    from mcp.server.fastmcp import FastMCP

    mcp = FastMCP("fitdash")

    @mcp.tool()
    def fitdash_targets() -> dict:
        """FitDash nutrition/training targets (read-only)."""
        return fetch("targets")

    @mcp.tool()
    def fitdash_inventory() -> dict:
        """FitDash food/supplement inventory (read-only)."""
        return fetch("inventory")

    @mcp.tool()
    def fitdash_logs(from_date: str | None = None, to_date: str | None = None) -> dict:
        """FitDash daily logs. Dates YYYY-MM-DD; default last 7 days, max 92 days."""
        return fetch_logs(from_date, to_date)

    @mcp.tool()
    def fitdash_weight(from_date: str | None = None, to_date: str | None = None) -> dict:
        """Daily weigh-ins. Dates YYYY-MM-DD; default last 7 days, max 92 days."""
        return fetch_weight(from_date, to_date)

    @mcp.tool()
    def fitdash_plan() -> dict:
        """FitDash current plan (read-only)."""
        return fetch("plan")

    @mcp.tool()
    def fitdash_training() -> dict:
        """FitDash training state (read-only)."""
        return fetch("training")

    @mcp.tool()
    def fitdash_recovery() -> dict:
        """FitDash recovery state (read-only)."""
        return fetch("recovery")

    @mcp.tool()
    def fitdash_grocery(week: str | None = None, venue: str | None = None) -> dict:
        """Saved week's grocery list (read-only).

        week is YYYY-MM-DD; omit it for the latest saved week.
        venue is walmart, costco, or other. Writes nothing.
        """
        return fetch_grocery(week, venue)

    @mcp.tool()
    def get_coaching_targets(as_of: str | None = None) -> dict:
        """Effective coaching targets (steps, kcal, hydration_ml).

        A settings override wins when one is set. Otherwise the phase
        calendar, or the coach rules when the calendar does not set that
        target. as_of is YYYY-MM-DD; omit it for the server's local today.
        """
        return fetch_coaching_targets(as_of)

    @mcp.tool()
    def get_coach_card(as_of: str | None = None) -> dict:
        """Coach card, including the structured body-fat phase_report.

        phase_report has phase (cut or bulk), median_7d, hits out of
        hits_needed, counted out of counted_needed, median_14d, thin,
        paused, flip_applied, flip_date, and calorie/macro targets.
        phase_check is the Phase check card (counter, earliest switch date,
        switch and ramp calories). applies_automatically is true: FitDash
        switches the phase by itself when the body-fat rule is met.
        as_of is YYYY-MM-DD; omit it for the server's local today.
        """
        return fetch_coach_card(as_of)

    @mcp.tool()
    def get_phase(as_of: str | None = None) -> dict:
        """Current cut/bulk phase from the body-fat median rule.

        Returns phase, median_7d, hits, hits_needed, counted,
        counted_needed, median_14d, thin, paused, flip_applied, flip_date,
        flip_trigger, and targets (calories, protein_g, carbs_g, fat_g, phase),
        plus phase_check. applies_automatically is true: the switch is applied
        automatically when the rule is met.
        as_of is YYYY-MM-DD; omit it for the server's local today.
        """
        return fetch_phase(as_of)

    @mcp.tool()
    def set_coaching_target(target: str, value: int | None) -> dict:
        """Set one coaching-target override. Pass null to clear it.

        target is steps, kcal, or hydration_ml.
        steps is an integer from 1000 to 30000.
        kcal is an integer from 1200 to 6000.
        hydration_ml is an integer from 500 to 8000.
        """
        return post_coaching_target(target, value)

    return mcp


def main() -> None:
    build_server().run()  # stdio


if __name__ == "__main__":
    main()
