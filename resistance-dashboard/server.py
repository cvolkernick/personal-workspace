#!/usr/bin/env python3
"""FitDash (resistance training dashboard) server — real entry path.

Usage:
  python3 server.py                          # http://127.0.0.1:8787/
  python3 server.py 8787                     # legacy positional port
  python3 server.py --port 8787 --host 0.0.0.0 --no-browser --local
"""

from __future__ import annotations

import argparse
import base64
import contextvars
import gzip
import json
import logging
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout
from datetime import datetime
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple, TypeVar
from urllib.parse import parse_qs, quote, urlparse

T = TypeVar("T")

ROOT = Path(__file__).resolve().parent


def normalize_workspace_env(environ=None) -> str:
    """Expand ``$HOME`` / ``~`` in LOCAL_WORKSPACE_DIR.

    systemd ``EnvironmentFile=`` does not expand variables, so a line like
    ``LOCAL_WORKSPACE_DIR=$HOME/personal-workspace`` reached the process
    literally and resolved relative to the working directory
    (``apps/fitdash/$HOME/personal-workspace``). The exercise catalog was then
    missing, the library fell back to the built-in default, and plans had no
    lifts. Normalize once at import so every reader sees the real path.
    """
    env = os.environ if environ is None else environ
    raw = (env.get("LOCAL_WORKSPACE_DIR") or "").strip()
    if not raw:
        return ""
    expanded = os.path.expanduser(os.path.expandvars(raw))
    if expanded != raw:
        env["LOCAL_WORKSPACE_DIR"] = expanded
    return expanded


normalize_workspace_env()


def with_stamped_next_session(dashboard):
    """Give /api/ask/plan the letter Today stamped (e.g. LEGS).

    Vercel's dashboard exposed ``workout_store.next_session_type``; prism's
    ``load_dashboard_data`` only has ``workout_store.plan``. Without it Grok
    picked its own split, so the saved plan disagreed with Today's letter.
    """
    if not isinstance(dashboard, dict):
        return dashboard
    store = dashboard.get("workout_store")
    if not isinstance(store, dict) or store.get("next_session_type"):
        return dashboard
    plan = store.get("plan") if isinstance(store.get("plan"), dict) else {}
    letter = str(plan.get("session_type") or "").strip().lower()
    if not letter or letter == "rest" or plan.get("is_rest_day"):
        letter = str(plan.get("next_session_type") or "").strip().lower()
    if not letter or letter == "rest":
        return dashboard
    out = dict(dashboard)
    out["workout_store"] = {**store, "next_session_type": letter}
    return out
WORKSPACE = ROOT.parent
sys.path.insert(0, str(ROOT))
if str(WORKSPACE) not in sys.path:
    sys.path.insert(0, str(WORKSPACE))


def _load_env_file(path: Path) -> None:
    """Load KEY=VALUE or export KEY=VALUE lines into os.environ (does not override existing)."""
    if not path.is_file():
        return
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, _, val = line.partition("=")
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        # Expand $HOME / ~
        val = os.path.expanduser(val.replace("$HOME", os.path.expanduser("~")))
        if key and key not in os.environ:
            # Skip unfilled placeholders
            if val.startswith("PASTE_YOUR_") or val == "":
                continue
            os.environ[key] = val


def _bootstrap_env() -> None:
    """Load secrets from well-known paths so double-click / bare python3 server.py works."""
    candidates = [
        Path.home() / ".config" / "resistance-dashboard" / "env",
        ROOT / ".env",
    ]
    for p in candidates:
        _load_env_file(p)


_bootstrap_env()

from rt_dashboard.analytics import dashboard_payload  # noqa: E402
from rt_dashboard.background_refresh import (  # noqa: E402
    maybe_schedule_background_refresh,
    register_after_health_refresh,
    schedule_incremental_warm,
    start_warm_loop,
    warm_interval_sec,
)
from rt_dashboard.dashboard_cache import (  # noqa: E402
    cache_status,
    health_cache_is_fresh,
    is_fresh,
    load_github_sessions_cache,
    load_health_cache,
    merge_health_snapshots,
    save_github_sessions_cache,
    save_health_cache,
    ttl_sec,
)
from rt_dashboard.coach import build_coach_payload  # noqa: E402
from rt_dashboard.phase_barometer import (  # noqa: E402
    attach_phase_barometer,
    dismiss_banner,
)
from rt_dashboard.hsa import attach_hsa  # noqa: E402
from rt_dashboard.hsa_store import (  # noqa: E402
    apply_csv,
    apply_settings,
    delete_entry,
    load_hsa,
    save_hsa,
    upsert_entry,
)
from rt_dashboard.coach_actions import format_action_reply, try_parse_coach_action  # noqa: E402
from rt_dashboard.agent_today import export_agent_today  # noqa: E402
from rt_dashboard.agent_read import SECTIONS as AGENT_READ_SECTIONS  # noqa: E402
from rt_dashboard.day_constraints import (  # noqa: E402
    export_day_constraints_from_dashboard,
)
from rt_dashboard.service_auth import (  # noqa: E402
    account_hint_mismatch,
    agent_read_health_fields,
    inventory_agent_denied,
    inventory_agent_principal,
    inventory_session_uid,
    agent_today_principal,
    service_auth_denied,
    service_auth_ok as _service_auth_ok,
    service_token_from_headers as _service_token_from_headers,
    trends_export_gate,
)
from rt_dashboard.pr_detect import apply_auto_prs  # noqa: E402
from rt_dashboard.workout_log import (  # noqa: E402
    finalize_logged_session,
    find_same_day_session,
    merge_log_with_history,
    parse_log_body,
    plan_session_date_move,
)
from rt_dashboard.timeutil import local_now, local_today_iso, local_tz_name  # noqa: E402
from rt_dashboard.github_client import GitHubError, GitHubLiftClient  # noqa: E402
from rt_dashboard.google_auth import (  # noqa: E402
    auth_flow_status as google_auth_status,
    start_auth_flow as start_google_auth_flow,
)
from rt_dashboard.google_health import GoogleHealthClient  # noqa: E402
from rt_dashboard.health_metrics_store import resolve_health_snapshot  # noqa: E402
from rt_dashboard.hidrate_client import (  # noqa: E402
    hidrate_bundle_for_build,
    hidrate_credentials_present,
    overlay_hidrate_hydration,
)
from rt_dashboard.models import HealthSnapshot, Session  # noqa: E402
from rt_dashboard.labs_parse import LabParseError, MAX_PDF_BYTES, parse_lab_pdf  # noqa: E402
from rt_dashboard.labs_store import delete_panel, load_labs, save_panel  # noqa: E402
from rt_dashboard.nutrition_planner import (  # noqa: E402
    add_ingredient,
    food_logs_for_day,
    generate_meal_plan,
    remove_ingredient,
    set_stock,
    stock_from_write_payload,
    suggest_inventory_removals,
    suggest_inventory_staples,
    today_consumed_from_nutrition,
    update_ingredient,
    update_targets,
)
from rt_dashboard.inventory_store import (  # noqa: E402
    inventory_principal_uid,
    inventory_source_fields,
    load_preview_inventory,
    persist_inventory,
)
from rt_dashboard.nutrition_store import (  # noqa: E402
    applied_targets_write,
    load_inventory_and_targets,
    load_preview_targets,
    targets_source_fields,
)
from rt_dashboard.nutrition_targets import (  # noqa: E402
    merge_recommended_into_applied,
    preserve_applied_kcal_macros,
)
from rt_dashboard.grok_ask import (  # noqa: E402
    GrokAskError,
    ask_about_dashboard,
    auth_status as grok_auth_status,
)
from rt_dashboard.recovery import compute_recovery_status  # noqa: E402
from rt_dashboard.session_merge import merge_sessions  # noqa: E402
from rt_dashboard.equipment_store import (  # noqa: E402
    add_equipment_item,
    load_preview_equipment,
    remove_equipment_item,
    save_preview_equipment,
    update_equipment_item,
)
from rt_dashboard.workout_planner import (  # noqa: E402
    generate_workout_plan,
    update_goals,
)
from rt_dashboard.custom_movements import (  # noqa: E402
    add_library_movement,
    load_custom_movements,
    merge_custom_universe,
)
from rt_dashboard.library_groom import (  # noqa: E402
    suggest_library_additions,
    suggest_library_removals,
)
from rt_dashboard.library_store import (  # noqa: E402
    apply_library_overlay,
    load_library_overlay,
    save_library_overlay,
    set_library_available,
)
from rt_dashboard.workout_store import (  # noqa: E402
    apply_goals_volume_caps,
    load_catalog_and_goals,
    write_goals,
)
from rt_dashboard.workout_repo import (  # noqa: E402
    get_repo as get_workout_repo,
    use_sqlite as workout_use_sqlite,
)
from rt_dashboard.user_store import UserStore  # noqa: E402
from rt_dashboard.auth_login import (  # noqa: E402
    build_login_url,
    complete_login,
    public_base_url,
    redirect_uri as auth_redirect_uri,
)
from rt_dashboard import crypto_box as _crypto_box  # noqa: E402

SESSION_COOKIE = "fitdash_session"
AUTH_PUBLIC_PATHS = {
    "/api/healthz",
    "/api/health",
    "/api/auth/status",
    "/api/auth/google/start",
    "/api/auth/google/callback",
    "/api/auth/logout",
}


def _auth_required() -> bool:
    """When true (default), personal APIs need a signed-in session."""
    return (os.environ.get("FITDASH_REQUIRE_AUTH") or "1").strip().lower() not in (
        "0",
        "false",
        "no",
        "off",
    )


def _agent_read_denied(headers) -> dict:
    """401 body after ``agent_today_principal`` already returned deny.

    Does not decide which tokens are accepted. Copies ``agent_read_gate``'s
    own reason (missing / invalid / unconfigured) so callers see that text
    instead of the generic service-token sentence.
    """
    from rt_dashboard.agent_read import agent_read_gate

    denied = agent_read_gate(headers)
    if isinstance(denied, dict):
        return denied
    return service_auth_denied("agents")


def _resolve_warm_user_and_token(
    user_id: Optional[str] = None,
) -> Tuple[Optional[str], str]:
    """Health user + refresh token for the incremental warmer.

    Prefer the explicit session user, then the most recently logged-in user
    who has a sealed token, then ``GOOGLE_REFRESH_TOKEN`` from env.
    """
    store = UserStore()
    uid = (user_id or "").strip() or None
    token = ""
    if uid:
        token = store.get_health_refresh_token(uid) or ""
    if not token:
        users = store.list_users_with_health_token()
        if users:
            uid = users[0]["id"]
            token = store.get_health_refresh_token(uid) or ""
    if not token:
        token = (os.environ.get("GOOGLE_REFRESH_TOKEN") or "").strip()
    return uid, token


def _parse_cookie_header(header: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for part in (header or "").split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        k, _, v = part.partition("=")
        out[k.strip()] = v.strip()
    return out


def _session_user_from_headers(headers) -> Optional[Dict[str, Any]]:
    cookies = _parse_cookie_header(headers.get("Cookie") or "")
    sid = cookies.get(SESSION_COOKIE) or ""
    if not sid:
        return None
    return UserStore().resolve_session(sid)

STATIC_DIR = ROOT / "static"
DEFAULT_PORT = int(os.environ.get("PORT", "8787"))
DEFAULT_BACKEND_CONFIG = ROOT / "backend.json"
_BACKEND_URL: Optional[str] = None
_BACKEND_LABEL: str = ""
_FRONTEND: str = ""

try:
    from remote_backend import add_backend_args, resolve_backend, try_proxy_api
except ImportError:  # pragma: no cover — monorepo root must be on path
    add_backend_args = None  # type: ignore
    resolve_backend = None  # type: ignore
    try_proxy_api = None  # type: ignore


def _default_local_workspace() -> str:
    # personal-workspace parent of resistance-dashboard
    candidate = ROOT.parent
    if (candidate / "fitness" / "workouts").is_dir():
        return str(candidate)
    return os.environ.get("LOCAL_WORKSPACE_DIR", "")


def build_github_client(*, for_write: bool = False) -> GitHubLiftClient:
    local = os.environ.get("LOCAL_WORKSPACE_DIR") or _default_local_workspace()
    prefer_local = os.environ.get("GITHUB_PREFER_LOCAL", "").lower() in ("1", "true", "yes")
    token = os.environ.get("GITHUB_TOKEN", "")
    # Writes without a token use the local workspace clone.
    if for_write and not token and local and not prefer_local:
        prefer_local = True
    return GitHubLiftClient(
        local_fallback_dir=local,
        prefer_local=prefer_local,
        token=token,
    )


def _call_with_timeout(
    fn: Callable[[], T],
    timeout_sec: float,
    label: str,
) -> Tuple[Optional[T], Optional[str]]:
    """Run fn in a worker thread; return (result, error). Never hangs past timeout.

    Important: do not use ``with ThreadPoolExecutor`` here — on timeout its
    ``shutdown(wait=True)`` would block until the hung worker finishes.
    """
    pool = ThreadPoolExecutor(max_workers=1)
    try:
        fut = pool.submit(fn)
        try:
            return fut.result(timeout=timeout_sec), None
        except FuturesTimeout:
            return None, f"{label}: timed out after {timeout_sec:.0f}s"
        except Exception as e:  # noqa: BLE001
            return None, f"{label}: {e}"
    finally:
        # Python 3.9+ supports cancel_futures; ignore if not available.
        try:
            pool.shutdown(wait=False, cancel_futures=True)
        except TypeError:
            pool.shutdown(wait=False)


def pull_merged_sessions(
    user_id: Optional[str] = None,
) -> Tuple[List[Any], str, Optional[str], GitHubLiftClient]:
    """
    Load lift sessions for one user (when auth on) or legacy default.

    Phase 1a/1b: **SQLite** is the primary store. With auth required, never
    returns another user's rows. GitHub remote merge when
    ``FITDASH_USE_SQLITE=0`` (legacy).
    """
    local_dir = os.environ.get("LOCAL_WORKSPACE_DIR") or _default_local_workspace()
    force_local = os.environ.get("GITHUB_PREFER_LOCAL", "").lower() in ("1", "true", "yes")
    token = os.environ.get("GITHUB_TOKEN", "")
    remote_timeout = float(os.environ.get("GITHUB_PULL_TIMEOUT_SEC", "18"))
    errors: List[str] = []
    remote_sessions: List[Session] = []
    local_sessions: List[Session] = []
    source_parts: List[str] = []
    uid = (user_id or "").strip() or None

    if workout_use_sqlite():
        try:
            repo = get_workout_repo(user_id=uid) if uid else get_workout_repo()
            # Empty user (or legacy default): one-time seed from workspace markdown
            if local_dir and repo.count() == 0:
                seed = repo.ensure_seeded_from_workspace(local_dir)
                if seed.get("seeded"):
                    source_parts.append("sqlite_seed")
                elif uid:
                    source_parts.append("sqlite_empty")
            local_sessions = repo.list_sessions()
            source_parts.append("sqlite")
        except Exception as e:  # noqa: BLE001
            errors.append(f"sqlite_pull: {e}")
            if (
                not _auth_required()
                and local_dir
                and (Path(local_dir) / "fitness" / "workouts").is_dir()
            ):
                try:
                    local_client = GitHubLiftClient(
                        prefer_local=True,
                        local_fallback_dir=local_dir,
                        token=token,
                    )
                    local_sessions = local_client.pull_sessions()
                    source_parts.append("local_fallback")
                except Exception as e2:  # noqa: BLE001
                    errors.append(f"local_pull: {e2}")
        sessions = local_sessions
        source = "+".join(source_parts) if source_parts else "sqlite"
        error = "; ".join(errors) if errors else None
        meta_client = build_github_client(for_write=False)
        return sessions, source, error, meta_client

    # --- Legacy: markdown local + optional GitHub merge ---
    if local_dir and (Path(local_dir) / "fitness" / "workouts").is_dir():
        try:
            local_client = GitHubLiftClient(
                prefer_local=True,
                local_fallback_dir=local_dir,
                token=token,
            )
            local_sessions = local_client.pull_sessions()
            source_parts.append("local")
        except Exception as e:  # noqa: BLE001
            errors.append(f"local_pull: {e}")

    if force_local:
        source_parts.append("local_only_mode")
    else:
        def _remote_pull() -> List[Session]:
            remote = GitHubLiftClient(
                prefer_local=False,
                token=token,
                local_fallback_dir="",
            )
            return remote.pull_sessions()

        remote_sessions_or_none, remote_err = _call_with_timeout(
            _remote_pull, remote_timeout, "github_pull"
        )
        if remote_err:
            errors.append(remote_err)
        elif remote_sessions_or_none is not None:
            remote_sessions = remote_sessions_or_none
            source_parts.append("github")

    sessions = merge_sessions(local_sessions, remote_sessions, prefer_first=True)
    source = "+".join(source_parts) if source_parts else "none"
    error = "; ".join(errors) if errors else None
    meta_client = build_github_client(for_write=False)
    return sessions, source, error, meta_client


# --- Built-payload memo ----------------------------------------------------
# Serving mode keeps each user's last build. A fresh hit is returned
# immediately. When the TTL expires or health.json changes, requests still
# return that body and one background rebuild runs (the warm loop starts the
# same rebuild after it refreshes health). A request blocks only when there
# is no body yet, or a write has invalidated it (read-your-writes).
# Disabled unless the server is running (tests and scripts build fresh).
import copy as _copy  # noqa: E402
import threading as _threading  # noqa: E402

_log = logging.getLogger("resistance-dashboard.payload")

_PAYLOAD_MEMO_ENABLED = False
_PAYLOAD_MEMO: Dict[str, Tuple[float, Optional[float], int, Dict[str, Any]]] = {}
_PAYLOAD_MEMO_LOCK = _threading.Lock()
_PAYLOAD_BUILD_LOCKS: Dict[str, Any] = {}
_PAYLOAD_REBUILDING: set = set()
# Latest daily-tasks board patched into the memo, with the monotonic time
# it landed. A rebuild that started before the patch reapplies it so the
# background build cannot drop the quest write.
_DAILY_PATCH: Dict[str, Tuple[float, Dict[str, Any]]] = {}
# Bumped by every invalidation (any POST). A build that started before a
# write must not be stored or served afterwards: it may predate that write.
_PAYLOAD_WRITE_GEN = 0

# /api/agent/today. 45s sits in the 30–60s window. Off unless serving, so
# unit tests that hit the route twice still see each export.
_TODAY_CACHE: Dict[Tuple[Any, ...], Tuple[float, int, Dict[str, Any]]] = {}
_TODAY_LOCK = _threading.Lock()
_TODAY_GEN = 0


def payload_memo_ttl_sec() -> float:
    try:
        return max(0.0, float(os.environ.get("FITDASH_PAYLOAD_TTL_SEC", "45")))
    except ValueError:
        return 45.0


def agent_today_cache_ttl_sec() -> float:
    """Seconds to reuse a /api/agent/today body.

    ``FITDASH_TODAY_TTL_SEC`` wins (default 300, matching the payload-memo
    window the Pi runs). ``FITDASH_TODAY_CACHE_SEC`` is the older name.
    ``0`` disables the cache.
    """
    raw = os.environ.get("FITDASH_TODAY_TTL_SEC")
    if raw is None:
        raw = os.environ.get("FITDASH_TODAY_CACHE_SEC", "300")
    try:
        value = float(raw)
    except ValueError:
        return 300.0
    if value <= 0:
        return 0.0
    return value


def build_parallel_enabled() -> bool:
    """Fan out independent cold-build sections.

    Explicit FITDASH_BUILD_PARALLEL wins. Otherwise parallel only while the
    serving memo is on, so the test suite keeps a single-threaded build.
    """
    raw = (os.environ.get("FITDASH_BUILD_PARALLEL") or "").strip().lower()
    if raw in ("0", "false", "no", "off"):
        return False
    if raw in ("1", "true", "yes", "on"):
        return True
    return bool(_PAYLOAD_MEMO_ENABLED)


def _health_cache_mtime() -> Optional[float]:
    from rt_dashboard.dashboard_cache import cache_dir

    try:
        return (cache_dir() / "health.json").stat().st_mtime
    except OSError:
        return None


def _payload_key(user_id: Optional[str]) -> str:
    return (user_id or "").strip() or "__default__"


def _user_for_payload_key(key: str) -> Optional[str]:
    return None if key == "__default__" else key


def invalidate_agent_today_cache() -> None:
    global _TODAY_GEN
    with _TODAY_LOCK:
        _TODAY_GEN += 1
        _TODAY_CACHE.clear()


def _apply_daily_tasks(data: Dict[str, Any], daily_tasks: Dict[str, Any]) -> None:
    data["daily_tasks"] = daily_tasks
    coach = data.get("coach")
    if isinstance(coach, dict) and isinstance(coach.get("today"), dict):
        coach["today"]["daily_tasks"] = daily_tasks


def today_refresh_wait_sec() -> float:
    """Warm again before the today cache can expire under a user request."""
    ttl = agent_today_cache_ttl_sec()
    if ttl <= 0:
        return warm_interval_sec()
    return max(15.0, ttl * 0.75)


_TODAY_WARM_ARMED = False
_TODAY_REWARM_LOCK = _threading.Lock()
_TODAY_REWARM_SCHEDULED = False


def warm_agent_today() -> None:
    """Build /today for the house user so the next request is a cache hit.

    Both the agent-token (read-only) and the service path are warmed.
    The cache itself only stores while the server memo is on.
    """
    if not _PAYLOAD_MEMO_ENABLED or agent_today_cache_ttl_sec() <= 0:
        return
    from rt_dashboard.agent_read import agent_targets_uid

    uid = agent_targets_uid() or None
    for read_only in (True, False):
        try:
            load_agent_today_response(uid, query="", read_only=read_only)
        except Exception as e:  # noqa: BLE001
            _log.warning("today warm failed: %s", e)


def _schedule_today_rewarm() -> None:
    """After a write clears the cache, rebuild it off the request thread."""
    global _TODAY_REWARM_SCHEDULED
    if not _TODAY_WARM_ARMED or agent_today_cache_ttl_sec() <= 0:
        return
    with _TODAY_REWARM_LOCK:
        if _TODAY_REWARM_SCHEDULED:
            return
        _TODAY_REWARM_SCHEDULED = True

    def _fire() -> None:
        global _TODAY_REWARM_SCHEDULED
        with _TODAY_REWARM_LOCK:
            _TODAY_REWARM_SCHEDULED = False
        try:
            warm_agent_today()
        except Exception as e:  # noqa: BLE001
            _log.warning("today rewarm failed: %s", e)

    timer = _threading.Timer(0.01, _fire)
    timer.daemon = True
    timer.start()


def invalidate_dashboard_memo() -> None:
    global _PAYLOAD_WRITE_GEN
    with _PAYLOAD_MEMO_LOCK:
        _PAYLOAD_WRITE_GEN += 1
        _PAYLOAD_MEMO.clear()
        _DAILY_PATCH.clear()
    invalidate_agent_today_cache()
    _schedule_today_rewarm()


def _hit_fresh(hit: Tuple[Any, ...], ttl: float) -> bool:
    built_at, mtime, _gen, _data = hit
    if time.time() - built_at >= ttl:
        return False
    return mtime == _health_cache_mtime()


def drain_payload_rebuilds(timeout: float = 2.0) -> None:
    """Wait until background payload rebuilds finish. Tests call this."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        with _PAYLOAD_MEMO_LOCK:
            busy = bool(_PAYLOAD_REBUILDING)
        if not busy:
            return
        time.sleep(0.01)


def _refresh_dashboard_quests(data: dict) -> None:
    """Point daily-quest leaves at the workout the dashboard is serving.

    ``build_dashboard_data`` previews quests from the local planner. The
    dashboard then overlays the saved or shown plan. Without this refresh
    the quest can name a lift the session plan does not.
    """
    from rt_dashboard.daily_plan_tasks import plan_preview, quest_gt_sync_enabled

    today_board = ((data.get("coach") or {}).get("today")) or {}
    day = today_board.get("date") or ((data.get("meta") or {}).get("local_today"))
    daily = plan_preview(today_board, day=str(day or "")[:10] or None)
    daily["needs_sync"] = quest_gt_sync_enabled()
    _apply_daily_tasks(data, daily)


def _overlay_agent_workout(
    data, uid, *, headers=None, query="", read_only=False, pin=None
):
    """Today's workout plan exactly as GET /api/agent/today serves it.

    /api/daily-tasks and /api/dashboard use the same call so quest lifts,
    the Today list and plan_exercises are one list (#1304, #1430); the local
    planner's coach.today.workout is replaced. ``pin`` (default: not
    ``read_only``) saves a shown local list as the day's row so it stays
    fixed after the first logged set. The agent-token principal never pins.
    """
    from rt_dashboard.agent_plan import (
        house_plan_user_id,
        logged_day_fallback_plan,
        overlay_workout_on_payload,
        payload_plan_day,
        pin_shown_plan,
        prefer_rendered_session,
        stamp_and_fill_workout,
    )
    from rt_dashboard.timeutil import local_today_iso
    from rt_dashboard.workout_plan_store import (
        flatten_plan_exercises,
        load_raw_workout_plan,
    )

    if pin is None:
        pin = not read_only
    plan_uid = str(uid or house_plan_user_id())
    day = payload_plan_day(data) or local_today_iso()
    meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
    civil_today = str(meta.get("local_today") or "")[:10]
    store = (
        data.get("workout_store")
        if isinstance(data.get("workout_store"), dict)
        else {}
    )
    rendered = store.get("plan") if isinstance(store.get("plan"), dict) else None
    goals = store.get("goals")
    if not isinstance(goals, dict):
        goals = (
            data.get("goals")
            if isinstance(data.get("goals"), dict)
            else None
        )
    sessions = data.get("sessions") or []
    expected_raw = None
    snapshot_ok = True
    if pin:
        try:
            expected_raw = load_raw_workout_plan(plan_uid, day)
        except Exception:  # noqa: BLE001
            snapshot_ok = False
    filled = stamp_and_fill_workout(
        plan_uid,
        day=day,
        sessions=sessions,
        goals=goals,
        recovery=data.get("recovery")
        if isinstance(data.get("recovery"), dict)
        else {},
        headers=headers,
        query=query,
        read_only=read_only,
    )
    saved = filled
    # Local plan for today's letter, and only before a set is logged.
    filled = prefer_rendered_session(
        rendered,
        filled,
        today=day,
        civil_today=civil_today,
        sessions=sessions,
    )
    if not flatten_plan_exercises(
        (filled or {}).get("exercises") if isinstance(filled, dict) else None
    ):
        fallback = logged_day_fallback_plan(
            plan_uid,
            day,
            rendered=rendered,
            sessions=sessions,
            base=filled if isinstance(filled, dict) else None,
        )
        if fallback is not None:
            filled = fallback
    if pin and snapshot_ok:
        # #1430, #1432: the shown local list becomes the saved row via a
        # conditional write + fresh session check so concurrent reads or a
        # newly logged set cannot be overwritten.
        pin_shown_plan(
            plan_uid,
            day,
            filled,
            saved,
            sessions=sessions,
            expected_raw=expected_raw,
            repo_user_id=uid,
        )
    data = overlay_workout_on_payload(data, filled)
    return data


def _fallback_logged_day_overlay(data, uid):
    """Apply the read-only logged-day fallback when dashboard overlay raises (#1432)."""
    if not isinstance(data, dict):
        return data
    from rt_dashboard.agent_plan import (
        house_plan_user_id,
        logged_day_fallback_plan,
        overlay_workout_on_payload,
        payload_plan_day,
    )
    from rt_dashboard.timeutil import local_today_iso

    plan_uid = str(uid or house_plan_user_id())
    day = payload_plan_day(data) or local_today_iso()
    store = (
        data.get("workout_store")
        if isinstance(data.get("workout_store"), dict)
        else {}
    )
    rendered = store.get("plan") if isinstance(store.get("plan"), dict) else None
    fallback = logged_day_fallback_plan(
        plan_uid,
        day,
        rendered=rendered,
        sessions=data.get("sessions") or [],
    )
    if fallback is None:
        return data
    return overlay_workout_on_payload(data, fallback)


def _rebuild_payload_blocking(
    key: str,
    user_id: Optional[str],
    *,
    force_refresh: bool,
) -> Dict[str, Any]:
    """Build under the per-key lock. Concurrent callers share one build."""
    with _PAYLOAD_MEMO_LOCK:
        build_lock = _PAYLOAD_BUILD_LOCKS.setdefault(key, _threading.Lock())
    with build_lock:
        ttl = payload_memo_ttl_sec()
        if not force_refresh:
            with _PAYLOAD_MEMO_LOCK:
                hit = _PAYLOAD_MEMO.get(key)
                gen_now = _PAYLOAD_WRITE_GEN
            if hit is not None and hit[2] == gen_now and _hit_fresh(hit, ttl):
                return _copy.deepcopy(hit[3])
        with _PAYLOAD_MEMO_LOCK:
            gen_start = _PAYLOAD_WRITE_GEN
        started_at = time.monotonic()
        data = build_dashboard_data(force_refresh=force_refresh, user_id=user_id)
        with _PAYLOAD_MEMO_LOCK:
            # Store only if no write landed while we were building.
            if _PAYLOAD_WRITE_GEN == gen_start:
                patched = _DAILY_PATCH.get(key)
                if (
                    patched is not None
                    and patched[0] >= started_at
                    and isinstance(data, dict)
                ):
                    _apply_daily_tasks(data, patched[1])
                _PAYLOAD_MEMO[key] = (
                    time.time(),
                    _health_cache_mtime(),
                    gen_start,
                    data,
                )
        return _copy.deepcopy(data)


def _schedule_payload_rebuild(key: str, user_id: Optional[str]) -> None:
    """Single-flight background rebuild. Callers do not wait."""
    with _PAYLOAD_MEMO_LOCK:
        if key in _PAYLOAD_REBUILDING:
            return
        _PAYLOAD_REBUILDING.add(key)

    def run() -> None:
        try:
            _rebuild_payload_blocking(key, user_id, force_refresh=False)
        except Exception as e:  # noqa: BLE001
            _log.warning("payload rebuild failed: %s", type(e).__name__)
        finally:
            with _PAYLOAD_MEMO_LOCK:
                _PAYLOAD_REBUILDING.discard(key)

    _threading.Thread(target=run, name="fitdash-payload-rebuild", daemon=True).start()


def refresh_memoized_payloads() -> None:
    """Warm-loop hook: rebuild cached payloads after health.json is refreshed."""
    if not _PAYLOAD_MEMO_ENABLED:
        return
    with _PAYLOAD_MEMO_LOCK:
        keys = list(_PAYLOAD_MEMO.keys())
    if not keys:
        keys = ["__default__"]
    for key in keys:
        _schedule_payload_rebuild(key, _user_for_payload_key(key))


def load_dashboard_data(
    *,
    force_refresh: bool = False,
    user_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Memoized front for ``build_dashboard_data``.

    Fresh hits return immediately. A stale hit (TTL or health.json mtime)
    also returns immediately while one rebuild runs in the background.
    The caller blocks only when nothing is cached, the cache was invalidated
    by a write, or ``force_refresh`` is set.
    """
    ttl = payload_memo_ttl_sec()
    if not _PAYLOAD_MEMO_ENABLED or ttl <= 0:
        return build_dashboard_data(force_refresh=force_refresh, user_id=user_id)
    key = _payload_key(user_id)
    if force_refresh:
        return _rebuild_payload_blocking(key, user_id, force_refresh=True)
    with _PAYLOAD_MEMO_LOCK:
        hit = _PAYLOAD_MEMO.get(key)
        gen_now = _PAYLOAD_WRITE_GEN
    if hit is None or hit[2] != gen_now:
        return _rebuild_payload_blocking(key, user_id, force_refresh=False)
    if _hit_fresh(hit, ttl):
        return _copy.deepcopy(hit[3])
    _schedule_payload_rebuild(key, user_id)
    return _copy.deepcopy(hit[3])


def patch_daily_tasks_memo(user_id: Optional[str], daily_tasks: Any) -> None:
    """Replace only ``daily_tasks`` on the cached payload.

    GET /api/daily-tasks used to drop the whole memo, so a page load paid
    for two builds. The rest of the body stays; the next read sees this
    quest board without a rebuild.
    """
    if not _PAYLOAD_MEMO_ENABLED or not isinstance(daily_tasks, dict):
        return
    key = _payload_key(user_id)
    stored = _copy.deepcopy(daily_tasks)
    with _PAYLOAD_MEMO_LOCK:
        _DAILY_PATCH[key] = (time.monotonic(), stored)
        hit = _PAYLOAD_MEMO.get(key)
        if hit is None:
            return
        built_at, mtime, gen, data = hit
        if not isinstance(data, dict):
            return
        _apply_daily_tasks(data, stored)
        _PAYLOAD_MEMO[key] = (built_at, mtime, gen, data)


def load_agent_today_response(
    user_id: Optional[str],
    *,
    headers=None,
    query: str = "",
    read_only: bool = False,
) -> Dict[str, Any]:
    """GET /api/agent/today body, cached while the server is serving.

    A write that invalidates the dashboard memo also drops this cache, so
    the next read is computed again.
    """
    ttl = agent_today_cache_ttl_sec()
    use_cache = bool(_PAYLOAD_MEMO_ENABLED and ttl > 0)
    key = (str(user_id or ""), str(query or ""), bool(read_only))
    now = time.monotonic()
    if use_cache:
        with _TODAY_LOCK:
            hit = _TODAY_CACHE.get(key)
            gen_now = _TODAY_GEN
        if hit is not None and hit[1] == gen_now and now - hit[0] < ttl:
            return _copy.deepcopy(hit[2])
    else:
        gen_now = 0
    data = load_dashboard_data(force_refresh=False, user_id=user_id)
    data = _overlay_agent_workout(
        data,
        user_id,
        headers=headers,
        query=query,
        read_only=read_only,
    )
    body = export_agent_today(data)
    if use_cache:
        with _TODAY_LOCK:
            if _TODAY_GEN == gen_now:
                _TODAY_CACHE[key] = (time.monotonic(), gen_now, body)
    return _copy.deepcopy(body)


_SECRET_RE = re.compile(
    r"(?i)bearer\s+\S+"
    r"|github_pat_[A-Za-z0-9_]+"
    r"|ghp_[A-Za-z0-9]+"
    r"|gho_[A-Za-z0-9]+"
    r"|x-access-token:\S+"
    r"|(token|secret|password|api[_-]?key)=[^\s&]+"
)


def _redact_secrets(text: str) -> str:
    """Drop credential-shaped text before it reaches the service journal."""
    return _SECRET_RE.sub("[redacted]", str(text or ""))


def log_workout_plan_failure(exc: BaseException) -> None:
    """Traceback to the service log. The client only gets a short error string."""
    import traceback

    raw = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    logging.getLogger("fitdash.workout_plan").error(
        "workout_plan failed\n%s", _redact_secrets(raw)
    )


def _section_workout_store(
    *,
    nut_client,
    uid,
    sleep_battery,
    now,
    tz_name,
    local_today,
    sessions,
    recovery,
    had_real_sleep,
    health,
):
    """Workout catalog + plan. Returns ``(store, error)``. Does not touch the payload."""
    catalog: Dict[str, Any] = {"exercises": []}
    equipment: Dict[str, Any] = {"items": []}
    goals: Dict[str, Any] = {}
    sources: Dict[str, Any] = {}
    try:
        wo = load_catalog_and_goals(nut_client)
        equipment, equipment_src = load_preview_equipment(str(uid or ""))
        custom, custom_src = load_custom_movements(str(uid or ""))
        overlay, library_src = load_library_overlay(str(uid or ""))
        catalog = merge_custom_universe(wo["catalog"], custom)
        catalog = apply_library_overlay(catalog, overlay)
        catalog = apply_goals_volume_caps(catalog, wo["goals"])
        goals = dict(wo["goals"]) if isinstance(wo.get("goals"), dict) else {}
        sources = {
            **(wo.get("sources") or {}),
            "custom": custom_src,
            "equipment": equipment_src,
            "library": library_src,
        }
        from rt_dashboard.training_day import last_wake_from, training_day_iso

        last_wake = last_wake_from(sleep_battery=sleep_battery)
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

        training_objective = cached_training_objective(
            local_today
        ) or cached_training_objective(train_day)
        workout_plan = generate_workout_plan(
            catalog,
            wo["goals"],
            sessions,
            recovery_label=(recovery.label if recovery else None),
            recovery_score=(recovery.score if recovery else None),
            # Sparse Health (no real sleep) → do not auto-rest on debt-filled score
            recovery_sparse=not had_real_sleep,
            recovery_rhr_under=bool(
                (recovery.inputs or {}).get("rhr_under_recovered")
            )
            if recovery
            else False,
            as_of=local_today,
            equipment=equipment,
            train_parent_completed=train_parent_done,
            last_wake_at=last_wake,
            now=now,
            weighins=list(health.weight or []),
            training_objective=training_objective,
            user_id=str(uid or "") or None,
        )
        # Effective goals include autonomous focus_muscles from plan gen
        effective_goals = dict(wo["goals"] or {})
        if isinstance(workout_plan.get("goals"), dict):
            effective_goals = {
                **effective_goals,
                **{
                    k: v
                    for k, v in workout_plan["goals"].items()
                    if not str(k).startswith("_")
                },
            }
        from rt_dashboard.priority_ramp import present_served_workout

        workout_plan = present_served_workout(
            workout_plan,
            goals=effective_goals,
            sessions=sessions,
            as_of=local_today,
            recovery=recovery,
        ) or workout_plan
        store = {
            "catalog": catalog,
            "equipment": equipment,
            "goals": effective_goals,
            "library_suggestions": suggest_library_additions(
                catalog, equipment, sessions
            ),
            "library_removals": suggest_library_removals(
                catalog, equipment, sessions
            ),
            "sources": {
                **wo["sources"],
                "custom": custom_src,
                "equipment": equipment_src,
                "library": library_src,
            },
            "plan": workout_plan,
        }
        from rt_dashboard.muscle_suggestions import install_suggestions

        install_suggestions(
            store,
            sessions,
            user_id=str(uid or ""),
            as_of=local_today,
            recovery_score=(recovery.score if recovery else None),
            recovery_sparse=not had_real_sleep,
            rhr_under=bool((recovery.inputs or {}).get("rhr_under_recovered"))
            if recovery
            else False,
            weighins=list(health.weight or []),
        )
        return store, None
    except Exception as e:  # noqa: BLE001
        # The journal gets the traceback. The Today banner gets the short line.
        # Keep the catalog that already loaded: an empty catalog paints every
        # muscle "no programmed lift" while logged sets still have numbers.
        log_workout_plan_failure(e)
        workout_plan = {"message": f"Workout plan failed: {e}", "exercises": []}
        return (
            {
                "catalog": catalog if isinstance(catalog, dict) else {"exercises": []},
                "equipment": equipment if isinstance(equipment, dict) else {"items": []},
                "goals": goals if isinstance(goals, dict) else {},
                "sources": sources if isinstance(sources, dict) else {},
                "plan": workout_plan,
            },
            f"workout_plan: {e}",
        )


def _spawn_section(fn):
    """Run ``fn`` on a daemon thread with this build's context and Turso keepalive.

    The thread is joined by ``_join_section``. Daemon so a failed build cannot
    pin the process on a worker.
    """
    from rt_dashboard.turso_http import keepalive_scope

    ctx = contextvars.copy_context()
    box: Dict[str, Any] = {}

    def run() -> None:
        def _call() -> None:
            with keepalive_scope():
                try:
                    box["value"] = fn()
                except Exception as exc:  # noqa: BLE001
                    box["error"] = exc

        ctx.run(_call)

    thread = _threading.Thread(target=run, name="fitdash-section", daemon=True)
    thread.start()
    box["thread"] = thread
    return box


def _join_section(box: Dict[str, Any]) -> Any:
    if not box.get("joined"):
        box["thread"].join()
        box["joined"] = True
    if "error" in box:
        raise box["error"]
    return box.get("value")


def build_dashboard_data(
    *,
    force_refresh: bool = False,
    user_id: Optional[str] = None,
) -> Dict[str, Any]:
    from rt_dashboard.coaching_targets import coaching_settings_scope
    from rt_dashboard.nutrition_day import nutrition_build_scope
    from rt_dashboard.turso_http import keepalive_scope

    with nutrition_build_scope(), keepalive_scope(), coaching_settings_scope():
        return _build_dashboard_data(force_refresh=force_refresh, user_id=user_id)


def _build_dashboard_data(
    *,
    force_refresh: bool = False,
    user_id: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Build dashboard payload for one authenticated user (or legacy default).

    Personal data is only loaded for the given user_id. Google Health uses
    that user's encrypted refresh token when present.
    """
    t0 = datetime.utcnow()
    local_dir = os.environ.get("LOCAL_WORKSPACE_DIR") or _default_local_workspace()
    remote_timeout = float(os.environ.get("GITHUB_PULL_TIMEOUT_SEC", "12"))
    # Full Health pull (parallel streams) typically finishes in ~10–25s; keep headroom.
    health_timeout = float(os.environ.get("HEALTH_PULL_TIMEOUT_SEC", "60"))
    force_local = os.environ.get("GITHUB_PREFER_LOCAL", "").lower() in ("1", "true", "yes")
    token = os.environ.get("GITHUB_TOKEN", "")
    cache_ttl = ttl_sec()
    tz_name = local_tz_name()
    now = local_now(tz_name)
    local_today = local_today_iso(tz_name, now=now)
    uid = (user_id or "").strip() or None
    try:
        from rt_dashboard.coaching_targets import load_overrides, settings_scope_active

        if settings_scope_active():
            # One coaching_target_settings read for every later caller.
            load_overrides(str(uid or ""))
            load_overrides("")
    except Exception:  # noqa: BLE001
        pass
    try:
        incremental_days = max(3, int(os.environ.get("HEALTH_INCREMENTAL_DAYS", "14")))
    except ValueError:
        incremental_days = 14

    # Per-user Health token (encrypted at rest) for this request only
    prev_rt = os.environ.get("GOOGLE_REFRESH_TOKEN")
    if uid:
        urt = UserStore().get_health_refresh_token(uid)
        if urt:
            os.environ["GOOGLE_REFRESH_TOKEN"] = urt

    # --- Local lifts + inventory (always live) ---
    local_sessions: List[Session] = []
    source_parts: List[str] = []
    errors: List[str] = []
    if workout_use_sqlite():
        try:
            repo = get_workout_repo(user_id=uid) if uid else get_workout_repo()
            if local_dir and not _auth_required() and repo.count() == 0:
                seed = repo.ensure_seeded_from_workspace(local_dir)
                if seed.get("seeded"):
                    source_parts.append("sqlite_seed")
            local_sessions = repo.list_sessions()
            source_parts.append("sqlite")
        except Exception as e:  # noqa: BLE001
            errors.append(f"sqlite_pull: {e}")
            if (
                not _auth_required()
                and local_dir
                and (Path(local_dir) / "fitness" / "workouts").is_dir()
            ):
                try:
                    local_client = GitHubLiftClient(
                        prefer_local=True,
                        local_fallback_dir=local_dir,
                        token=token,
                    )
                    local_sessions = local_client.pull_sessions()
                    source_parts.append("local_fallback")
                except Exception as e2:  # noqa: BLE001
                    errors.append(f"local_pull: {e2}")
    elif local_dir and (Path(local_dir) / "fitness" / "workouts").is_dir():
        try:
            local_client = GitHubLiftClient(
                prefer_local=True,
                local_fallback_dir=local_dir,
                token=token,
            )
            local_sessions = local_client.pull_sessions()
            source_parts.append("local")
        except Exception as e:  # noqa: BLE001
            errors.append(f"local_pull: {e}")

    nut_client = GitHubLiftClient(
        prefer_local=bool(local_dir),
        local_fallback_dir=local_dir or "",
        token=token,
    )
    try:
        nut = load_inventory_and_targets(nut_client, user_id=str(uid or ""))
    except Exception as e:  # noqa: BLE001
        nut = {
            "inventory": {"ingredients": []},
            "targets": {},
            "sources": {"inventory": "error", "targets": "error"},
        }
        errors.append(f"nutrition_store: {e}")
    # Named pantry SoT (same contract as public FitDash). Targets in Turso.
    inv, inv_src = load_preview_inventory(str(uid or ""))
    targets, tgt_src = load_preview_targets(str(uid or ""))
    nut["inventory"] = inv
    nut["targets"] = targets
    sources = dict(nut.get("sources") or {})
    sources.update(inventory_source_fields(inv_src))
    sources.update(targets_source_fields(tgt_src))
    nut["sources"] = sources

    # --- Cached remote layers ---
    health_client = GoogleHealthClient()
    cached_health, health_fetched_at, health_cache_meta = load_health_cache()
    cached_remote, gh_fetched_at, gh_cache_meta = load_github_sessions_cache()

    # Use health-aware freshness (empty/error pulls expire in ~5m, not 1h).
    health_fresh = bool(
        health_cache_meta.get("hit")
        and health_cache_meta.get("fresh")
        and health_cache_is_fresh(
            health_fetched_at,
            cached_health,
            last_error=health_cache_meta.get("last_error"),
            ttl=cache_ttl,
        )
    )
    gh_fresh = bool(gh_cache_meta.get("hit") and is_fresh(gh_fetched_at, cache_ttl))

    need_health = force_refresh or not health_fresh
    # Phase 1a: SQLite is the workout source of truth — skip GitHub session merge
    skip_github_workouts = workout_use_sqlite()
    need_github = (
        (not force_local)
        and (not skip_github_workouts)
        and (force_refresh or not gh_fresh)
    )

    remote_sessions: List[Session] = (
        []
        if skip_github_workouts
        else (list(cached_remote) if gh_cache_meta.get("hit") else [])
    )
    health: HealthSnapshot
    if cached_health is not None:
        health = cached_health
    else:
        health = HealthSnapshot()

    cache_notes: Dict[str, Any] = {
        "ttl_sec": cache_ttl,
        "force_refresh": force_refresh,
        "health": {
            **health_cache_meta,
            "used_cache": not need_health and cached_health is not None,
            "refreshed": False,
        },
        "github": {
            **gh_cache_meta,
            "used_cache": not need_github and bool(gh_cache_meta.get("hit")),
            "refreshed": False,
            "skipped": force_local or skip_github_workouts,
            "sqlite_primary": skip_github_workouts,
        },
    }

    def _remote_pull() -> List[Session]:
        remote = GitHubLiftClient(
            prefer_local=False,
            token=token,
            local_fallback_dir="",
        )
        return remote.pull_sessions()

    def _fetch_health() -> HealthSnapshot:
        # Full 90d on force / cold cache; otherwise recent window + merge.
        use_full = force_refresh or cached_health is None
        days = 90 if use_full else incremental_days
        google_health = health_client.fetch_health(days=days, tz_name=tz_name)
        resolved = resolve_health_snapshot(
            google_health,
            workspace_dir=local_dir,
            github_token=token,
        )
        # Hidrate cloud Day totals are SoT for water when HIDRATE_* is set.
        # Overlapping GH dates (partial HC / Fitbit) are replaced — no double-count.
        resolved, hidrate_meta = overlay_hidrate_hydration(resolved, days=days)
        cache_notes.setdefault("hidrate", {}).update(hidrate_meta)
        if not use_full and cached_health is not None:
            return merge_health_snapshots(cached_health, resolved)
        if use_full and cached_health is not None:
            # Force refresh still merges so we don't drop older points if
            # pagination was capped short.
            return merge_health_snapshots(cached_health, resolved)
        return resolved

    if need_health or need_github:
        pool = ThreadPoolExecutor(max_workers=2)
        wall = max(
            health_timeout if need_health else 0.1,
            remote_timeout if need_github else 0.1,
        )
        wall_deadline = time.monotonic() + wall
        try:
            fut_remote = pool.submit(_remote_pull) if need_github else None
            fut_health = pool.submit(_fetch_health) if need_health else None

            def _remaining() -> float:
                return max(0.05, wall_deadline - time.monotonic())

            if fut_remote is not None:
                try:
                    remote_sessions = fut_remote.result(
                        timeout=min(remote_timeout, _remaining())
                    )
                    save_github_sessions_cache(remote_sessions)
                    source_parts.append("github")
                    cache_notes["github"]["refreshed"] = True
                    cache_notes["github"]["used_cache"] = False
                except FuturesTimeout:
                    errors.append(f"github_pull: timed out after {remote_timeout:.0f}s")
                    if remote_sessions:
                        source_parts.append("github_cache_stale")
                        cache_notes["github"]["used_cache"] = True
                        cache_notes["github"]["stale_fallback"] = True
                except Exception as e:  # noqa: BLE001
                    errors.append(f"github_pull: {e}")
                    if remote_sessions:
                        source_parts.append("github_cache_stale")
                        cache_notes["github"]["used_cache"] = True
                        cache_notes["github"]["stale_fallback"] = True
            elif force_local:
                source_parts.append("local_only_mode")
            elif gh_fresh or gh_cache_meta.get("hit"):
                source_parts.append("github_cache")

            if fut_health is not None:
                try:
                    health = fut_health.result(timeout=min(health_timeout, _remaining()))
                    # Always stamp attempt time so the next hour uses cache/TTL.
                    save_health_cache(health, error=health.error)
                    cache_notes["health"]["refreshed"] = True
                    cache_notes["health"]["used_cache"] = False
                except FuturesTimeout:
                    err = f"health_pull: timed out after {health_timeout:.0f}s"
                    errors.append(err)
                    save_health_cache(cached_health, error=err)
                    if cached_health is not None:
                        health = cached_health
                        cache_notes["health"]["used_cache"] = True
                        cache_notes["health"]["stale_fallback"] = True
                    else:
                        health = HealthSnapshot(error=err)
                    cache_notes["health"]["refreshed"] = True  # attempt recorded
                except Exception as e:  # noqa: BLE001
                    err = f"health_pull: {e}"
                    errors.append(err)
                    save_health_cache(cached_health, error=err)
                    if cached_health is not None:
                        health = cached_health
                        cache_notes["health"]["used_cache"] = True
                        cache_notes["health"]["stale_fallback"] = True
                    else:
                        health = HealthSnapshot(error=err)
                    cache_notes["health"]["refreshed"] = True
        finally:
            try:
                pool.shutdown(wait=False, cancel_futures=True)
            except TypeError:
                pool.shutdown(wait=False)
    else:
        # Fully served from cache for remotes
        if gh_fresh or gh_cache_meta.get("hit"):
            source_parts.append("github_cache")
        if force_local:
            source_parts.append("local_only_mode")

    sessions = merge_sessions(local_sessions, remote_sessions, prefer_first=True)
    source = "+".join(source_parts) if source_parts else "none"
    gh = build_github_client(for_write=False)

    # Stale cache often keeps "token refresh HTTP 400" after a successful re-auth.
    # If OAuth works now, drop that error so the UI stops alarming every load.
    if health.error and re.search(
        r"token|refresh|invalid_grant|oauth", str(health.error), re.I
    ):
        try:
            health_client.ensure_access_token()
            health.error = None
        except Exception:
            pass

    # Always re-apply Hidrate on the assembled snapshot (including cache hits).
    # Series is process-cached ~5 min so bottle totals stay current without a full GH pull.
    if hidrate_credentials_present():
        try:
            health, hidrate_meta = overlay_hidrate_hydration(
                health, days=90 if force_refresh else max(14, incremental_days)
            )
            cache_notes.setdefault("hidrate", {}).update(hidrate_meta)
            if hidrate_meta.get("applied") and not cache_notes["health"].get("refreshed"):
                # Persist overlay so next cold read already has source=hidrate
                # days. Skip the rewrite when nothing changed (speed fix #2).
                save_health_cache(health, error=health.error, only_if_changed=True)
        except Exception as e:  # noqa: BLE001
            cache_notes.setdefault("hidrate", {})["error"] = str(e)

    # Charts still zero-fill unlogged nights. Recovery is keyed on the
    # wake-to-wake training day. The next night stays out of the average
    # until 24h plus the sync lag (#964). Quest-pending GH lag still omits
    # that open night (#870).
    from rt_dashboard.sleep_battery import sleep_battery_from_fitdash_sleep
    from rt_dashboard.sleep_series import expand_sleep_calendar
    from rt_dashboard.training_day import last_wake_from, training_day_iso

    # Real sleep logs (before implied-zero fill). Missing Health must not
    # auto-force a rest day via a ~30 "Caution" score from zero-filled nights.
    had_real_sleep = any(
        float(getattr(s, "sleep_hours", 0) or 0) > 0
        and str(getattr(s, "source", "") or "") != "implied_zero"
        for s in (health.sleep or [])
    )
    _sleep_iv = list(getattr(health, "sleep_intervals", None) or [])
    # Prefer timed Google sleep intervals (same as Time Allocator); daily
    # totals alone assume a fixed 7am wake and skew the battery badly.
    sleep_battery = sleep_battery_from_fitdash_sleep(
        [s for s in (health.sleep or []) if float(s.sleep_hours or 0) > 0],
        now=now,
        tz_name=tz_name,
        sleep_target_hours=8.0,
        sleep_intervals=_sleep_iv,
    )

    health.sleep = expand_sleep_calendar(
        health.sleep or [],
        as_of=local_today,
        window_days=90,
        fill_hours=0.0,
        fill_source="implied_zero",
    )
    last_wake = last_wake_from(sleep_battery=sleep_battery)
    train_day = training_day_iso(
        now=now, last_wake_at=last_wake, tz_name=tz_name
    )

    recovery = compute_recovery_status(
        weight=health.weight,
        sleep=health.sleep,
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
    payload = dashboard_payload(sessions)
    payload["health"] = health.to_dict()
    payload["recovery"] = recovery_dict
    payload["sleep_battery"] = sleep_battery

    # Labs, Hidrate, and the workout plan do not read each other's results.
    # Nutrition (compose, meals, staples, calorie bars) stays on this thread
    # because the later coach card reads that output. Coach card itself waits
    # for the workout plan: build_coach_payload takes the plan, and the card
    # reads the coach payload. Running the card beside nutrition would change
    # the body. The warm loop still overlaps the card with the next request
    # via stale-while-revalidate.
    _parallel = build_parallel_enabled()
    _labs_box = _hid_box = _wo_box = None
    if _parallel:
        _labs_box = _spawn_section(
            lambda: load_labs(
                local_dir or "",
                user_id=uid or "",
                targets=nut.get("targets") or {},
                as_of=local_today,
            )
        )
        _hid_box = _spawn_section(hidrate_bundle_for_build)
        _wo_box = _spawn_section(
            lambda: _section_workout_store(
                nut_client=nut_client,
                uid=uid,
                sleep_battery=sleep_battery,
                now=now,
                tz_name=tz_name,
                local_today=local_today,
                sessions=sessions,
                recovery=recovery,
                had_real_sleep=had_real_sleep,
                health=health,
            )
        )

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
    payload["nutrition_day"] = nd
    # Meal-plan / recipe persistence key is unchanged (slot timing is a later
    # Nourish pass). Only the consumed totals moved to the calendar day.
    day_key = str(nd.get("day_id") or local_today)
    # Today cards + planner consumed/leftovers: ET calendar day, midnight →
    # now — the same totals as calories-in-vs-out "in" (approved t368u).
    from rt_dashboard.nutrition_day import compose_civil_today

    civil_today = compose_civil_today(health.food_logs or [], now=now, tz_name=tz_name)
    today_logs = civil_today["food_logs_today"]
    consumed = civil_today["today_consumed"]
    publish_civil_inout_chart(
        payload["health"],
        food_logs=health.food_logs or [],
        calories_burned=health.calories_burned,
        nutrition_rollups=health.nutrition,
        now=now,
        tz_name=tz_name,
    )
    inv_base = nut["inventory"] or {"ingredients": []}
    from rt_dashboard.nutrition_targets import recommend_nutrition_targets

    rec_nt = recommend_nutrition_targets(
        health=health, targets=nut["targets"] or {}, as_of=local_today
    )
    # Recipe-card logs for the ET calendar date, read once, before the planner,
    # so leftovers use the same total as Logged today (#1448). Read-only.
    from rt_dashboard.recipe_store import list_recipe_logs

    _log_day = str(civil_today.get("date") or local_today)
    recipe_logs_today = list_recipe_logs(str(uid or ""), _log_day) if uid else []
    auto_plan = generate_meal_plan(
        inv_base,
        nut["targets"] or {},
        consumed,
        food_logs_today=today_logs,
        now=now,
        tz_name=tz_name,
        sleep_battery=sleep_battery,
        recommended_targets=(rec_nt or {}).get("recommended"),
        food_logs=health.food_logs or [],
        sleep_intervals=_sleep_iv,
        user_id=str(uid or "") or None,
        recipe_logs=recipe_logs_today,
    )
    from rt_dashboard.meal_plan_store import resolve_dashboard_meal_plan

    auto_plan = resolve_dashboard_meal_plan(
        str(uid or ""),
        day_key,
        auto_plan,
        inv_base,
    )
    from rt_dashboard.recipe_store import overlay_recipes_on_nutrition

    recipe_overlay = overlay_recipes_on_nutrition(
        user_id=str(uid or ""),
        day=str(day_key or ""),
        inventory=inv_base,
        meal_plan=auto_plan,
        consumed=consumed,
        food_logs_today=today_logs,
        # Recipe logs are stored under the ET calendar date (t371u).
        log_day=_log_day,
        recipe_logs=recipe_logs_today,
    )
    auto_plan = recipe_overlay.get("meal_plan") or auto_plan
    consumed = recipe_overlay.get("today_consumed") or consumed
    today_logs = recipe_overlay.get("food_logs_today") or today_logs
    inv_suggestions = suggest_inventory_staples(
        inv_base,
        targets=nut.get("targets") or {},
        food_logs=health.food_logs or [],
        consumed=consumed,
        recipe_unlocks=(auto_plan or {}).get("restock_suggestions"),
    )
    inv_removals = suggest_inventory_removals(
        inv_base,
        targets=nut.get("targets") or {},
        food_logs=health.food_logs or [],
        paired_adds=(inv_suggestions or {}).get("suggestions") or [],
    )
    if _labs_box is not None:
        labs = _join_section(_labs_box)
    else:
        labs = load_labs(
            local_dir or "",
            user_id=uid or "",
            targets=nut.get("targets") or {},
            as_of=local_today,
        )
    payload["nutrition_store"] = {
        "inventory": nut["inventory"],
        "targets": nut["targets"],
        "sources": nut["sources"],
        "today_consumed": consumed,
        "food_logs_today": today_logs,
        "food_logs_recent": [f.to_dict() for f in (health.food_logs or [])[-80:]],
        "meal_plan": auto_plan,
        "inventory_suggestions": inv_suggestions,
        "inventory_removals": inv_removals,
        "labs": labs,
        "recipes": recipe_overlay.get("recipes") or [],
        "recipes_sot": recipe_overlay.get("recipes_sot"),
        "recipe_shopping": recipe_overlay.get("recipe_shopping") or [],
        "grocery_week": recipe_overlay.get("grocery_week") or [],
        "recipe_logs_today": recipe_overlay.get("recipe_logs_today") or [],
    }
    # Blood-panel biomarkers render on the Labs tab only. Today has no labs slice.
    # Read-only here; sessions/weights feed per-draw context.
    try:
        from rt_dashboard.biomarkers_view import load_view as _load_biomarkers
        from rt_dashboard.nutrition_targets import infer_phase as _infer_phase

        _w = list(health.weight or [])
        _cur_lb = float(_w[-1].weight_lbs) if _w else None
        payload["biomarkers"] = _load_biomarkers(
            user_id=uid or "",
            sessions=sessions,
            weights=_w,
            phase=_infer_phase(nut.get("targets") or {}, _cur_lb),
            today=local_today,
        )
    except Exception as e:  # noqa: BLE001
        payload["biomarkers"] = {"has_data": False, "error": f"biomarkers: {type(e).__name__}",
                                 "flagged_count": 0, "groups": []}

    # Full-width calorie pacing + same-day in/out delta bars
    try:
        from rt_dashboard.calorie_bars import build_calorie_bars_payload

        burned_today = composed.get("calories_burned_today")
        from rt_dashboard.nutrition_targets import recommend_nutrition_targets

        rec_nt = recommend_nutrition_targets(
            health=health,
            targets=nut.get("targets") or {},
            as_of=local_today,
        )
        payload["calorie_bars"] = build_calorie_bars_payload(
            today_consumed=consumed,
            targets=nut.get("targets") or {},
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
    except Exception as e:  # noqa: BLE001
        errors.append(f"calorie_bars: {e}")
        payload["calorie_bars"] = {"pacing": None, "delta": None}

    # Hydration pacing on the same calendar day + 7:00 AM–11:00 PM window as calories
    try:
        from rt_dashboard.hydration_bars import (
            build_hydration_bars_payload,
            rules_target_ml,
        )

        if _hid_box is not None:
            samples, bottle = _join_section(_hid_box)
        else:
            samples, bottle = hidrate_bundle_for_build()
        payload["hydration_bars"] = build_hydration_bars_payload(
            hydration=health.hydration or [],
            samples=samples,
            weight=health.weight or [],
            sleep_battery=sleep_battery,
            as_of=local_today,
            now=now,
            tz_name=tz_name,
            target_ml_override=rules_target_ml(),
        )
    except Exception as e:  # noqa: BLE001
        errors.append(f"hydration_bars: {e}")
        payload["hydration_bars"] = {"pacing": None}
        if _hid_box is not None:
            _samples_bottle = _join_section(_hid_box)
            bottle = _samples_bottle[1]
        else:
            bottle = hidrate_bundle_for_build()[1]
    payload["hidrate_bottle"] = bottle
    if isinstance(payload.get("hydration_bars"), dict):
        payload["hydration_bars"]["bottle"] = bottle

    # Exercise catalog + daily workout plan (local-first, same pattern as meals).
    # When parallel, this started beside nutrition and is joined here so the
    # coach payload still sees the plan.
    if _wo_box is not None:
        workout_store, workout_err = _join_section(_wo_box)
    else:
        workout_store, workout_err = _section_workout_store(
            nut_client=nut_client,
            uid=uid,
            sleep_battery=sleep_battery,
            now=now,
            tz_name=tz_name,
            local_today=local_today,
            sessions=sessions,
            recovery=recovery,
            had_real_sleep=had_real_sleep,
            health=health,
        )
    if workout_err:
        errors.append(workout_err)
    payload["workout_store"] = workout_store

    try:
        payload["coach"] = build_coach_payload(
            health=health,
            sessions=sessions,
            recovery=recovery,
            targets=nut.get("targets") or {},
            consumed=consumed,
            meal_plan=auto_plan,
            workout_plan=(payload.get("workout_store") or {}).get("plan") or {},
            as_of=local_today,
            labs=labs,
            inventory_suggestions=inv_suggestions,
            inventory_removals=inv_removals,
            sleep_battery=sleep_battery,
            calorie_bars=payload.get("calorie_bars"),
            inventory=inv_base,
        )
    except Exception as e:  # noqa: BLE001
        errors.append(f"coach: {e}")
        payload["coach"] = {
            "today": {"date": local_today, "recommendation": "train"},
            "adherence_7d": {},
            "weekly_review": {"bullets": [f"Coach layer error: {e}"]},
            "brief": {"title": "Coach brief", "markdown": f"Coach unavailable: {e}"},
        }

    try:
        attach_phase_barometer(payload, user_id=uid)
    except Exception as e:  # noqa: BLE001
        errors.append(f"phase_barometer: {e}")
    try:
        from rt_dashboard.guardrails import attach_guardrails

        attach_guardrails(payload, as_of=local_today)
    except Exception as e:  # noqa: BLE001
        errors.append(f"guardrails: {e}")
    try:
        from rt_dashboard.muscle_sets import attach_muscle_sets

        attach_muscle_sets(payload, as_of=local_today)
    except Exception as e:  # noqa: BLE001
        errors.append(f"muscle_sets: {e}")
    try:
        attach_hsa(payload, user_id=uid, health=health, as_of=local_today)
    except Exception as e:  # noqa: BLE001
        errors.append(f"hsa: {e}")
    try:
        from rt_dashboard.calorie_bars import apply_phase_aware_delta_color

        apply_phase_aware_delta_color(payload)
    except Exception as e:  # noqa: BLE001
        errors.append(f"calorie_delta_phase_color: {e}")

    # Daily quests: fast local plan on dashboard paint. GT ensure is async via
    # GET /api/daily-tasks only while FITDASH_QUEST_GT_SYNC is on.
    try:
        from rt_dashboard.daily_plan_tasks import plan_preview, quest_gt_sync_enabled

        today_board = (payload.get("coach") or {}).get("today") or {}
        daily = plan_preview(today_board, day=local_today)
        daily["needs_sync"] = quest_gt_sync_enabled()
        payload["daily_tasks"] = daily
        if isinstance(payload.get("coach"), dict) and isinstance(
            payload["coach"].get("today"), dict
        ):
            payload["coach"]["today"]["daily_tasks"] = daily
    except Exception as e:  # noqa: BLE001
        errors.append(f"daily_tasks: {e}")
        try:
            from rt_dashboard.daily_plan_tasks import quest_gt_sync_enabled as _quest_gt_sync_enabled

            _needs_sync = _quest_gt_sync_enabled()
        except Exception:
            _needs_sync = False
        payload["daily_tasks"] = {
            "ok": False,
            "error": str(e),
            "groups": [],
            "summary": {"done": 0, "total": 0},
            "needs_sync": _needs_sync,
            "quest_gt_sync": _needs_sync,
        }

    # Orchestra day packet (P3-F): freeze fields → fitness/data/day_constraints.json
    # Best-effort — never fail the dashboard if disk write fails.
    try:
        day_pkt = export_day_constraints_from_dashboard(
            payload,
            workspace=local_dir or None,
            sessions=sessions,
            sleep=health.sleep or [],
            write=bool(local_dir),
        )
        # Internal path keys stay off the public payload
        public_pkt = {
            k: v for k, v in day_pkt.items() if not str(k).startswith("_")
        }
        payload["day_constraints"] = public_pkt
        if day_pkt.get("_write_error"):
            errors.append(f"day_constraints_write: {day_pkt['_write_error']}")
    except Exception as e:  # noqa: BLE001
        errors.append(f"day_constraints: {e}")
        payload["day_constraints"] = None

    elapsed_ms = int((datetime.utcnow() - t0).total_seconds() * 1000)
    from rt_dashboard.training_day import last_wake_from as _last_wake_from
    from rt_dashboard.training_day import training_day_iso as _training_day_iso

    payload["meta"] = {
        "source": source,
        "error": "; ".join(errors) if errors else None,
        "github_owner": gh.owner,
        "github_repo": gh.repo,
        "github_branch": gh.branch,
        "prefer_local": gh.prefer_local,
        "health_credentials": health_client.credentials_present(),
        "hidrate_credentials": hidrate_credentials_present(),
        "health_weight_points": len(health.weight),
        "health_sleep_points": len(health.sleep),
        "health_nutrition_days": len(health.nutrition),
        "health_food_logs": len(health.food_logs or []),
        "health_hydration_days": len(health.hydration),
        "health_calories_burned_days": len(health.calories_burned),
        "health_active_zone_minutes_days": len(health.active_zone_minutes or []),
        "inventory_count": len((nut["inventory"].get("ingredients") or [])),
        "labs_panels": len((labs.get("panels") or [])),
        "load_ms": elapsed_ms,
        "cache": cache_notes,
        "cache_ttl_sec": cache_ttl,
        "local_today": local_today,
        "training_day": _training_day_iso(
            now=now,
            last_wake_at=_last_wake_from(sleep_battery=sleep_battery),
            tz_name=tz_name,
        ),
        "timezone": tz_name,
        "generated_at": datetime.utcnow().isoformat() + "Z",
        "user_id": uid,
        "auth_required": _auth_required(),
    }
    try:
        from rt_dashboard.cut_coach import attach_coach_card

        attach_coach_card(payload, as_of=local_today)
    except Exception as e:  # noqa: BLE001
        errors.append(f"coach_card: {type(e).__name__}")
        payload["coach_card"] = None
        payload["meta"]["error"] = "; ".join(errors) if errors else None

    # Serve cache-fast responses, then refresh remotes in the background.
    if not force_refresh:
        maybe_schedule_background_refresh(
            local_dir=local_dir or "",
            token=token,
            health_age_sec=(health_cache_meta or {}).get("age_sec"),
            health_refresh_token=os.environ.get("GOOGLE_REFRESH_TOKEN") or "",
        )
    # Restore process-wide Health token after per-user override
    if uid:
        if prev_rt is None:
            os.environ.pop("GOOGLE_REFRESH_TOKEN", None)
        else:
            os.environ["GOOGLE_REFRESH_TOKEN"] = prev_rt
    return payload


def _apply_coach_targets(client, *, user_id: Optional[str] = None) -> dict:
    """Write subroutine recommended macros. Never called from dashboard load."""
    data = load_dashboard_data(force_refresh=False, user_id=user_id)
    rec = ((data.get("coach") or {}).get("nutrition_targets") or {})
    if not rec.get("recommended"):
        return {
            "ok": False,
            "action": "apply_coach_targets",
            "error": "Coach has no recommendation to apply",
            "reasons": rec.get("reasons") or [],
            "recommendation": rec,
        }
    current, _src = load_preview_targets(str(user_id or ""))
    base = merge_recommended_into_applied(current or {}, rec)
    # Kcal track off: Apply must not move calories or macros. Micros still apply.
    base = preserve_applied_kcal_macros(base, current or {})
    updated = update_targets(base)
    stuck, err, write, persisted = applied_targets_write(
        updated,
        str(user_id or ""),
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
    return body


def _execute_coach_action(action: dict, *, user_id: Optional[str] = None) -> dict:
    """Run a structured coach action against local/GitHub stores."""
    kind = action.get("action")
    client = build_github_client(for_write=True)
    uid = user_id
    try:
        if kind == "set_stock":
            inv, _src = load_preview_inventory(str(uid or ""))
            ident = str(action.get("id_or_name") or "").strip()
            inv = inv or {"ingredients": []}
            match_id = ""
            match_name = ""
            for ing in inv.get("ingredients") or []:
                iid = str(ing.get("id") or "")
                iname = str(ing.get("name") or "")
                if iid.lower() == ident.lower() or iname.lower() == ident.lower():
                    match_id = iid
                    match_name = iname
                    break
            if not match_id:
                return {
                    "ok": False,
                    "action": kind,
                    "error": f"ingredient not found: {ident}",
                }
            stock = action.get("stock")
            if stock not in ("in", "low", "out"):
                stock = "in" if action.get("in_stock") else "out"
            updated = set_stock(inv, ingredient_id=match_id, stock=stock)
            write = persist_inventory(
                updated,
                str(uid or ""),
                file_client=client,
                message=f"nutrition: stock {stock} via coach {match_id}",
            )
            return {
                "ok": True,
                "action": kind,
                "id": match_id,
                "name": match_name,
                "stock": stock,
                "in_stock": stock != "out",
                "write": write,
            }
        if kind == "set_targets":
            raw = action.get("targets") or {}
            # Merge with existing targets
            current, _src = load_preview_targets(str(uid or ""))
            base = dict(current or {})
            base.update(raw)
            # Guard: refuse absurd calorie targets that look like gram values
            try:
                cal = float(base.get("calories") or 0)
            except (TypeError, ValueError):
                cal = 0
            if cal and cal < 800:
                # If only fat/protein/carbs were meant to change, drop bad calories
                if "calories" in raw and float(raw.get("calories") or 0) < 800:
                    base.pop("calories", None)
                    # re-merge without bad cal so normalize can heal from macros
                    base = dict(current or {})
                    for k, v in raw.items():
                        if k == "calories":
                            continue
                        base[k] = v
            updated = update_targets(base)
            stuck, err, write, persisted = applied_targets_write(
                updated,
                str(uid or ""),
                file_client=client,
                message="nutrition: targets via coach",
            )
            body = {"ok": stuck, "action": kind, "targets": persisted, "write": write}
            if not stuck:
                body["error"] = err
            return body
        if kind == "apply_coach_targets":
            return _apply_coach_targets(client, user_id=uid)
        if kind == "set_focus_muscles":
            from rt_dashboard.workout_planner import (
                suggest_focus_muscles,
                weekly_set_tally,
            )
            from rt_dashboard.dashboard_cache import sessions_from_dicts

            store = load_catalog_and_goals(client)
            goals = dict(store.get("goals") or {})
            reason = ""
            if action.get("clear"):
                muscles: list = []
                # Re-enable autonomous focus after clear
                goals["auto_focus_muscles"] = True
                reason = "Cleared pin — coach will auto-pick lagging muscles again."
            elif action.get("auto"):
                goals["auto_focus_muscles"] = True
                data = load_dashboard_data(force_refresh=False, user_id=uid)
                sessions = sessions_from_dicts(data.get("sessions") or [])
                catalog = store.get("catalog") or {"exercises": []}
                tally = weekly_set_tally(
                    sessions,
                    catalog,
                    secondary_fraction=float(
                        goals.get("secondary_set_fraction") or 0.5
                    ),
                )
                sug = suggest_focus_muscles(tally, goals, max_focus=2)
                muscles = list(sug.get("muscles") or [])
                reason = str(sug.get("reason") or "")
            else:
                # Manual pin disables auto until user re-enables
                muscles = list(action.get("muscles") or [])
                goals["auto_focus_muscles"] = False
            goals["focus_muscles"] = muscles
            updated = update_goals(goals)
            write = write_goals(
                client, updated, message="workout: focus muscles via coach"
            )
            return {
                "ok": True,
                "action": kind,
                "muscles": updated.get("focus_muscles") or [],
                "goals": updated,
                "reason": reason,
                "write": write,
            }
        if kind == "refresh_meal_plan":
            data = load_dashboard_data(force_refresh=False, user_id=uid)
            store = data.get("nutrition_store") or {}
            bat = data.get("sleep_battery") or (data.get("recovery") or {}).get(
                "sleep_battery"
            )
            # Meal-slot bounds, not the 7:00 AM–11:00 PM calendar-day pace window.
            win = (data.get("calorie_bars") or {}).get("meal_window") or {}
            rec = ((data.get("coach") or {}).get("nutrition_targets") or {}).get(
                "recommended"
            )
            health_dict = data.get("health") or {}
            plan = generate_meal_plan(
                store.get("inventory") or {"ingredients": []},
                store.get("targets") or {},
                store.get("today_consumed") or {},
                food_logs_today=store.get("food_logs_today") or [],
                now=local_now(),
                tz_name=local_tz_name(),
                window_start=win.get("window_start"),
                window_end=win.get("window_end"),
                sleep_battery=bat if isinstance(bat, dict) else None,
                recommended_targets=rec,
                food_logs=health_dict.get("food_logs") or [],
                user_id=str(uid or "") or None,
                recipe_logs=store.get("recipe_logs_today") or [],
            )
            from rt_dashboard.meal_plan_store import resolve_dashboard_meal_plan

            plan = resolve_dashboard_meal_plan(
                str(uid or ""),
                (data.get("meta") or {}).get("local_today") or "",
                plan,
                store.get("inventory") or {"ingredients": []},
            )
            from rt_dashboard.recipe_store import overlay_recipes_on_nutrition

            overlay = overlay_recipes_on_nutrition(
                user_id=str(uid or ""),
                day=str((data.get("meta") or {}).get("local_today") or ""),
                inventory=store.get("inventory") or {"ingredients": []},
                meal_plan=plan,
                consumed=store.get("today_consumed") or {},
                food_logs_today=store.get("food_logs_today") or [],
            )
            return {"ok": True, "action": kind, "plan": overlay.get("meal_plan") or plan}
        if kind == "refresh_workout_plan":
            data = load_dashboard_data(force_refresh=False, user_id=uid)
            wo = data.get("workout_store") or {}
            rec = data.get("recovery") or {}
            from rt_dashboard.dashboard_cache import sessions_from_dicts

            sessions = sessions_from_dicts(data.get("sessions") or [])
            bat = data.get("sleep_battery") or rec.get("sleep_battery") or {}
            from rt_dashboard.daily_plan_tasks import cached_training_objective
            from rt_dashboard.timeutil import local_today_iso as _today_iso

            plan = generate_workout_plan(
                wo.get("catalog") or {"exercises": []},
                wo.get("goals") or {},
                sessions,
                recovery_label=rec.get("label"),
                recovery_score=rec.get("score"),
                recovery_sparse=bool(rec.get("sparse")),
                recovery_rhr_under=bool(
                    (rec.get("inputs") or {}).get("rhr_under_recovered")
                ),
                session_type=action.get("session_type"),
                last_wake_at=(bat or {}).get("last_wake_at") if isinstance(bat, dict) else None,
                training_objective=cached_training_objective(_today_iso()),
                weighins=list((data.get("health") or {}).get("weight") or [])
                if isinstance(data.get("health"), dict)
                else list(getattr(data.get("health"), "weight", None) or []),
                user_id=str(uid or "") or None,
            )
            return {"ok": True, "action": kind, "plan": plan}
        return {"ok": False, "action": kind, "error": f"unknown action {kind}"}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "action": kind, "error": str(e)}


_STATIC_COMPRESSIBLE = (".js", ".css", ".html", ".webmanifest", ".svg", ".json", ".txt", ".ico")
_STATIC_ENTRIES: Dict[str, Dict[str, Any]] = {}
_STATIC_LOCK = _threading.Lock()


def accepts_gzip(header: Optional[str]) -> bool:
    """True when the client accepts gzip.

    ``gzip;q=0`` is an explicit refusal (RFC 9110). A missing q is 1.
    An explicit gzip q wins over ``*``.
    """
    if not header:
        return False
    gzip_q: Optional[float] = None
    star_q: Optional[float] = None
    for part in str(header).split(","):
        bits = [bit.strip() for bit in part.split(";") if bit.strip()]
        if not bits:
            continue
        coding = bits[0].lower()
        q = 1.0
        for param in bits[1:]:
            if "=" not in param:
                continue
            key, val = param.split("=", 1)
            if key.strip().lower() != "q":
                continue
            try:
                q = float(val.strip())
            except ValueError:
                q = 0.0
        if coding == "gzip":
            gzip_q = q
        elif coding == "*":
            star_q = q
    if gzip_q is not None:
        return gzip_q > 0
    if star_q is not None:
        return star_q > 0
    return False


def _static_entry(fs_path: str) -> Dict[str, Any]:
    """Bytes, gzip body and ETag for one static file, cached by mtime/size."""
    import gzip
    import hashlib

    st = os.stat(fs_path)
    sig = (st.st_mtime_ns, st.st_size)
    with _STATIC_LOCK:
        hit = _STATIC_ENTRIES.get(fs_path)
    if hit is not None and hit["sig"] == sig:
        return hit
    with open(fs_path, "rb") as fh:
        raw = fh.read()
    gz = None
    if fs_path.lower().endswith(_STATIC_COMPRESSIBLE) and len(raw) >= 512:
        packed = gzip.compress(raw, compresslevel=9, mtime=0)
        if len(packed) < len(raw):
            gz = packed
    entry = {
        "sig": sig,
        "mtime": st.st_mtime,
        "raw": raw,
        "gz": gz,
        "etag": hashlib.sha1(raw).hexdigest()[:20],
    }
    with _STATIC_LOCK:
        _STATIC_ENTRIES[fs_path] = entry
    return entry


def static_cache_control(path: str, query: str) -> str:
    """Versioned (?v=) assets are immutable; the shell revalidates by ETag."""
    if path in ("/", "/index.html", "/lifequest", "/lifequest.html"):
        return "public, max-age=30, must-revalidate"
    if path == "/sw.js":
        return "no-cache"
    if "v" in parse_qs(query or ""):
        return "public, max-age=31536000, immutable"
    return "no-cache"


class DashboardHandler(SimpleHTTPRequestHandler):
    # PWA manifest MIME (stdlib map often serves .webmanifest as octet-stream)
    extensions_map = {
        **getattr(SimpleHTTPRequestHandler, "extensions_map", {}),
        ".webmanifest": "application/manifest+json",
        ".js": "text/javascript; charset=utf-8",
        ".css": "text/css; charset=utf-8",
        ".json": "application/json; charset=utf-8",
        ".png": "image/png",
        ".html": "text/html; charset=utf-8",
    }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC_DIR), **kwargs)

    def end_headers(self) -> None:
        # Static files served by send_head below set their own validators.
        # Anything else under these suffixes keeps the old no-store guard.
        if getattr(self, "_static_headers_sent", False):
            self._static_headers_sent = False
            super().end_headers()
            return
        path = urlparse(getattr(self, "path", "") or "").path
        if path in ("/", "/index.html") or path.endswith(
            (".js", ".css", ".html", ".webmanifest")
        ):
            self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def send_head(self):  # noqa: D401 - stdlib hook
        """Static files with gzip, ETag and versioned immutable caching (speed fix #3)."""
        self._static_headers_sent = False
        parsed = urlparse(self.path)
        fs_path = self.translate_path(self.path)
        if os.path.isdir(fs_path):
            if not parsed.path.endswith("/"):
                return super().send_head()
            fs_path = os.path.join(fs_path, "index.html")
        if not os.path.isfile(fs_path):
            return super().send_head()
        try:
            entry = _static_entry(fs_path)
        except OSError:
            return super().send_head()
        cache_control = static_cache_control(parsed.path, parsed.query)
        accept = self.headers.get("Accept-Encoding") or ""
        use_gz = entry["gz"] is not None and accepts_gzip(accept)
        etag = '"%s%s"' % (entry["etag"], "-gz" if use_gz else "")
        inm = self.headers.get("If-None-Match") or ""
        tags = {t.strip().removeprefix("W/") for t in inm.split(",") if t.strip()}
        if etag in tags or "*" in tags:
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", cache_control)
            self.send_header("Vary", "Accept-Encoding")
            self._static_headers_sent = True
            self.end_headers()
            return None
        body = entry["gz"] if use_gz else entry["raw"]
        self.send_response(200)
        self.send_header("Content-Type", self.guess_type(fs_path))
        self.send_header("Content-Length", str(len(body)))
        if use_gz:
            self.send_header("Content-Encoding", "gzip")
        if entry["gz"] is not None:
            self.send_header("Vary", "Accept-Encoding")
        self.send_header("ETag", etag)
        self.send_header("Last-Modified", self.date_time_string(int(entry["mtime"])))
        self.send_header("Cache-Control", cache_control)
        self._static_headers_sent = True
        self.end_headers()
        import io as _io

        return _io.BytesIO(body)

    def log_message(self, fmt: str, *args: Any) -> None:
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _send_json(
        self, obj: Any, status: int = 200, extra_headers: Optional[list] = None
    ) -> None:
        raw = json.dumps(obj, separators=(",", ":")).encode("utf-8")
        accept = ""
        headers = getattr(self, "headers", None)
        if headers is not None:
            try:
                accept = headers.get("Accept-Encoding") or ""
            except Exception:  # noqa: BLE001
                accept = ""
        body = raw
        # q-values, not a substring check: gzip;q=0 is a refusal.
        if accepts_gzip(accept):
            body = gzip.compress(raw, compresslevel=5, mtime=0)
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        if body is not raw:
            self.send_header("Content-Encoding", "gzip")
        # Representation depends on Accept-Encoding. APIs stay uncached.
        self.send_header("Vary", "Accept-Encoding")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in extra_headers or []:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _set_session_cookie(self, session_id: str, *, clear: bool = False) -> None:
        if clear:
            cookie = (
                f"{SESSION_COOKIE}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"
            )
        else:
            max_age = 14 * 24 * 3600
            cookie = (
                f"{SESSION_COOKIE}={session_id}; Path=/; HttpOnly; SameSite=Lax; Max-Age={max_age}"
            )
        self.send_header("Set-Cookie", cookie)

    def _read_json(self) -> dict:
        raw_len = self.headers.get("Content-Length")
        if raw_len is None or raw_len == "":
            length = 0
        else:
            try:
                length = int(raw_len)
            except (TypeError, ValueError) as exc:
                raise ValueError("invalid Content-Length") from exc
            if length < 0:
                raise ValueError("invalid Content-Length")
        raw = self.rfile.read(length) if length else b"{}"
        if not raw:
            return {}
        return json.loads(raw.decode("utf-8"))

    def _require_user(self) -> Optional[Dict[str, Any]]:
        """Return session user or send 401 and return None."""
        if not _auth_required():
            return {"user_id": None, "email": "", "display_name": "legacy"}
        user = _session_user_from_headers(self.headers)
        if not user:
            self._send_json(
                {
                    "ok": False,
                    "error": "auth_required",
                    "message": "Sign in with Google to view your data.",
                    "login": "/api/auth/google/start",
                },
                status=401,
            )
            return None
        return user

    # ------------------------------------------------------------------
    # Former Vercel-only functions (api/ask/grok/*, api/ask/plan,
    # /api/meal-plan, /api/labs). server.py authenticates with its own
    # fitdash_session store and hands the resolved user to the shared body
    # functions, the same way /api/agent/generate-plan delegates.
    # ------------------------------------------------------------------
    def _vercel_compat_user(self) -> Optional[Dict[str, Any]]:
        user = getattr(self, "_request_user", None) or {}
        uid = user.get("user_id") or user.get("id")
        if not uid:
            return None
        return {"id": str(uid), "email": user.get("email") or ""}

    def _run_ask_plan(self, user: Optional[Dict[str, Any]], payload: Any):
        """Run the /api/ask/plan handler (Grok plan + Turso workout_plan persist)."""
        from api.ask.plan import ask_plan_body

        dashboard = (
            load_dashboard_data(force_refresh=False, user_id=user["id"])
            if user
            else None
        )
        dashboard = with_stamped_next_session(dashboard)
        from urllib.parse import urlparse

        raw_path = getattr(self, "path", "") or ""
        return ask_plan_body(
            self.headers,
            payload or {},
            user=user,
            dashboard=dashboard,
            query=urlparse(raw_path).query,
        )

    def _handle_vercel_compat(self, path: str, method: str) -> bool:
        """Serve former Vercel /api functions. Returns True when handled."""
        routes = {
            ("POST", "/api/ask/grok/start"),
            ("GET", "/api/ask/grok/poll"),
            ("POST", "/api/ask/grok/disconnect"),
            ("POST", "/api/ask/plan"),
            ("GET", "/api/meal-plan"),
            ("POST", "/api/meal-plan"),
            ("GET", "/api/labs"),
            ("GET", "/api/biomarkers"),
        }
        known = {p for _m, p in routes}
        if path not in known:
            return False
        if (method, path) not in routes:
            self._send_json({"ok": False, "error": "method_not_allowed"}, status=405)
            return True
        user = self._vercel_compat_user()
        try:
            if path == "/api/ask/grok/start":
                from api.ask.grok.start import grok_start_body

                status, body, extra = grok_start_body(self.headers, user=user)
                self._send_json(body, status=status, extra_headers=extra)
            elif path == "/api/ask/grok/poll":
                from api.ask.grok.poll import grok_poll_body

                status, body, extra = grok_poll_body(self.headers, user=user)
                self._send_json(body, status=status, extra_headers=extra)
            elif path == "/api/ask/grok/disconnect":
                from api.ask.grok.disconnect import grok_disconnect_body

                status, body = grok_disconnect_body(self.headers, user=user)
                self._send_json(body, status=status)
            elif path == "/api/ask/plan":
                payload = (
                    self._read_json()
                    if int(self.headers.get("Content-Length") or 0)
                    else {}
                )
                status, body = self._run_ask_plan(user, payload)
                self._send_json(body, status=status)
            elif path == "/api/meal-plan":
                uid = user["id"] if user else None
                data = load_dashboard_data(force_refresh=False, user_id=uid)
                nut = data.get("nutrition_store") or {}
                src = nut.get("sources") or {}
                self._send_json(
                    {
                        "ok": True,
                        "plan": nut.get("meal_plan") or {},
                        "action": "refresh_meal_plan",
                        "sources": {
                            "inventory": src.get("inventory"),
                            "inventory_sot": src.get("inventory_sot"),
                            "inventory_fallback": src.get("inventory_fallback"),
                        },
                    }
                )
            elif path == "/api/labs":
                uid = user["id"] if user else None
                data = load_dashboard_data(force_refresh=False, user_id=uid)
                nut = data.get("nutrition_store") or {}
                self._send_json({"ok": True, "labs": nut.get("labs") or {}})
            elif path == "/api/biomarkers":
                uid = user["id"] if user else None
                data = load_dashboard_data(force_refresh=False, user_id=uid)
                self._send_json({"ok": True, "biomarkers": data.get("biomarkers") or {}})
        except Exception as e:  # noqa: BLE001
            self._send_json({"ok": False, "error": str(e)}, status=500)
        return True

    def do_GET(self) -> None:  # noqa: N802
        if try_proxy_api is not None and try_proxy_api(
            self,
            _BACKEND_URL,
            method="GET",
            backend_label=_BACKEND_LABEL,
            frontend=_FRONTEND,
            health_paths=("/api/health", "/api/healthz"),
        ):
            return
        parsed = urlparse(self.path)
        if parsed.path in ("/api/healthz", "/api/health"):
            from rt_dashboard.ai_planner import public_snapshot
            from rt_dashboard.workout_store import catalog_source_health_fields

            self._send_json(
                {
                    "ok": True,
                    "service": "resistance-dashboard",
                    "proxy": False,
                    "backend": None,
                    "auth_required": _auth_required(),
                    "ai_planner": public_snapshot(),
                    **agent_read_health_fields(),
                    **catalog_source_health_fields(),
                }
            )
            return
        if parsed.path == "/api/auth/status":
            user = _session_user_from_headers(self.headers)
            try:
                _crypto_box.load_or_create_master_key()
                master_ok = True
            except Exception:
                master_ok = False
            self._send_json(
                {
                    "ok": True,
                    "authenticated": bool(user),
                    "auth_required": _auth_required(),
                    "user": (
                        {
                            "id": user["user_id"],
                            "email": user.get("email"),
                            "display_name": user.get("display_name"),
                        }
                        if user
                        else None
                    ),
                    "public_url": public_base_url(),
                    "oauth_redirect_uri": auth_redirect_uri(),
                    "master_key_ready": master_ok,
                }
            )
            return
        if parsed.path == "/api/auth/google/start":
            try:
                url, _state = build_login_url()
                # Redirect browser to Google
                self.send_response(302)
                self.send_header("Location", url)
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=500)
            return
        if parsed.path == "/api/auth/google/callback":
            try:
                qs = parse_qs(parsed.query or "")
                code = (qs.get("code") or [""])[0]
                state = (qs.get("state") or [""])[0]
                if qs.get("error"):
                    raise RuntimeError(f"Google OAuth error: {qs.get('error')}")
                result = complete_login(code, state)
                # Set cookie + redirect home
                self.send_response(302)
                self._set_session_cookie(result["session_id"])
                self.send_header("Location", "/")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
            except Exception as e:
                self.send_response(302)
                self.send_header(
                    "Location",
                    "/?auth_error=" + quote(str(e)[:200]),
                )
                self.end_headers()
            return
        if parsed.path == "/api/auth/logout":
            cookies = _parse_cookie_header(self.headers.get("Cookie") or "")
            sid = cookies.get(SESSION_COOKIE) or ""
            if sid:
                UserStore().destroy_session(sid)
            self.send_response(302)
            self._set_session_cookie("", clear=True)
            self.send_header("Location", "/")
            self.end_headers()
            return
        if parsed.path == "/api/warm":
            # Incremental Health + Hidrate cache warm. Loopback / service-token
            # (Pi timer or curl). Never a 90-day ?refresh=1 pull.
            client_host = (self.client_address or ("", 0))[0]
            user = _session_user_from_headers(self.headers)
            if _auth_required() and not user and not _service_auth_ok(
                self.headers, client_host
            ):
                self._send_json(service_auth_denied("warm the cache"), status=401)
                return
            try:
                uid = user.get("user_id") if user else None
                warm_uid, health_rt = _resolve_warm_user_and_token(uid)
                local_dir = (
                    os.environ.get("LOCAL_WORKSPACE_DIR") or _default_local_workspace()
                )
                scheduled = schedule_incremental_warm(
                    local_dir=local_dir or "",
                    token=os.environ.get("GITHUB_TOKEN") or "",
                    health_refresh_token=health_rt,
                    force_schedule=True,
                )
                self._send_json(
                    {
                        "ok": True,
                        "scheduled": scheduled,
                        "incremental": True,
                        "force_refresh": False,
                        "interval_sec": warm_interval_sec(),
                        "user_id": warm_uid,
                        "health_token": bool(health_rt),
                    }
                )
            except Exception as e:  # noqa: BLE001
                self._send_json({"ok": False, "error": str(e)}, status=500)
            return
        if parsed.path == "/api/sleep_battery":
            # Machine-friendly: IoT post-sunset bedroom dim. No browser session
            # required when service token or loopback (see _service_auth_ok).
            client_host = (self.client_address or ("", 0))[0]
            user = _session_user_from_headers(self.headers)
            if _auth_required() and not user and not _service_auth_ok(
                self.headers, client_host
            ):
                self._send_json(service_auth_denied("IoT"), status=401)
                return
            try:
                data = load_dashboard_data(force_refresh=False)
                bat = data.get("sleep_battery") or {}
                if not isinstance(bat, dict):
                    bat = {}
                self._send_json(
                    {
                        "ok": True,
                        **bat,
                        "pct_charged": bat.get("pct_charged"),
                        "empty_at": bat.get("empty_at"),
                        "mode": bat.get("mode"),
                        "summary": bat.get("summary"),
                    }
                )
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=500)
            return
        if parsed.path == "/api/day_constraints":
            # Machine-friendly: Orchestra 15m poke. Same loopback / service-token
            # path as /api/sleep_battery (see _service_auth_ok). Writes
            # fitness/data/day_constraints.json via load_dashboard_data.
            client_host = (self.client_address or ("", 0))[0]
            user = _session_user_from_headers(self.headers)
            if _auth_required() and not user and not _service_auth_ok(
                self.headers, client_host
            ):
                self._send_json(service_auth_denied("Orchestra"), status=401)
                return
            try:
                uid = user.get("user_id") if user else None
                data = load_dashboard_data(force_refresh=False, user_id=uid)
                pkt = data.get("day_constraints")
                if not isinstance(pkt, dict):
                    pkt = export_day_constraints_from_dashboard(
                        data,
                        workspace=os.environ.get("LOCAL_WORKSPACE_DIR")
                        or _default_local_workspace()
                        or None,
                        write=True,
                    )
                    pkt = {k: v for k, v in pkt.items() if not str(k).startswith("_")}
                self._send_json({"ok": True, "day_constraints": pkt})
            except Exception as e:  # noqa: BLE001
                self._send_json({"ok": False, "error": str(e)}, status=500)
            return
        if parsed.path == "/api/agent/grocery":
            # Same FITDASH_AGENT_TOKEN as the read API. Read-only: no stock,
            # cart, hold, or food-log writes.
            from rt_dashboard.recipe_week import respond_agent_grocery

            try:
                status, body = respond_agent_grocery(self.headers, parsed.query or "")
            except Exception:
                status, body = 500, {"ok": False, "error": "grocery_failed"}
            self._send_json(body, status=status)
            return
        if parsed.path == "/api/agent/coaching_targets":
            # Same FITDASH_AGENT_TOKEN as the read API. No session or loopback bypass.
            from rt_dashboard.coaching_targets import respond_get

            try:
                status, body = respond_get(self.headers, parsed.query or "")
            except Exception:
                status, body = 500, {"ok": False, "error": "coaching_targets_failed"}
            self._send_json(body, status=status)
            return
        if parsed.path.startswith("/api/agent/") and parsed.path[len("/api/agent/"):].strip("/") in AGENT_READ_SECTIONS:
            # Token-locked read-only agent API (slice 1). FITDASH_AGENT_TOKEN
            # only: no loopback or session bypass. Never writes or generates.
            from rt_dashboard.agent_read import Loaders, respond_agent_read
            from rt_dashboard.agent_read import agent_targets_uid as _agent_targets_uid
            from rt_dashboard.dashboard_cache import load_health_cache

            section = parsed.path[len("/api/agent/"):].strip("/")
            try:
                status, body = respond_agent_read(
                    section,
                    self.headers,
                    parsed.query or "",
                    Loaders(
                        dashboard=lambda: load_dashboard_data(
                            force_refresh=False, user_id=_agent_targets_uid() or None
                        ),
                        health_fetched_at=lambda: load_health_cache()[1],
                    ),
                )
                self._send_json(body, status=status)
            except Exception as e:  # noqa: BLE001
                self._send_json(
                    {"ok": False, "error": "agent_read_failed", "message": type(e).__name__},
                    status=500,
                )
            return
        if parsed.path in (
            "/api/agent/sleep_history",
            "/api/agent/workout_plans",
            "/api/agent/labs",
        ):
            # Read-only Life Quest inputs. Same FITDASH_AGENT_TOKEN gate as
            # the other agent sections. Never writes FitDash stores.
            from rt_dashboard.agent_read import (
                agent_read_gate,
                agent_targets_uid,
                build_sleep_history,
                parse_range,
            )
            from rt_dashboard.dashboard_cache import load_health_cache

            denied = agent_read_gate(self.headers)
            if denied:
                self._send_json(denied, status=401)
                return
            try:
                if parsed.path == "/api/agent/labs":
                    from rt_dashboard.labs_store import load_labs

                    labs = load_labs(user_id=agent_targets_uid() or "")
                    self._send_json({"ok": True, "read_only": True, "labs": labs})
                    return
                data = load_dashboard_data(
                    force_refresh=False, user_id=agent_targets_uid() or None
                )
                today = str((data.get("meta") or {}).get("local_today") or "")[:10]
                rng, err = parse_range(parsed.query or "", today or "1970-01-01")
                if err:
                    self._send_json({"ok": False, "error": "bad_range", "message": err}, status=400)
                    return
                if parsed.path == "/api/agent/sleep_history":
                    body, as_of = build_sleep_history(data, rng, None)
                    self._send_json({"ok": True, "read_only": True, "as_of": as_of, "data": body})
                    return
                from datetime import date as _date, timedelta as _timedelta
                from rt_dashboard.workout_plan_store import load_last_good_workout_plan

                uid = agent_targets_uid() or "default"
                start = _date.fromisoformat(rng[0])
                end = _date.fromisoformat(rng[1])
                plans = []
                day = start
                while day <= end:
                    plan = load_last_good_workout_plan(uid, day.isoformat())
                    if plan:
                        plans.append({"date": day.isoformat(), "plan": plan})
                    day += _timedelta(days=1)
                self._send_json(
                    {"ok": True, "read_only": True, "data": {"from": rng[0], "to": rng[1], "plans": plans}}
                )
            except Exception as e:  # noqa: BLE001
                self._send_json(
                    {"ok": False, "error": "agent_read_failed", "message": type(e).__name__},
                    status=500,
                )
            return
        if parsed.path == "/api/agent/steps_history":
            # Steps chart (plan 2026-10-26): read-only daily steps, 7d rolling,
            # Mon-Sun weeks matching the coach card. Same principals as coach_card.
            client_host = (self.client_address or ("", 0))[0]
            user = _session_user_from_headers(self.headers)
            principal = agent_today_principal(self.headers, client_host, session_user=user)
            if _auth_required() and principal == "deny":
                self._send_json(_agent_read_denied(self.headers), status=401)
                return
            try:
                from rt_dashboard.agent_read import agent_targets_uid
                from rt_dashboard.steps_history import steps_history_response
                from rt_dashboard.timeutil import local_today_iso

                uid = (user.get("user_id") if user else None) or agent_targets_uid() or None
                today = local_today_iso()
                from rt_dashboard.steps_history import parse_params

                _p, _err = parse_params(parsed.query or "", today)
                if _err:
                    self._send_json(_err, status=400)
                    return
                data = load_dashboard_data(force_refresh=False, user_id=uid)
                status, body = steps_history_response(data, parsed.query or "", today=today)
                self._send_json(body, status=status)
            except Exception as e:  # noqa: BLE001
                self._send_json({"ok": False, "error": type(e).__name__}, status=500)
            return
        if parsed.path in ("/api/agent/phase", "/api/agent/coach_card"):
            client_host = (self.client_address or ("", 0))[0]
            user = _session_user_from_headers(self.headers)
            principal = agent_today_principal(
                self.headers, client_host, session_user=user
            )
            if _auth_required() and principal == "deny":
                self._send_json(_agent_read_denied(self.headers), status=401)
                return
            try:
                from rt_dashboard.agent_read import agent_targets_uid
                from rt_dashboard.cut_coach import (
                    agent_coach_card_body,
                    agent_phase_body,
                    optional_as_of,
                )

                as_of = optional_as_of(parsed.query or "")
                uid = (user.get("user_id") if user else None) or agent_targets_uid() or None
                data = load_dashboard_data(force_refresh=False, user_id=uid)
                if parsed.path == "/api/agent/phase":
                    self._send_json(agent_phase_body(data, as_of=as_of))
                else:
                    self._send_json(agent_coach_card_body(data, as_of=as_of))
            except ValueError as e:
                self._send_json(
                    {"ok": False, "error": "bad_request", "message": str(e)},
                    status=400,
                )
            except Exception as e:  # noqa: BLE001
                self._send_json(
                    {"ok": False, "error": type(e).__name__}, status=500
                )
            return
        if parsed.path == "/api/agent/today":
            # Machine-friendly Today + week brief. Loopback and
            # FITDASH_SERVICE_TOKEN may auto-generate a SuperGrok plan when
            # the letter stamps, it is not rest, and the store is empty.
            # FITDASH_AGENT_TOKEN (#1295) is 200 from a non-loopback host and
            # overlays the stored plan. It does not generate or persist.
            # No invented ml / loads / sessions / AZM / intake / sleep / lifts.
            client_host = (self.client_address or ("", 0))[0]
            user = _session_user_from_headers(self.headers)
            principal = agent_today_principal(
                self.headers, client_host, session_user=user
            )
            if _auth_required() and principal == "deny":
                self._send_json(_agent_read_denied(self.headers), status=401)
                return
            try:
                from rt_dashboard.agent_read import agent_targets_uid

                # Cookie-less agents read Chris's tenant (same row Coach writes),
                # not the legacy ``default`` row.
                uid = (user.get("user_id") if user else None) or agent_targets_uid() or None
                self._send_json(
                    load_agent_today_response(
                        uid,
                        headers=self.headers,
                        query=parsed.query or "",
                        read_only=(principal == "agent"),
                    )
                )
            except Exception as e:  # noqa: BLE001
                self._send_json({"ok": False, "error": str(e)}, status=500)
            return
        if parsed.path == "/api/lifequest":
            user = self._require_user()
            if user is None and _auth_required():
                return
            try:
                uid = (user or {}).get("user_id") or ""
                from rt_dashboard.lifequest import build_lifequest_view

                self._send_json({"ok": True, "lifequest": build_lifequest_view(str(uid or ""))})
            except Exception as e:  # noqa: BLE001
                self._send_json({"ok": False, "error": str(e)}, status=500)
            return
        if parsed.path == "/api/hsa":
            user = self._require_user()
            if user is None and _auth_required():
                return
            try:
                uid = (user or {}).get("user_id") or ""
                from rt_dashboard.hsa import build_hsa_view
                from rt_dashboard.dashboard_cache import load_health_cache

                snap, _at, _meta = load_health_cache()
                steps = list(getattr(snap, "steps", None) or []) if snap else []
                self._send_json(
                    {
                        "ok": True,
                        "hsa": build_hsa_view(
                            load_hsa(str(uid)),
                            steps=steps,
                            user_id=str(uid),
                        ),
                    }
                )
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=500)
            return
        if parsed.path == "/api/training-log.pdf":
            user = self._require_user()
            if user is None and _auth_required():
                return
            try:
                uid = user.get("user_id") if user else None
                sessions, _source, error, _client = pull_merged_sessions(user_id=uid)
                from rt_dashboard.training_log_pdf import (
                    training_log_from_store,
                    write_pdf_response,
                )

                status, body = training_log_from_store(
                    sessions,
                    parsed.query or "",
                    store_error=str(error or ""),
                )
                if status == 200 and isinstance(body.get("pdf"), (bytes, bytearray)):
                    write_pdf_response(
                        self,
                        bytes(body["pdf"]),
                        str(body.get("filename") or "fitdash-training-log.pdf"),
                    )
                else:
                    self._send_json(body, status=status)
            except Exception as e:  # noqa: BLE001
                self._send_json(
                    {
                        "ok": False,
                        "error": "training_log_pdf_failed",
                        "message": str(e) or type(e).__name__,
                    },
                    status=500,
                )
            return
        if parsed.path == "/api/trends/export":
            # Read-only chart window. Same house token as /api/agent/today.
            # A presented token that does not match is 401 even on loopback.
            client_host = (self.client_address or ("", 0))[0]
            user = _session_user_from_headers(self.headers)
            denied = trends_export_gate(
                self.headers,
                client_host,
                session_ok=bool(user),
                auth_required=_auth_required(),
            )
            if denied:
                self._send_json(denied, status=401)
                return
            try:
                from rt_dashboard.trends_export import respond_trends_export

                uid = user.get("user_id") if user else None
                data = load_dashboard_data(force_refresh=False, user_id=uid)
                store = data.get("workout_store") if isinstance(data.get("workout_store"), dict) else {}
                goals = store.get("goals") if isinstance(store.get("goals"), dict) else None
                baro = data.get("phase_barometer") if isinstance(data.get("phase_barometer"), dict) else {}
                status, body = respond_trends_export(
                    self.headers,
                    parsed.query or "",
                    data.get("health") or {},
                    sessions=data.get("sessions") or [],
                    goals=goals,
                    phase=baro.get("phase"),
                )
                self._send_json(body, status=status)
            except Exception as e:  # noqa: BLE001
                self._send_json(
                    {
                        "ok": False,
                        "error": "trends_export_failed",
                        "message": str(e) or type(e).__name__,
                        "alert": "fitdash_trends_health",
                    },
                    status=500,
                )
            return
        if parsed.path == "/api/dashboard":
            user = self._require_user()
            if user is None and _auth_required():
                return
            try:
                qs = parse_qs(parsed.query or "")
                force = (qs.get("refresh") or qs.get("force") or ["0"])[0].lower() in (
                    "1",
                    "true",
                    "yes",
                )
                uid = user.get("user_id") if user else None
                data = load_dashboard_data(force_refresh=force, user_id=uid)
                # #1430: Today renders the same chosen plan as /api/agent/today
                # and the quest board. read_only: no SuperGrok call on a read.
                try:
                    data = _overlay_agent_workout(
                        data,
                        uid,
                        headers=self.headers,
                        query=parsed.query or "",
                        read_only=True,
                        pin=True,
                    )
                except Exception as e:  # noqa: BLE001
                    _log.warning("dashboard plan overlay failed: %s", e)
                    try:
                        data = _fallback_logged_day_overlay(data, uid)
                    except Exception as fe:  # noqa: BLE001
                        _log.warning("dashboard plan fallback failed: %s", fe)
                # Quests were previewed from the local planner before this
                # overlay. Rebuild them from the plan Today is about to show
                # so a rotation pick (Cable Crunch) cannot disagree with it.
                try:
                    _refresh_dashboard_quests(data)
                except Exception as e:  # noqa: BLE001
                    _log.warning("dashboard quest refresh failed: %s", e)
                self._send_json(data)
            except Exception as e:
                self._send_json({"error": str(e)}, status=500)
            return
        if parsed.path == "/api/daily-tasks":
            user = self._require_user()
            if user is None and _auth_required():
                return
            try:
                uid = user.get("user_id") if user else None
                data = load_dashboard_data(force_refresh=False, user_id=uid)
                # Same plan source as /api/agent/today plan_exercises (#1304).
                data = _overlay_agent_workout(
                    data, uid, headers=self.headers, query=parsed.query or ""
                )
                today = ((data.get("coach") or {}).get("today")) or {}
                from rt_dashboard.daily_plan_tasks import ensure_daily_tasks
                from rt_dashboard.timeutil import local_today_iso

                day = today.get("date") or local_today_iso()
                bat = data.get("sleep_battery") or (data.get("recovery") or {}).get(
                    "sleep_battery"
                )
                from rt_dashboard.turso_http import keepalive_scope

                with keepalive_scope():
                    result = ensure_daily_tasks(
                        today,
                        day=day,
                        sleep_battery=bat if isinstance(bat, dict) else None,
                        user_id=str(uid) if uid else None,
                    )
                # Quest board only. A full memo drop made the following
                # /api/dashboard rebuild the whole payload.
                patch_daily_tasks_memo(uid, result)
                self._send_json({"ok": True, "daily_tasks": result})
            except Exception as e:  # noqa: BLE001
                self._send_json({"ok": False, "error": str(e)}, status=500)
            return
        if parsed.path == "/api/restock":
            from api.workout._util import restock_list_body

            status, body = restock_list_body(
                getattr(self, "headers", {}),
                client_host=(self.client_address or ("", 0))[0],
            )
            self._send_json(body, status=status)
            return
        if parsed.path == "/api/sessions":
            user = self._require_user()
            if user is None and _auth_required():
                return
            try:
                uid = user.get("user_id") if user else None
                data = load_dashboard_data(force_refresh=False, user_id=uid)
                self._send_json(
                    {
                        "sessions": data.get("sessions", []),
                        "meta": data.get("meta"),
                    }
                )
            except Exception as e:
                self._send_json({"error": str(e)}, status=500)
            return
        if parsed.path == "/api/nutrition":
            user = self._require_user()
            if user is None and _auth_required():
                return
            try:
                uid = user.get("user_id") if user else None
                data = load_dashboard_data(force_refresh=False, user_id=uid)
                self._send_json(data.get("nutrition_store") or {})
            except Exception as e:
                self._send_json({"error": str(e)}, status=500)
            return
        if parsed.path == "/api/recipes/weeks":
            user = self._require_user()
            if user is None and _auth_required():
                return
            try:
                from rt_dashboard.recipe_week import respond_week_list

                uid = (user or {}).get("user_id") or ""
                status, body = respond_week_list(str(uid))
                self._send_json(body, status=status)
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=500)
            return
        if parsed.path == "/api/recipes/week":
            user = self._require_user()
            if user is None and _auth_required():
                return
            try:
                from rt_dashboard.recipe_week import respond_week

                uid = (user or {}).get("user_id") or ""
                status, body = respond_week(str(uid), method="GET", query=parsed.query or "")
                self._send_json(body, status=status)
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=500)
            return
        if parsed.path == "/api/recipes/import":
            user = self._require_user()
            if user is None and _auth_required():
                return
            try:
                from rt_dashboard.recipe_import import respond_get

                uid = (user or {}).get("user_id") or ""
                import_id = (parse_qs(parsed.query).get("id") or [""])[0]
                if not str(import_id).strip():
                    self._send_json({"ok": False, "error": "id required"}, status=400)
                    return
                status, body = respond_get(str(uid), str(import_id))
                self._send_json(body, status=status)
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=500)
            return
        if parsed.path == "/api/recipes":
            user = self._require_user()
            if user is None and _auth_required():
                return
            try:
                from rt_dashboard.recipe_store import get_recipe, list_recipes

                uid = (user or {}).get("user_id") or ""
                data = load_dashboard_data(force_refresh=False, user_id=uid)
                inventory = (data.get("nutrition_store") or {}).get("inventory")
                rid = (parse_qs(parsed.query).get("id") or [""])[0]
                if rid:
                    rec = get_recipe(str(uid), str(rid), inventory=inventory)
                    if not rec:
                        self._send_json({"ok": False, "error": "not_found"}, status=404)
                        return
                    self._send_json({"ok": True, "recipe": rec})
                    return
                recipes, src = list_recipes(str(uid), inventory=inventory)
                self._send_json({"ok": True, "recipes": recipes, "source": src})
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=500)
            return
        # All remaining /api/* GETs require auth when FITDASH_REQUIRE_AUTH=1
        if parsed.path.startswith("/api/") and parsed.path not in AUTH_PUBLIC_PATHS:
            user = self._require_user()
            if user is None and _auth_required():
                return
            self._request_user = user  # type: ignore[attr-defined]

        if parsed.path == "/api/cache/status":
            try:
                self._send_json({"ok": True, **cache_status()})
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=500)
            return
        if self._handle_vercel_compat(parsed.path, "GET"):
            return
        if parsed.path == "/api/ask/status":
            try:
                compat = self._vercel_compat_user()
                self._send_json(
                    grok_auth_status(user_id=compat["id"] if compat else None)
                )
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=500)
            return
        if parsed.path == "/api/google-health/auth/status":
            try:
                self._send_json(google_auth_status())
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=500)
            return
        if parsed.path in ("/lifequest", "/lifequest.html"):
            self.path = "/lifequest.html"
            return super().do_GET()
        if parsed.path in ("/", "/index.html"):
            return super().do_GET()
        return super().do_GET()

    def _agent_inventory_item(self, action: str, iid: str) -> None:
        """Agent pantry item CRUD (create / edit / delete one ingredient).

        Same Chris-bound FITDASH_INVENTORY_AGENT_TOKEN principal, row and
        audit-first commit as /api/agent/inventory/stock.
        """
        from urllib.parse import unquote

        from rt_dashboard import agent_write as aw

        denied = aw.agent_write_gate(self.headers)
        if denied:
            self._send_json(denied, status=401)
            return
        iid = unquote(iid or "").strip()
        store = aw.Store(file_client_factory=lambda: build_github_client(for_write=True))
        try:
            if action == "delete":
                status, out = aw.delete_item(self.headers, iid, store)
            else:
                try:
                    body = self._read_json()
                except (ValueError, json.JSONDecodeError):
                    self._send_json({"ok": False, "error": "bad_request", "message": "invalid JSON"}, status=400)
                    return
                if action == "create":
                    status, out = aw.create_item(self.headers, body, store)
                else:
                    status, out = aw.edit_item(self.headers, iid, body, store)
            self._send_json(out, status=status)
        except Exception as e:  # noqa: BLE001
            self._send_json({"ok": False, "error": "agent_write_failed", "message": type(e).__name__}, status=500)

    def _agent_item_path_id(self):
        from urllib.parse import urlparse

        path = urlparse(self.path).path
        if path.startswith("/api/agent/inventory/items/"):
            return path[len("/api/agent/inventory/items/"):]
        return None

    def do_PATCH(self) -> None:  # noqa: N802
        iid = self._agent_item_path_id()
        if iid is None:
            self._send_json({"ok": False, "error": "not_found"}, status=404)
            return
        self._agent_inventory_item("edit", iid)

    def do_DELETE(self) -> None:  # noqa: N802
        iid = self._agent_item_path_id()
        if iid is None:
            self._send_json({"ok": False, "error": "not_found"}, status=404)
            return
        self._agent_inventory_item("delete", iid)

    def do_POST(self) -> None:  # noqa: N802
        # Any write can change the payload. Bump before (no pre-write memo
        # hit) and again after the handler commits: a build that started
        # between the first bump and the commit must not stay cached.
        # Recipe import preview only writes an import draft, so it must not
        # invalidate Today or rebuild nutrition_meal_plan.
        path = urlparse(getattr(self, "path", "") or "").path
        preview_only = path == "/api/recipes/import/preview"
        if not preview_only:
            invalidate_dashboard_memo()
        try:
            self._handle_post()
        finally:
            if not preview_only:
                invalidate_dashboard_memo()

    def _handle_post(self) -> None:
        if try_proxy_api is not None and try_proxy_api(
            self,
            _BACKEND_URL,
            method="POST",
            backend_label=_BACKEND_LABEL,
            frontend=_FRONTEND,
            health_paths=("/api/health", "/api/healthz"),
        ):
            return
        parsed = urlparse(self.path)
        if parsed.path == "/api/training-log.pdf":
            self._send_json({"ok": False, "error": "method_not_allowed"}, status=405)
            return
        if parsed.path == "/api/lifequest":
            self._send_json({"ok": False, "error": "method_not_allowed"}, status=405)
            return
        # Gate all personal POST APIs. Inventory stock also accepts a
        # Chris-bound agent token (not the house FITDASH_SERVICE_TOKEN).
        if parsed.path.startswith("/api/") and parsed.path not in AUTH_PUBLIC_PATHS:
            if parsed.path == "/api/agent/coaching_targets":
                # FITDASH_AGENT_TOKEN is checked in the handler. No session bypass.
                self._request_user = None  # type: ignore[attr-defined]
            elif parsed.path == "/api/agent/inventory/stock" or parsed.path == "/api/agent/inventory/items" \
                    or parsed.path.startswith("/api/agent/inventory/items/"):
                # Token-only: Chris-bound FITDASH_INVENTORY_AGENT_TOKEN, checked
                # in the handler below. No session, loopback or house-token bypass.
                self._request_user = None  # type: ignore[attr-defined]
            elif parsed.path == "/api/agent/generate-plan":
                user = _session_user_from_headers(self.headers)
                client_host = (self.client_address or ("", 0))[0]
                if user:
                    self._request_user = user  # type: ignore[attr-defined]
                elif _service_auth_ok(self.headers, client_host):
                    self._request_user = {  # type: ignore[attr-defined]
                        "user_id": None,
                        "email": "",
                        "display_name": "agent",
                    }
                elif _auth_required():
                    self._send_json(service_auth_denied("generate-plan"), status=401)
                    return
                else:
                    self._request_user = {  # type: ignore[attr-defined]
                        "user_id": None,
                        "email": "",
                        "display_name": "legacy",
                    }
            elif parsed.path == "/api/inventory/stock":
                user = _session_user_from_headers(self.headers)
                if not user:
                    user = inventory_agent_principal(self.headers)
                if user:
                    self._request_user = user  # type: ignore[attr-defined]
                elif _auth_required():
                    self._send_json(inventory_agent_denied(), status=401)
                    return
                else:
                    self._request_user = {  # type: ignore[attr-defined]
                        "user_id": None,
                        "email": "",
                        "display_name": "legacy",
                    }
            else:
                user = self._require_user()
                if user is None and _auth_required():
                    return
                self._request_user = user  # type: ignore[attr-defined]
        if parsed.path == "/api/agent/coaching_targets":
            from rt_dashboard.coaching_targets import respond_set

            try:
                body = self._read_json() if int(self.headers.get("Content-Length") or 0) else {}
            except (ValueError, json.JSONDecodeError):
                self._send_json(
                    {"ok": False, "error": "bad_request", "message": "invalid JSON"},
                    status=400,
                )
                return
            try:
                status, out = respond_set(self.headers, body)
            except Exception:
                status, out = 500, {"ok": False, "error": "coaching_targets_failed"}
            self._send_json(out, status=status)
            return
        if parsed.path == "/api/agent/generate-plan":
            # Vercel rewrote this to /api/ask/plan?_r=agent_generate. Delegate
            # to the same ask/plan handler: signed-in user, else the house
            # tenant for service-token callers. Persists to Turso workout_plan.
            try:
                payload = (
                    self._read_json()
                    if int(self.headers.get("Content-Length") or 0)
                    else {}
                )
                user = self._vercel_compat_user()
                if user is None:
                    from rt_dashboard.agent_plan import house_plan_user_id

                    user = {"id": str(house_plan_user_id()), "email": ""}
                status, body = self._run_ask_plan(user, payload)
                if status == 200 and isinstance(body, dict):
                    workout = body.get("workout") or {}
                    body = {
                        "ok": bool(body.get("ok")),
                        "generated": bool(body.get("ok")),
                        "plan": workout,
                        "workout": workout,
                        "persist": body.get("persist"),
                        "error": body.get("error"),
                        "meal": body.get("meal"),
                        **({"model": body["model"]} if body.get("model") else {}),
                    }
                self._send_json(body, status=status)
            except Exception as e:  # noqa: BLE001
                self._send_json({"ok": False, "error": str(e)}, status=500)
            return
        if self._handle_vercel_compat(parsed.path, "POST"):
            return
        if parsed.path == "/api/google-health/auth/start":
            try:
                body = (
                    self._read_json()
                    if int(self.headers.get("Content-Length") or 0)
                    else {}
                )
                force = bool(body.get("force"))
                result = start_google_auth_flow(force=force)
                status = 200 if result.get("ok") else 400
                self._send_json(result, status=status)
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=500)
            return
        if parsed.path == "/api/workouts/date":
            user = self._require_user()
            if user is None and _auth_required():
                return
            try:
                uid = user.get("user_id") if user else None
                body = self._read_json()
                from rt_dashboard.workout_planner import (
                    next_session_type,
                    ppl_logged_on_day,
                )

                history, _, _, _ = pull_merged_sessions(user_id=uid)
                from_date = str(body.get("from_date") or body.get("date") or "")
                to_date = str(body.get("to_date") or body.get("new_date") or "")
                session_type = str(body.get("session_type") or "")
                dest_occupied = (
                    str(from_date)[:10] != str(to_date)[:10]
                    and find_same_day_session(history, to_date, session_type)
                    is not None
                )
                moved = plan_session_date_move(
                    history,
                    session_type=session_type,
                    from_date=from_date,
                    to_date=to_date,
                    tz_name=str(body.get("tz") or "") or None,
                )
                if workout_use_sqlite():
                    repo = get_workout_repo(user_id=uid) if uid else get_workout_repo()
                    result = repo.relocate_session(moved, from_date)
                else:
                    from rt_dashboard.turso_repo import relocate_session as turso_relocate

                    result = turso_relocate(uid or "default", moved, from_date)
                sessions, source, _err, _gh = pull_merged_sessions(user_id=uid)
                from rt_dashboard.workout_store import load_workspace_goals

                goals, _ = load_workspace_goals()
                old_day = str(from_date or "")[:10]
                self._send_json(
                    {
                        "ok": True,
                        "write": result,
                        "source": source,
                        "session_count": len(sessions),
                        "sessions_head": [s.to_dict() for s in sessions[:5]],
                        "session": moved.to_dict(),
                        "from_date": old_day,
                        "to_date": moved.date,
                        "merged": bool(dest_occupied),
                        "old_day_logged": ppl_logged_on_day(sessions, old_day),
                        "new_day_logged": ppl_logged_on_day(sessions, moved.date),
                        "next_session_type": next_session_type(sessions, goals),
                    }
                )
            except ValueError as e:
                msg = str(e)
                status = 400
                if msg == "session not found":
                    status = 404
                elif msg == "target date already has that session":
                    status = 409
                self._send_json({"ok": False, "error": msg}, status=status)
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=500)
            return
        if parsed.path == "/api/workouts/finish":
            user = self._require_user()
            if user is None and _auth_required():
                return
            try:
                uid = user.get("user_id") if user else None
                body = self._read_json()
                from rt_dashboard.models import Session
                from rt_dashboard.session_work import log_day_from_value

                history, _, _, _ = pull_merged_sessions(user_id=uid)
                tz = str(body.get("tz") or "") or None
                day = log_day_from_value(body.get("date") or "", tz_name=tz)
                st = str(body.get("session_type") or "").lower().strip()
                if st not in ("push", "pull", "legs"):
                    self._send_json(
                        {"ok": False, "error": "session_type must be push, pull, or legs"},
                        status=400,
                    )
                    return
                existing = find_same_day_session(history, day, st)
                if existing is None:
                    existing = Session(date=day, session_type=st, exercises=[])
                session = finalize_logged_session(
                    existing,
                    existing=existing,
                    plan_exercises=body.get("planned_exercises")
                    if isinstance(body.get("planned_exercises"), list)
                    else None,
                    finish=True,
                    week_sessions=history,
                )
                if workout_use_sqlite():
                    repo = get_workout_repo(user_id=uid) if uid else get_workout_repo()
                    result = repo.upsert_session(session)
                else:
                    from rt_dashboard.turso_repo import save_preview_session

                    result = save_preview_session(uid or "default", session)
                self._send_json(
                    {
                        "ok": True,
                        "write": result,
                        "session": session.to_dict(),
                        "status": session.status,
                        "skipped": session.skipped or [],
                    }
                )
            except Exception as e:  # noqa: BLE001
                self._send_json({"ok": False, "error": str(e)}, status=500)
            return
        if parsed.path == "/api/workouts":
            user = self._require_user()
            if user is None and _auth_required():
                return
            try:
                uid = user.get("user_id") if user else None
                body = self._read_json()
                session = parse_log_body(body)
                # Auto-tag PRs from history (prior sessions only), then write.
                history, _, _, _ = pull_merged_sessions(user_id=uid)
                # Same-day guard: a second log on a date that already has a
                # session defaults to that date's letter unless the athlete
                # explicitly picked one.
                from rt_dashboard.workout_log import (
                    same_day_default_session_type,
                    session_type_is_explicit,
                )

                session.session_type = same_day_default_session_type(
                    history,
                    session.date,
                    session.session_type,
                    explicit=session_type_is_explicit(body),
                )
                prior = find_same_day_session(history, session.date, session.session_type)
                submission_id = str(body.get("submission_id") or "").strip()
                if submission_id and prior is not None and prior.submission_id == submission_id:
                    session = prior
                else:
                    session = merge_log_with_history(session, history)
                    session = finalize_logged_session(
                        session,
                        existing=prior,
                        plan_exercises=body.get("planned_exercises")
                        if isinstance(body.get("planned_exercises"), list)
                        else None,
                        submission_id=submission_id,
                        week_sessions=history,
                    )
                weighins = None
                try:
                    snap = GoogleHealthClient().fetch_health(days=90)
                    if not getattr(snap, "error", None):
                        weighins = list(getattr(snap, "weight", None) or [])
                except Exception:  # noqa: BLE001
                    weighins = None
                if weighins is not None:
                    from rt_dashboard.assisted_load import apply_assisted_effective_loads

                    apply_assisted_effective_loads(
                        [session, *list(history or [])], weighins
                    )
                apply_auto_prs(session, history)
                pr_names = [e.name for e in session.exercises if e.is_pr]
                if workout_use_sqlite():
                    repo = get_workout_repo(user_id=uid) if uid else get_workout_repo()
                    result = repo.upsert_session(session)
                    # Optional dual-write to markdown/GitHub for backup
                    if os.environ.get("FITDASH_DUAL_WRITE", "").lower() in (
                        "1",
                        "true",
                        "yes",
                    ):
                        try:
                            gh = build_github_client(for_write=True)
                            result["github"] = gh.append_workout_safe(session)
                        except Exception as e:  # noqa: BLE001
                            result["github_error"] = str(e)
                else:
                    client = build_github_client(for_write=True)
                    result = client.append_workout_safe(session)
                # Reload via merged pull so response matches subsequent GET /api/dashboard
                sessions, source, _err, _gh = pull_merged_sessions(user_id=uid)
                self._send_json(
                    {
                        "ok": True,
                        "write": result,
                        "source": source,
                        "session_count": len(sessions),
                        "sessions_head": [s.to_dict() for s in sessions[:5]],
                        "auto_prs": pr_names,
                        "session": session.to_dict(),
                    }
                )
            except (ValueError, json.JSONDecodeError) as e:
                self._send_json({"ok": False, "error": str(e)}, status=400)
            except GitHubError as e:
                self._send_json(
                    {
                        "ok": False,
                        "error": str(e),
                        "status": e.status,
                        "body": e.body[:2000] if e.body else "",
                    },
                    status=502,
                )
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=500)
            return
        if parsed.path == "/api/workouts/import":
            # Seed/re-import from local fitness/workouts markdown into SQLite.
            user = self._require_user()
            if user is None and _auth_required():
                return
            try:
                uid = user.get("user_id") if user else None
                body = (
                    self._read_json()
                    if int(self.headers.get("Content-Length") or 0)
                    else {}
                )
                replace = bool(body.get("replace"))
                local_dir = os.environ.get("LOCAL_WORKSPACE_DIR") or _default_local_workspace()
                if not local_dir:
                    self._send_json(
                        {"ok": False, "error": "LOCAL_WORKSPACE_DIR not set"},
                        status=400,
                    )
                    return
                repo = get_workout_repo(user_id=uid) if uid else get_workout_repo()
                result = repo.import_from_markdown_dir(local_dir, replace=replace)
                status = 200 if result.get("ok") else 400
                self._send_json(result, status=status)
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=500)
            return
        if parsed.path == "/api/refresh":
            try:
                # Explicit refresh always bypasses remote caches.
                uid = (getattr(self, "_request_user", None) or {}).get("user_id")
                self._send_json(
                    load_dashboard_data(force_refresh=True, user_id=uid)
                )
            except Exception as e:
                self._send_json({"error": str(e)}, status=500)
            return
        if parsed.path in (
            "/api/biomarkers/import",
            "/api/biomarkers/context",
            "/api/biomarkers/delete",
        ):
            try:
                from rt_dashboard.biomarkers_api import handle_post, route_for_path

                ru = getattr(self, "_request_user", None) or {}
                uid = str(ru.get("user_id") or ru.get("id") or "")
                length = int(self.headers.get("Content-Length") or 0)
                if length > MAX_PDF_BYTES * 2:
                    self._send_json({"ok": False, "error": "Upload too large (8 MB PDF max)."}, status=400)
                    return
                body = self._read_json() if length else {}
                status, out = handle_post(route_for_path(parsed.path), body, user_id=uid)
                if status == 200 and (out.get("result") or route_for_path(parsed.path) != "biomarkers_import"):
                    invalidate_dashboard_memo()
                self._send_json(out, status=status)
            except json.JSONDecodeError as e:
                self._send_json({"ok": False, "error": str(e)}, status=400)
            except Exception as e:  # noqa: BLE001
                self._send_json({"ok": False, "error": str(e)}, status=500)
            return
        if parsed.path == "/api/labs/upload":
            try:
                uid = (getattr(self, "_request_user", None) or {}).get("user_id") or ""
                length = int(self.headers.get("Content-Length") or 0)
                if length > MAX_PDF_BYTES * 2:
                    self._send_json(
                        {"ok": False, "error": "Upload too large (8 MB PDF max)."},
                        status=400,
                    )
                    return
                body = self._read_json() if length else {}
                filename = str(body.get("filename") or "lab.pdf")
                b64 = str(body.get("content_base64") or "").strip()
                if not b64:
                    raise ValueError("Missing content_base64.")
                try:
                    raw = base64.b64decode(b64)
                except Exception as e:  # noqa: BLE001
                    raise ValueError(f"Invalid base64: {e}") from e
                panel = parse_lab_pdf(raw, filename=filename)
                labs = save_panel(panel, user_id=str(uid), pdf_bytes=raw)
                markers = panel.get("markers") or {}
                self._send_json(
                    {
                        "ok": True,
                        "panel": panel,
                        "labs": labs,
                        "marker_count": len(markers),
                    }
                )
            except (LabParseError, ValueError, json.JSONDecodeError) as e:
                self._send_json({"ok": False, "error": str(e)}, status=400)
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=500)
            return
        if parsed.path == "/api/labs/delete":
            try:
                uid = (getattr(self, "_request_user", None) or {}).get("user_id") or ""
                body = self._read_json()
                date = str(body.get("date") or "")
                if not date:
                    raise ValueError("date required")
                labs = delete_panel(
                    date=date,
                    lab=str(body.get("lab") or ""),
                    order_id=str(body.get("order_id") or ""),
                    user_id=str(uid),
                )
                self._send_json({"ok": True, "labs": labs})
            except (ValueError, json.JSONDecodeError) as e:
                self._send_json({"ok": False, "error": str(e)}, status=400)
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=500)
            return
        if parsed.path == "/api/inventory/add":
            try:
                body = self._read_json()
                uid = (getattr(self, "_request_user", None) or {}).get("user_id") or ""
                client = build_github_client(for_write=True)
                current, _src = load_preview_inventory(str(uid))
                updated = add_ingredient(current, body)
                write = persist_inventory(
                    updated,
                    str(uid),
                    file_client=client,
                    message=f"nutrition: add/update ingredient {body.get('name', '')}",
                )
                self._send_json(
                    {"ok": True, "inventory": write.get("inventory") or updated, "write": write}
                )
            except (ValueError, json.JSONDecodeError) as e:
                self._send_json({"ok": False, "error": str(e)}, status=400)
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=500)
            return
        if parsed.path == "/api/inventory/update":
            try:
                body = self._read_json()
                uid = (getattr(self, "_request_user", None) or {}).get("user_id") or ""
                client = build_github_client(for_write=True)
                current, _src = load_preview_inventory(str(uid))
                updated = update_ingredient(current, body)
                write = persist_inventory(
                    updated,
                    str(uid),
                    file_client=client,
                    message=f"nutrition: edit ingredient {body.get('id') or body.get('name', '')}",
                )
                self._send_json(
                    {"ok": True, "inventory": write.get("inventory") or updated, "write": write}
                )
            except (ValueError, json.JSONDecodeError) as e:
                self._send_json({"ok": False, "error": str(e)}, status=400)
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=500)
            return
        if parsed.path == "/api/inventory/remove":
            try:
                body = self._read_json()
                uid = (getattr(self, "_request_user", None) or {}).get("user_id") or ""
                client = build_github_client(for_write=True)
                current, _src = load_preview_inventory(str(uid))
                from rt_dashboard.recipe_store import (
                    IngredientInUseError,
                    assert_ingredient_not_in_use,
                    mark_recipes_stale_for_ingredient,
                )

                iid = str(body.get("id") or "").strip()
                force = bool(body.get("force"))
                if iid and not force:
                    try:
                        assert_ingredient_not_in_use(str(uid), iid)
                    except IngredientInUseError as exc:
                        self._send_json(
                            {
                                "ok": False,
                                "error": exc.error_code,
                                "message": str(exc),
                                "recipes": [
                                    {"id": r.get("id"), "name": r.get("name")}
                                    for r in exc.recipes
                                ],
                            },
                            status=409,
                        )
                        return
                if iid and force:
                    mark_recipes_stale_for_ingredient(str(uid), iid)
                updated = remove_ingredient(
                    current,
                    ingredient_id=iid,
                    name=str(body.get("name") or ""),
                )
                write = persist_inventory(
                    updated,
                    str(uid),
                    file_client=client,
                    message=f"nutrition: remove ingredient {body.get('id') or body.get('name')}",
                )
                self._send_json(
                    {"ok": True, "inventory": write.get("inventory") or updated, "write": write}
                )
            except (ValueError, json.JSONDecodeError) as e:
                self._send_json({"ok": False, "error": str(e)}, status=400)
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=500)
            return
        if parsed.path == "/api/agent/inventory/items":
            return self._agent_inventory_item("create", "")
        if parsed.path.startswith("/api/agent/inventory/items/"):
            return self._agent_inventory_item("edit", parsed.path[len("/api/agent/inventory/items/"):])
        if parsed.path == "/api/agent/inventory/stock":
            # Narrow agent pantry write. Chris-bound inventory-agent token;
            # only in_stock / qty on existing items of that user's row.
            from rt_dashboard.agent_write import Store, agent_write_gate, respond_agent_stock_write

            denied = agent_write_gate(self.headers)
            if denied:
                self._send_json(denied, status=401)
                return
            try:
                body = self._read_json()
            except (ValueError, json.JSONDecodeError):
                self._send_json({"ok": False, "error": "bad_request", "message": "invalid JSON"}, status=400)
                return
            try:
                status, out = respond_agent_stock_write(
                    self.headers,
                    body,
                    Store(file_client_factory=lambda: build_github_client(for_write=True)),
                )
                self._send_json(out, status=status)
            except Exception as e:  # noqa: BLE001
                self._send_json(
                    {"ok": False, "error": "agent_write_failed", "message": type(e).__name__},
                    status=500,
                )
            return
        if parsed.path == "/api/inventory/stock":
            try:
                body = self._read_json()
                user = getattr(self, "_request_user", None) or {}
                uid = inventory_session_uid(user)
                if user.get("agent_inventory"):
                    uid = inventory_principal_uid(uid)
                mismatch = account_hint_mismatch(uid, body)
                if mismatch:
                    status, payload = mismatch
                    self._send_json(payload, status=status)
                    return
                client = build_github_client(for_write=True)
                current, _src = load_preview_inventory(str(uid))
                stock = stock_from_write_payload(body)
                updated = set_stock(
                    current,
                    ingredient_id=str(body.get("id") or ""),
                    stock=stock,
                )
                write = persist_inventory(
                    updated,
                    str(uid),
                    file_client=client,
                    message=f"nutrition: stock {stock} {body.get('id')}",
                )
                self._send_json(
                    {
                        "ok": True,
                        "inventory": write.get("inventory") or updated,
                        "write": write,
                        "user_id": uid,
                    }
                )
            except ValueError as e:
                msg = str(e)
                if msg == "inventory user_id required":
                    self._send_json(inventory_agent_denied(), status=401)
                elif msg == "ingredient not found":
                    self._send_json(
                        {"ok": False, "error": "not_found", "message": msg},
                        status=404,
                    )
                else:
                    self._send_json({"ok": False, "error": msg}, status=400)
            except json.JSONDecodeError as e:
                self._send_json({"ok": False, "error": str(e)}, status=400)
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=500)
            return
        if parsed.path == "/api/recipes/week":
            try:
                uid = (getattr(self, "_request_user", None) or {}).get("user_id") or ""
                from rt_dashboard.inventory_store import load_inventory_readonly
                from rt_dashboard.recipe_week import respond_week

                body = self._read_json()
                inventory, _src = load_inventory_readonly(str(uid))
                status, out = respond_week(str(uid), body, method="POST", inventory=inventory)
                self._send_json(out, status=status)
            except json.JSONDecodeError as e:
                self._send_json({"ok": False, "error": str(e)}, status=400)
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=500)
            return
        if parsed.path in ("/api/recipes/import/preview", "/api/recipes/import"):
            raw_len = self.headers.get("Content-Length")
            try:
                length = 0 if raw_len in (None, "") else int(raw_len)
            except (TypeError, ValueError):
                self._send_json({"ok": False, "error": "invalid Content-Length"}, status=400)
                return
            if length < 0:
                self._send_json({"ok": False, "error": "invalid Content-Length"}, status=400)
                return
            from rt_dashboard.recipe_import import MAX_IMPORT_BODY_BYTES, RecipeImportError
            from rt_dashboard.recipe_import_media import MAX_SCREENSHOT_JSON_BYTES

            preview = parsed.path == "/api/recipes/import/preview"
            cap = MAX_SCREENSHOT_JSON_BYTES if preview else MAX_IMPORT_BODY_BYTES
            if length > cap:
                self._send_json(
                    {"ok": False, "error": "body_too_large", "message": "Request body too large."},
                    status=413,
                )
                return
            try:
                uid = (getattr(self, "_request_user", None) or {}).get("user_id") or ""
                if preview:
                    from rt_dashboard.inventory_store import load_inventory_readonly
                    from rt_dashboard.recipe_import import read_preview_request, respond_preview

                    body = read_preview_request(self)
                    inventory, _src = load_inventory_readonly(str(uid))
                    status, out = respond_preview(str(uid), body, inventory=inventory)
                else:
                    from rt_dashboard.inventory_store import load_inventory_readonly
                    from rt_dashboard.recipe_import import respond_save

                    body = self._read_json()
                    inventory, _src = load_inventory_readonly(str(uid))
                    status, out = respond_save(str(uid), body, inventory=inventory)
                self._send_json(out, status=status)
            except RecipeImportError as e:
                self._send_json(
                    {"ok": False, "error": e.error, "message": e.message},
                    status=e.status,
                )
            except json.JSONDecodeError as e:
                self._send_json({"ok": False, "error": str(e)}, status=400)
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=500)
            return
        if parsed.path == "/api/recipes":
            try:
                body = self._read_json()
                uid = (getattr(self, "_request_user", None) or {}).get("user_id") or ""
                from rt_dashboard.recipe_store import upsert_recipe

                inventory, _src = load_preview_inventory(str(uid))
                saved = upsert_recipe(str(uid), body, inventory=inventory)
                self._send_json({"ok": True, "recipe": saved})
            except ValueError as e:
                self._send_json({"ok": False, "error": str(e)}, status=400)
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=500)
            return
        if parsed.path == "/api/recipes/delete":
            try:
                body = self._read_json()
                uid = (getattr(self, "_request_user", None) or {}).get("user_id") or ""
                from rt_dashboard.recipe_store import delete_recipe

                delete_recipe(str(uid), str(body.get("id") or ""))
                self._send_json({"ok": True})
            except ValueError as e:
                self._send_json({"ok": False, "error": str(e)}, status=400)
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=500)
            return
        if parsed.path == "/api/recipes/log":
            try:
                body = self._read_json()
                uid = (getattr(self, "_request_user", None) or {}).get("user_id") or ""
                from rt_dashboard.recipe_store import log_recipe_servings
                from rt_dashboard.timeutil import local_today_iso as _today

                inventory, _src = load_preview_inventory(str(uid))
                entry = log_recipe_servings(
                    str(uid),
                    str(body.get("recipe_id") or body.get("id") or ""),
                    float(body.get("servings") or 0),
                    day=str(body.get("date") or _today()),
                    inventory=inventory,
                )
                self._send_json({"ok": True, "log": entry})
            except ValueError as e:
                self._send_json({"ok": False, "error": str(e)}, status=400)
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=500)
            return
        if parsed.path == "/api/recipes/batch":
            try:
                body = self._read_json()
                uid = (getattr(self, "_request_user", None) or {}).get("user_id") or ""
                from rt_dashboard.recipe_planner import cooked_batch
                from rt_dashboard.recipe_store import get_recipe

                inventory, _src = load_preview_inventory(str(uid))
                recipe = get_recipe(str(uid), str(body.get("recipe_id") or body.get("id") or ""), inventory)
                if not recipe:
                    self._send_json({"ok": False, "error": "recipe not found"}, status=404)
                    return
                updated = cooked_batch(inventory, recipe, float(body.get("servings") or 1))
                from rt_dashboard.inventory_store import persist_inventory_result

                write = persist_inventory_result(
                    updated, str(uid), message="nutrition: cooked batch"
                )
                if not write.get("ok"):
                    self._send_json(
                        {
                            "ok": False,
                            "error": write.get("error") or "inventory persist failed",
                            "recipe_id": recipe.get("id"),
                        },
                        status=500,
                    )
                    return
                self._send_json(
                    {
                        "ok": True,
                        "inventory": write.get("inventory") or updated,
                        "recipe_id": recipe.get("id"),
                    }
                )
            except ValueError as e:
                self._send_json({"ok": False, "error": str(e)}, status=400)
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=500)
            return
        if parsed.path == "/api/meal-plan/swap":
            try:
                body = self._read_json()
                uid = (getattr(self, "_request_user", None) or {}).get("user_id") or ""
                from rt_dashboard.recipe_planner import swap_recipe_slot
                from rt_dashboard.recipe_store import list_recipes, seed_nourish_recipes

                inventory, _src = load_preview_inventory(str(uid))
                try:
                    seed_nourish_recipes(str(uid), inventory)
                except Exception:
                    pass
                recipes, _sot = list_recipes(str(uid), inventory)
                meals = body.get("meals") or []
                plan = swap_recipe_slot(
                    inventory,
                    body.get("targets") or {},
                    body.get("consumed") or {},
                    recipes,
                    meals,
                    int(body.get("slot") if body.get("slot") is not None else body.get("slot_index") or 0),
                    now=local_now(),
                    tz_name=local_tz_name(),
                    workout_window=body.get("workout_window"),
                )
                if not plan:
                    self._send_json({"ok": False, "error": "no alternate recipe"}, status=409)
                    return
                self._send_json({"ok": True, "plan": plan})
            except ValueError as e:
                self._send_json({"ok": False, "error": str(e)}, status=400)
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=500)
            return
        if parsed.path == "/api/meal-plan/grocery":
            try:
                body = self._read_json() if int(self.headers.get("Content-Length") or 0) else {}
                uid = (getattr(self, "_request_user", None) or {}).get("user_id") or ""
                from rt_dashboard.grocery_list import grocery_http

                result = grocery_http(str(uid), body)
                status = 200 if result.get("ok") else 500
                self._send_json(result, status=status)
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=500)
            return
        if parsed.path == "/api/hsa":
            try:
                body = self._read_json() if int(self.headers.get("Content-Length") or 0) else {}
                uid = (getattr(self, "_request_user", None) or {}).get("user_id") or ""
                action = str(body.get("action") or "save").strip().lower()
                store = load_hsa(str(uid))
                imported = None
                if action in ("save", "settings"):
                    store = apply_settings(store, body)
                elif action in ("add_entry", "add"):
                    kind = str(body.get("kind") or "")
                    entry = body.get("entry") if isinstance(body.get("entry"), dict) else body
                    store = upsert_entry(store, kind, entry)
                elif action in ("delete_entry", "delete"):
                    store = delete_entry(
                        store,
                        str(body.get("kind") or ""),
                        str(body.get("id") or body.get("entry_id") or ""),
                    )
                elif action in ("import_csv", "import"):
                    store, imported = apply_csv(
                        store, str(body.get("csv") or body.get("csv_text") or "")
                    )
                else:
                    self._send_json(
                        {"ok": False, "error": "unknown_action", "action": action},
                        status=400,
                    )
                    return
                saved = save_hsa(store, str(uid))
                from rt_dashboard.hsa import build_hsa_view
                from rt_dashboard.dashboard_cache import load_health_cache

                snap, _at, _meta = load_health_cache()
                steps = list(getattr(snap, "steps", None) or []) if snap else []
                result = {
                    "ok": True,
                    "action": action,
                    "hsa": build_hsa_view(saved, steps=steps, user_id=str(uid)),
                }
                if imported is not None:
                    result["imported"] = imported
                self._send_json(result)
            except ValueError as e:
                self._send_json({"ok": False, "error": str(e)}, status=400)
            except (json.JSONDecodeError,) as e:
                self._send_json({"ok": False, "error": str(e)}, status=400)
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=500)
            return
        if parsed.path == "/api/phase-barometer":
            try:
                body = self._read_json()
                uid = (getattr(self, "_request_user", None) or {}).get("user_id")
                action = str(body.get("action") or "").strip().lower()
                if action == "dismiss":
                    store = dismiss_banner(user_id=uid)
                    self._send_json(
                        {
                            "ok": True,
                            "action": "dismiss",
                            "dismiss_banner_until": store.get("dismiss_banner_until"),
                        }
                    )
                    return
                if action == "undismiss":
                    from rt_dashboard.phase_barometer import undismiss_banner

                    store = undismiss_banner(user_id=uid)
                    self._send_json(
                        {
                            "ok": True,
                            "action": "undismiss",
                            "dismiss_banner_until": store.get("dismiss_banner_until"),
                        }
                    )
                    return
                if action == "switch_phase":
                    client = build_github_client(for_write=True)
                    raw_phase = body.get("phase") or body.get("next_phase") or "slow_bulk"
                    current, _src = load_preview_targets(str(uid or ""))
                    base = dict(current or {})
                    base["phase"] = raw_phase
                    updated = update_targets(base)
                    stuck, err, write, persisted = applied_targets_write(
                        updated,
                        str(uid or ""),
                        file_client=client,
                        message=f"nutrition: switch phase to {updated.get('phase')}",
                    )
                    result = {
                        "ok": stuck,
                        "action": "switch_phase",
                        "targets": persisted,
                        "write": write,
                    }
                    if not stuck:
                        result["error"] = err
                        self._send_json(result, status=502)
                        return
                    try:
                        from body_fat_phase import record_manual_flip

                        record_manual_flip(
                            previous=current,
                            updated=persisted,
                            user_id=str(uid or ""),
                        )
                    except Exception:
                        logging.getLogger("fitdash.bf_phase").exception(
                            "manual phase flip log failed"
                        )
                    self._send_json(result)
                    return
                if action == "dismiss_bf_banner":
                    from body_fat_phase import dismiss_bf_banner

                    dismissed = dismiss_bf_banner(user_id=str(uid or ""))
                    self._send_json(
                        {"ok": True, "action": "dismiss_bf_banner", **dismissed}
                    )
                    return
                self._send_json(
                    {"ok": False, "error": "unknown_action", "action": action},
                    status=400,
                )
            except (ValueError, json.JSONDecodeError) as e:
                self._send_json({"ok": False, "error": str(e)}, status=400)
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=500)
            return
        if parsed.path == "/api/targets":
            try:
                body = self._read_json()
                client = build_github_client(for_write=True)
                uid = (getattr(self, "_request_user", None) or {}).get("user_id")
                if body.get("apply_coach"):
                    result = _apply_coach_targets(client, user_id=uid)
                    if result.get("ok"):
                        status = 200
                    elif "write" in result:
                        status = 502
                    else:
                        status = 400
                    self._send_json(result, status=status)
                    return
                updated = update_targets(body)
                stuck, err, write, persisted = applied_targets_write(
                    updated,
                    str(uid or ""),
                    file_client=client,
                    message="nutrition: update daily macro targets",
                )
                result = {"ok": stuck, "targets": persisted, "write": write}
                if not stuck:
                    result["error"] = err
                    self._send_json(result, status=502)
                    return
                self._send_json(result)
            except (ValueError, json.JSONDecodeError) as e:
                logging.getLogger("fitdash.targets").exception(
                    "POST /api/targets failed"
                )
                self._send_json({"ok": False, "error": str(e)}, status=400)
            except Exception as e:
                logging.getLogger("fitdash.targets").exception(
                    "POST /api/targets failed"
                )
                self._send_json({"ok": False, "error": str(e)}, status=500)
            return
        if parsed.path == "/api/ask":
            try:
                body = self._read_json()
                question = str(body.get("question") or body.get("q") or "").strip()
                history = body.get("history") if isinstance(body.get("history"), list) else []
                model = body.get("model")
                # Local coach actions (stock / targets / refresh plans) — no model call.
                # Pass chat history so "apply those recommendations" can reuse numbers.
                uid = (getattr(self, "_request_user", None) or {}).get("user_id")
                action = try_parse_coach_action(question, history=history)
                if action:
                    act_result = _execute_coach_action(action, user_id=uid)
                    self._send_json(
                        {
                            "ok": True,
                            "answer": format_action_reply(act_result),
                            "model": "local-coach-actions",
                            "auth_source": "local",
                            "action": act_result,
                            "context_chars": 0,
                            "session_count": 0,
                        }
                    )
                    return
                # Never force remote Health on Ask — use disk cache + local lifts.
                dashboard = load_dashboard_data(force_refresh=False, user_id=uid)
                result = ask_about_dashboard(
                    question,
                    dashboard,
                    history=history,
                    model=str(model).strip() if model else None,
                    user_id=uid,
                )
                self._send_json({"ok": True, **result})
            except GrokAskError as e:
                from rt_dashboard.ai_planner import quota_client_error

                quota = quota_client_error(e)
                if quota:
                    self._send_json(quota["body"], status=int(quota["status"]))
                    return
                if e.status in (400, 401, 403, 404):
                    status = e.status
                else:
                    status = 502
                self._send_json(
                    {
                        "ok": False,
                        "error": str(e),
                        "status": e.status,
                        "body": (e.body or "")[:1500],
                        "auth": grok_auth_status(),
                    },
                    status=status,
                )
            except (ValueError, json.JSONDecodeError) as e:
                self._send_json({"ok": False, "error": str(e)}, status=400)
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=500)
            return
        if parsed.path in (
            "/api/restock/cart",
            "/api/restock/retry",
            "/api/restock/confirm",
        ):
            from api.workout._util import (
                restock_cart_body,
                restock_confirm_body,
                restock_retry_body,
            )

            payload = self._read_json()
            host = (self.client_address or ("", 0))[0]
            headers = getattr(self, "headers", {})
            if parsed.path == "/api/restock/cart":
                status, body = restock_cart_body(headers, payload, "POST", host)
            elif parsed.path == "/api/restock/retry":
                status, body = restock_retry_body(headers, payload, "POST", host)
            else:
                status, body = restock_confirm_body(headers, payload, "POST", host)
            self._send_json(body, status=status)
            return
        if parsed.path == "/api/daily-tasks/complete":
            try:
                body = self._read_json()
                list_id = str(body.get("list_id") or "").strip()
                task_id = str(body.get("task_id") or "").strip()
                completed = body.get("completed", True)
                if isinstance(completed, str):
                    completed = completed.lower() in ("1", "true", "yes")
                parent_id = body.get("parent_id")
                parent_id = str(parent_id).strip() if parent_id else None
                sibling_all_done = body.get("sibling_all_done")
                from rt_dashboard.daily_plan_tasks import complete_leaf

                result = complete_leaf(
                    list_id,
                    task_id,
                    completed=bool(completed),
                    parent_id=parent_id,
                    sibling_all_done=sibling_all_done
                    if sibling_all_done is None
                    else bool(sibling_all_done),
                    group=str(body.get("group") or "").strip() or None,
                    slug=str(body.get("slug") or "").strip() or None,
                    date=str(body.get("quest_day") or body.get("date") or "").strip()[:10] or None,
                    title=str(body.get("title") or "").strip() or None,
                )
                if result.get("ok"):
                    from rt_dashboard.quest_inventory_stock import (
                        attach_shopping_quest_stock,
                    )
                    from rt_dashboard.quest_workout_log import (
                        attach_lift_quest_log,
                        quest_log_context,
                    )

                    uid = (
                        (getattr(self, "_request_user", None) or {}).get("user_id")
                        or (getattr(self, "_request_user", None) or {}).get("id")
                        or "default"
                    )
                    headers = {k: v for k, v in self.headers.items()}
                    day, sessions, today_workout = quest_log_context(
                        str(uid), body, headers=headers, completed=bool(completed)
                    )
                    result = attach_lift_quest_log(
                        result,
                        body,
                        bool(completed),
                        user_id=str(uid),
                        sessions=sessions,
                        today=day,
                        today_workout=today_workout,
                        headers=headers,
                        use_server_clock=True,
                    )
                    result = attach_shopping_quest_stock(
                        result,
                        body,
                        bool(completed),
                        user_id=str(uid),
                    )
                status = 200 if result.get("ok") else 400
                self._send_json(result, status=status)
            except Exception as e:  # noqa: BLE001
                self._send_json({"ok": False, "error": str(e)}, status=500)
            return

        if parsed.path == "/api/meal-plan/generate":
            try:
                body = self._read_json() if int(self.headers.get("Content-Length") or 0) else {}
                uid = (getattr(self, "_request_user", None) or {}).get("user_id")
                data = load_dashboard_data(force_refresh=False, user_id=uid)
                store = data.get("nutrition_store") or {}
                health = data.get("health") or {}
                # Prefer live consumed from dashboard nutrition days
                from rt_dashboard.models import NutritionDay

                from rt_dashboard.models import FoodLogEntry

                nutrition_days = [
                    NutritionDay(
                        date=n["date"],
                        calories=n.get("calories"),
                        protein_g=n.get("protein_g"),
                        carbs_g=n.get("carbs_g"),
                        fat_g=n.get("fat_g"),
                        nutrients=n.get("nutrients") or {},
                        source=n.get("source") or "google_health",
                    )
                    for n in (health.get("nutrition") or [])
                ]
                food_entries = [
                    FoodLogEntry(
                        date=str(f.get("date") or ""),
                        name=str(f.get("name") or "Logged food"),
                        calories=f.get("calories"),
                        protein_g=f.get("protein_g"),
                        carbs_g=f.get("carbs_g"),
                        fat_g=f.get("fat_g"),
                        meal_type=f.get("meal_type"),
                        serving_label=f.get("serving_label"),
                        time=f.get("time"),
                        nutrients=f.get("nutrients") or {},
                        source=f.get("source") or "google_health",
                    )
                    for f in (health.get("food_logs") or [])
                    if isinstance(f, dict) and f.get("date")
                ]
                # Prefer store's already-serialized today logs when present
                today_logs = store.get("food_logs_today") or food_logs_for_day(
                    food_entries
                )
                consumed = today_consumed_from_nutrition(
                    nutrition_days, food_logs=food_entries
                )
                # allow override for testing
                if body.get("consumed"):
                    consumed.update({k: float(body["consumed"][k]) for k in body["consumed"] if k in consumed})
                bat = data.get("sleep_battery") or (data.get("recovery") or {}).get(
                    "sleep_battery"
                )
                # Meal-slot bounds, not the 7:00 AM–11:00 PM calendar-day pace window.
                win = (data.get("calorie_bars") or {}).get("meal_window") or {}
                rec = ((data.get("coach") or {}).get("nutrition_targets") or {}).get(
                    "recommended"
                )
                plan = generate_meal_plan(
                    store.get("inventory") or {"ingredients": []},
                    store.get("targets") or {},
                    consumed,
                    food_logs_today=today_logs,
                    now=local_now(),
                    tz_name=local_tz_name(),
                    window_start=win.get("window_start") or body.get("window_start"),
                    window_end=win.get("window_end") or body.get("window_end"),
                    eat_slots=body.get("eat_slots") or body.get("slots"),
                    sleep_battery=bat if isinstance(bat, dict) else None,
                    recommended_targets=rec,
                    food_logs=food_entries,
                    sleep_intervals=health.get("sleep_intervals") or [],
                    user_id=str(uid or "") or None,
                    workout_window=body.get("workout_window"),
                    recipe_logs=store.get("recipe_logs_today") or [],
                )
                from rt_dashboard.meal_plan_store import resolve_dashboard_meal_plan
                from rt_dashboard.timeutil import local_today_iso as _local_today_iso

                day_key = str(
                    (data.get("nutrition_day") or {}).get("day_id")
                    or (data.get("meta") or {}).get("local_today")
                    or _local_today_iso()
                )
                plan = resolve_dashboard_meal_plan(
                    str(uid or ""),
                    day_key,
                    plan,
                    store.get("inventory") or {"ingredients": []},
                )
                from rt_dashboard.recipe_store import overlay_recipes_on_nutrition

                overlay = overlay_recipes_on_nutrition(
                    user_id=str(uid or ""),
                    day=day_key,
                    inventory=store.get("inventory") or {"ingredients": []},
                    meal_plan=plan,
                    consumed=consumed,
                    food_logs_today=today_logs,
                )
                self._send_json({"ok": True, "plan": overlay.get("meal_plan") or plan})
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=500)
            return
        if parsed.path == "/api/workout-plan/generate":
            # Vercel rewrote this to /api/ask/plan?_r=generate (SuperGrok plan,
            # persisted to Turso workout_plan). Same here; no built-in planner.
            try:
                payload = (
                    self._read_json()
                    if int(self.headers.get("Content-Length") or 0)
                    else {}
                )
                status, body = self._run_ask_plan(self._vercel_compat_user(), payload)
                if status == 200 and isinstance(body, dict):
                    plan = body.get("workout")
                    body = {
                        "ok": True,
                        "plan": plan if isinstance(plan, dict) else {},
                        "error": body.get("error"),
                        "meal": body.get("meal"),
                        "persist": body.get("persist"),
                    }
                self._send_json(body, status=status)
            except Exception as e:  # noqa: BLE001
                self._send_json({"ok": False, "error": str(e)}, status=500)
            return
        if parsed.path == "/api/workout/goals":
            try:
                body = self._read_json()
                client = build_github_client(for_write=True)
                updated = update_goals(body)
                write = write_goals(
                    client, updated, message="workout: update training goals"
                )
                self._send_json({"ok": True, "goals": updated, "write": write})
            except (ValueError, json.JSONDecodeError) as e:
                self._send_json({"ok": False, "error": str(e)}, status=400)
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=500)
            return
        if parsed.path == "/api/workout/exercise":
            try:
                body = self._read_json()
                uid = (getattr(self, "_request_user", None) or {}).get("user_id") or ""
                result = add_library_movement(str(uid), body)
                self._send_json({"ok": True, **result})
            except (ValueError, json.JSONDecodeError) as e:
                self._send_json({"ok": False, "error": str(e)}, status=400)
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=500)
            return
        if parsed.path == "/api/muscle-suggestions":
            try:
                body = self._read_json()
                uid = (getattr(self, "_request_user", None) or {}).get("user_id") or ""
                data = load_dashboard_data(force_refresh=False, user_id=uid or None)
                from rt_dashboard.equipment_store import save_preview_equipment
                from rt_dashboard.muscle_suggestions import commit_from_dashboard

                result = commit_from_dashboard(str(uid or ""), body, data)
                equipment = result.get("equipment")
                if equipment is not None:
                    try:
                        result["equipment"] = save_preview_equipment(equipment, str(uid or ""))
                        result["write"] = {"ok": True, "source": "turso"}
                    except RuntimeError as exc:
                        if "turso env missing" not in str(exc):
                            raise
                        result["write"] = {
                            "ok": False,
                            "source": "unpersisted",
                            "error": "turso env missing",
                        }
                        result["message"] = (
                            str(result.get("message") or "Updated").rstrip(".")
                            + ". Shown on this page. Not saved — Turso is off."
                        )
                result.pop("state", None)
                self._send_json(result)
            except (ValueError, json.JSONDecodeError) as e:
                self._send_json({"ok": False, "error": str(e)}, status=400)
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=500)
            return
        if parsed.path == "/api/equipment/add":
            try:
                body = self._read_json()
                uid = (getattr(self, "_request_user", None) or {}).get("user_id") or ""
                current, _src = load_preview_equipment(str(uid))
                updated = add_equipment_item(current, body)
                saved = save_preview_equipment(updated, str(uid))
                self._send_json(
                    {
                        "ok": True,
                        "equipment": saved,
                        "write": {"ok": True, "source": "turso"},
                    }
                )
            except ValueError as e:
                self._send_json({"ok": False, "error": str(e)}, status=400)
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=500)
            return
        if parsed.path == "/api/equipment/update":
            try:
                body = self._read_json()
                uid = (getattr(self, "_request_user", None) or {}).get("user_id") or ""
                current, _src = load_preview_equipment(str(uid))
                updated = update_equipment_item(current, body)
                saved = save_preview_equipment(updated, str(uid))
                self._send_json(
                    {
                        "ok": True,
                        "equipment": saved,
                        "write": {"ok": True, "source": "turso"},
                    }
                )
            except ValueError as e:
                self._send_json({"ok": False, "error": str(e)}, status=400)
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=500)
            return
        if parsed.path == "/api/equipment/remove":
            try:
                body = self._read_json()
                uid = (getattr(self, "_request_user", None) or {}).get("user_id") or ""
                current, _src = load_preview_equipment(str(uid))
                updated = remove_equipment_item(
                    current,
                    equipment_id=str(body.get("id") or ""),
                    tag=str(body.get("tag") or ""),
                    name=str(body.get("name") or ""),
                )
                saved = save_preview_equipment(updated, str(uid))
                self._send_json(
                    {
                        "ok": True,
                        "equipment": saved,
                        "write": {"ok": True, "source": "turso"},
                    }
                )
            except ValueError as e:
                self._send_json({"ok": False, "error": str(e)}, status=400)
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=500)
            return
        if parsed.path == "/api/workout/exercise/available":
            try:
                body = self._read_json()
                eid = str(body.get("id") or "").strip()
                if not eid:
                    raise ValueError("exercise id required")
                want = bool(body.get("available", True))
                uid = (getattr(self, "_request_user", None) or {}).get("user_id") or ""
                client = build_github_client(for_write=False)
                store = load_catalog_and_goals(client)
                custom, _custom_src = load_custom_movements(str(uid))
                universe = merge_custom_universe(store.get("catalog") or {}, custom)
                match = None
                for raw in universe.get("exercises") or []:
                    if isinstance(raw, dict) and str(raw.get("id") or "") == eid:
                        match = raw
                        break
                if not match:
                    raise ValueError("exercise not found")
                if want and (
                    match.get("retired") is True or match.get("selectable") is False
                ):
                    raise ValueError("exercise is retired and cannot be selected")
                if want:
                    from rt_dashboard.workout_planner import (
                        movement_feasible,
                        normalize_exercise,
                    )

                    equipment, _src = load_preview_equipment(str(uid))
                    if not movement_feasible(normalize_exercise(match), equipment):
                        raise ValueError(
                            "exercise needs equipment that is not in the inventory"
                        )
                overlay, _src = load_library_overlay(str(uid))
                updated_ov = set_library_available(overlay, eid, want)
                saved = save_library_overlay(updated_ov, str(uid))
                catalog = apply_library_overlay(universe, saved)
                self._send_json(
                    {
                        "ok": True,
                        "catalog": catalog,
                        "library": saved,
                        "write": {"ok": True, "source": "turso"},
                    }
                )
            except (ValueError, json.JSONDecodeError) as e:
                self._send_json({"ok": False, "error": str(e)}, status=400)
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=500)
            return
        self._send_json({"error": "not found"}, status=404)


def _parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    """CLI aligned with monorepo Pi deploy units (host/port/no-browser/local)."""
    parser = argparse.ArgumentParser(description="FitDash resistance training dashboard")
    parser.add_argument(
        "port_positional",
        nargs="?",
        type=int,
        default=None,
        help="Listen port (legacy positional; prefer --port)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help=f"Listen port (default {DEFAULT_PORT} or $PORT)",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Bind address (default 127.0.0.1; use 0.0.0.0 on Pi / LAN)",
    )
    parser.add_argument(
        "--local",
        action="store_true",
        help="Force full local stack on this host (Pi unit flag; no remote API proxy)",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Do not open a browser tab (always true for systemd)",
    )
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> None:
    args = _parse_args(argv)
    port = args.port if args.port is not None else (
        args.port_positional if args.port_positional is not None else DEFAULT_PORT
    )
    host = str(args.host or "127.0.0.1")
    # Ensure static exists
    STATIC_DIR.mkdir(parents=True, exist_ok=True)
    global _PAYLOAD_MEMO_ENABLED, _TODAY_WARM_ARMED
    _PAYLOAD_MEMO_ENABLED = True
    _TODAY_WARM_ARMED = True
    from rt_dashboard.background_refresh import (
        register_today_warmer,
        set_today_refresh_wait,
    )

    register_today_warmer(warm_agent_today)
    set_today_refresh_wait(today_refresh_wait_sec)
    register_after_health_refresh(refresh_memoized_payloads)
    server = ThreadingHTTPServer((host, int(port)), DashboardHandler)
    display_host = "127.0.0.1" if host in ("0.0.0.0", "") else host
    print(f"FitDash listening on http://{display_host}:{port}/", flush=True)
    if host == "0.0.0.0":
        print(f"LAN bind: 0.0.0.0:{port} (reachable on LAN / Tailscale)", flush=True)
    print(f"API: http://{display_host}:{port}/api/dashboard", flush=True)
    if args.local:
        print("mode → local full stack (UI + API on this process)", flush=True)
    # --no-browser: intentional no-op for FitDash (never auto-opens a browser)
    _ = args.no_browser
    local_dir = os.environ.get("LOCAL_WORKSPACE_DIR") or _default_local_workspace()
    if start_warm_loop(
        local_dir=local_dir or "",
        token=os.environ.get("GITHUB_TOKEN") or "",
    ):
        print(
            f"warm loop → incremental Health + Hidrate every {warm_interval_sec():.0f}s",
            flush=True,
        )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down.", flush=True)
        server.shutdown()


if __name__ == "__main__":
    main()
