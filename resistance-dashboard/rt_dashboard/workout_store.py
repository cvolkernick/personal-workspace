"""Load/save exercise catalog + training goals (local workspace / GitHub)."""

from __future__ import annotations

import hashlib
import json
import logging
from copy import deepcopy
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .github_client import GitHubLiftClient
from .nutrition_store import read_nutrition_file, write_nutrition_file
from .workout_planner import (
    CATALOG_PATH,
    DEFAULT_CATALOG,
    GOALS_PATH,
    default_catalog,
    default_goals,
    load_json_file,
    normalize_goals,
)


def _workspace_file_candidates(rel: str) -> list:
    """Repo-root SoT first, then the Vercel-bundled copy under resistance-dashboard/."""
    here = Path(__file__).resolve()
    rel_path = Path(rel)
    ordered = []
    # rt_dashboard/workout_store.py → parents[2] = repo root
    if len(here.parents) >= 3:
        ordered.append(here.parents[2] / rel_path)
    # parents[1] = resistance-dashboard (Vercel project root)
    if len(here.parents) >= 2:
        ordered.append(here.parents[1] / rel_path)
    cwd = Path.cwd().resolve()
    ordered.append(cwd / rel_path)
    for parent in cwd.parents:
        ordered.append(parent / rel_path)
    seen = set()
    out = []
    for cand in ordered:
        try:
            resolved = cand.resolve()
        except OSError:
            continue
        if resolved not in seen:
            seen.add(resolved)
            out.append(resolved)
    return out


_LOG = logging.getLogger("fitdash.workout_store")


def _exercise_rows(catalog: Any) -> List[dict]:
    rows = catalog.get("exercises") if isinstance(catalog, dict) else None
    if not isinstance(rows, list):
        return []
    return [r for r in rows if isinstance(r, dict)]


def catalog_available_count(catalog: Any) -> int:
    return sum(1 for r in _exercise_rows(catalog) if r.get("available") is True)


def catalog_source_info(
    catalog: Any, *, kind: str, path: str, digest: str
) -> Dict[str, Any]:
    """Path/kind plus counts for the plan payload and /api/health."""
    return {
        "kind": kind,
        "source": kind,
        "path": path,
        "rows": len(_exercise_rows(catalog)),
        "available": catalog_available_count(catalog),
        "md5": digest,
    }


def iter_bundled_catalog_paths() -> List[Path]:
    """App-tree copy first (resistance-dashboard / ~/apps/fitdash), then repo root."""
    here = Path(__file__).resolve()
    ordered: List[Path] = []
    if len(here.parents) >= 2:
        ordered.append(here.parents[1] / CATALOG_PATH)
    if len(here.parents) >= 3:
        ordered.append(here.parents[2] / CATALOG_PATH)
    seen = set()
    out: List[Path] = []
    for cand in ordered:
        try:
            resolved = cand.resolve()
        except OSError:
            continue
        if resolved in seen:
            continue
        seen.add(resolved)
        out.append(resolved)
    return out


def read_bundled_catalog(
    bundled_path: Optional[Path] = None,
) -> Optional[Tuple[dict, Path, str]]:
    """Return (catalog, path, md5) from the deployed/app-tree catalog, if present."""
    paths = [Path(bundled_path)] if bundled_path is not None else iter_bundled_catalog_paths()
    for path in paths:
        if not path.is_file():
            continue
        raw_bytes = path.read_bytes()
        try:
            raw = json.loads(raw_bytes.decode("utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            continue
        if isinstance(raw, dict) and _exercise_rows(raw):
            return raw, path, hashlib.md5(raw_bytes).hexdigest()
    return None


def catalog_source_health_fields() -> Dict[str, Any]:
    """Cheap /api/health snapshot. File read only; no GitHub, no Turso."""
    bundled = read_bundled_catalog()
    if not bundled:
        info = {
            "kind": "missing",
            "source": "missing",
            "path": CATALOG_PATH,
            "rows": 0,
            "available": 0,
            "md5": "",
        }
        return {"sources": {"catalog": info}}
    catalog, path, digest = bundled
    return {
        "sources": {
            "catalog": catalog_source_info(
                catalog, kind="bundled", path=str(path), digest=digest
            )
        }
    }


def load_workspace_goals() -> Tuple[dict, str]:
    """Read fitness/exercises/goals.json (same file Pi uses).

    Vercel Root Directory is resistance-dashboard/, so a byte-identical copy
    ships at resistance-dashboard/fitness/exercises/goals.json (includeFiles).
    Source is GOALS_PATH when the file is found, else "default".
    """
    for path in _workspace_file_candidates(GOALS_PATH):
        if not path.is_file():
            continue
        raw = load_json_file(path, {})
        if not raw:
            continue
        return normalize_goals(raw), GOALS_PATH
    return normalize_goals(default_goals()), "default"


def load_workspace_catalog() -> Tuple[dict, str]:
    """Read fitness/exercises/catalog.json (universe; available=true is the library).

    Same SoT-then-bundle walk as targets.json / goals.json.
    Source is CATALOG_PATH when the file is found, else "default".
    """
    for path in _workspace_file_candidates(CATALOG_PATH):
        if not path.is_file():
            continue
        raw = load_json_file(path, {})
        if not isinstance(raw, dict) or not raw:
            continue
        if not isinstance(raw.get("exercises"), list):
            raw = {**raw, "exercises": []}
        return raw, CATALOG_PATH
    return dict(DEFAULT_CATALOG), "default"



def apply_goals_volume_caps(catalog: dict, goals: dict) -> dict:
    """Catalog supplies names/movements. Set caps come from goals, never default_sets=3.

    Blind-wiring catalog default_sets=3 is junk volume (DeanT 4–8 / default_hard_sets).
    """
    from .workout_planner import normalize_goals

    goals = normalize_goals(goals if isinstance(goals, dict) else None)
    hard = max(1, int(goals.get("default_hard_sets") or 2))
    out = deepcopy(catalog) if isinstance(catalog, dict) else {"exercises": []}
    for ex in out.get("exercises") or []:
        if not isinstance(ex, dict):
            continue
        ex["default_sets"] = hard
        ex["volume_from"] = "goals"
    return out


def catalog_names(catalog: Optional[dict]) -> List[str]:
    names: List[str] = []
    for ex in ((catalog or {}).get("exercises") or []):
        if isinstance(ex, dict) and ex.get("name"):
            names.append(str(ex["name"]))
    return names


def flatten_logged_exercise(ex: dict) -> dict:
    """Ask/planner pack: name + weight/sets/reps (nested Turso sets flattened)."""
    raw_sets = ex.get("sets")
    slim = []
    if isinstance(raw_sets, list):
        for st in raw_sets[:8]:
            if not isinstance(st, dict):
                continue
            item = {
                "weight_lbs": st.get("weight_lbs"),
                "sets": st.get("sets"),
                "reps": st.get("reps"),
            }
            for key in (
                "assistance_lbs",
                "effective_load_lbs",
                "effective_load_source",
                "weighin_days_away",
            ):
                if st.get(key) is not None:
                    item[key] = st[key]
            slim.append(item)
    weight = ex.get("weight_lbs") or ex.get("best_working_weight")
    reps = ex.get("reps")
    nsets = raw_sets if not isinstance(raw_sets, list) else None
    if slim:
        if weight is None:
            weight = slim[0].get("weight_lbs")
        if reps is None:
            reps = slim[0].get("reps")
        if nsets is None:
            try:
                nsets = sum(int(st.get("sets") or 1) for st in slim)
            except (TypeError, ValueError):
                nsets = len(slim)
    out = {
        "name": ex.get("name"),
        "weight_lbs": weight,
        "sets": slim or nsets,
        "reps": reps,
        "volume": ex.get("volume"),
    }
    for key in (
        "assistance_lbs",
        "effective_load_lbs",
        "effective_load_source",
        "weighin_days_away",
    ):
        if ex.get(key) is not None:
            out[key] = ex[key]
    return out


def brief_sessions(sessions: Sequence[Any], limit: int = 5) -> List[dict]:
    out: List[dict] = []
    for s in list(sessions or [])[: max(1, min(5, int(limit)))]:
        d = s.to_dict() if hasattr(s, "to_dict") else (s if isinstance(s, dict) else None)
        if not isinstance(d, dict):
            continue
        from .models import is_zero_volume_status_log

        exercises = [
            flatten_logged_exercise(ex)
            for ex in (d.get("exercises") or [])[:12]
            if isinstance(ex, dict) and not is_zero_volume_status_log(ex)
        ]
        out.append(
            {
                "date": d.get("date"),
                "session_type": d.get("session_type") or d.get("type"),
                "exercises": exercises,
                "total_volume": d.get("volume") or d.get("total_volume"),
            }
        )
    return out


def next_session_brief(sessions: Sequence[Any], goals: dict) -> Dict[str, Any]:
    """One-line next PPL slot from rotation + last logged session. Not a plan."""
    from .workout_planner import (
        last_session_type,
        next_session_type,
        normalize_goals,
        session_date_of,
        session_type_of,
    )

    goals = normalize_goals(goals if isinstance(goals, dict) else None)
    next_st = next_session_type(sessions, goals)
    last_st = last_session_type(sessions)
    last_date = None
    ppl = [
        s
        for s in (sessions or [])
        if session_type_of(s) in ("push", "pull", "legs")
    ]
    if ppl:
        last_date = max(session_date_of(s) for s in ppl) or None
    if last_st and last_date:
        line = f"Next session: {next_st.upper()} (PPL after last {last_st} on {last_date})"
    elif last_st:
        line = f"Next session: {next_st.upper()} (PPL after last {last_st})"
    else:
        line = f"Next session: {next_st.upper()} (PPL rotation)"
    return {
        "next_session_type": next_st,
        "last_session_type": last_st,
        "last_session_date": last_date,
        "line": line,
    }


def _rotation_set(goals: Optional[dict]) -> bool:
    rot = (goals or {}).get("rotation") if isinstance(goals, dict) else None
    return isinstance(rot, list) and bool(rot)


def slim_training_continuity(
    sessions: Sequence[Any],
    *,
    as_of: Optional[str] = None,
) -> Dict[str, Any]:
    """Public continuity card: phase, days_since, summary (+ banner extras)."""
    from .workout_planner import days_since_last_session, training_continuity

    full = training_continuity(days_since_last_session(sessions or [], as_of=as_of))
    return {
        "phase": full.get("phase"),
        "days_since": full.get("days_since"),
        "summary": full.get("summary"),
        "label": full.get("label"),
        "load_cut_pct": full.get("load_cut_pct"),
        "volume_band_scale": full.get("volume_band_scale"),
        "allow_load_progression": full.get("allow_load_progression"),
    }


def stamp_today_session(
    workout: Optional[dict],
    sessions: Sequence[Any],
    goals: Optional[dict],
    recovery: Optional[dict] = None,
    *,
    as_of: Optional[str] = None,
    fill_rest: bool = True,
    next_st_override: Optional[str] = None,
    train_parent_completed: bool = False,
    last_wake_at: Optional[str] = None,
    now: Optional[Any] = None,
    training_objective: Optional[dict] = None,
) -> dict:
    """Hybrid Today fill: session_type + continuity. Never invent exercises.

    session_type comes from next_session_type when goals.rotation is set;
    null only if goals/rotation are missing. Rest gate may fill a rest-day
    slot (is_rest_day + session_type=rest) while keeping next_session_type.

    If a PPL session already closed in the current wake (or on civil
    ``as_of`` when last_wake is unknown), pin today's letter to that
    session and skip the rest gate. A partial log (no close stamp) keeps
    ``next_session_type`` on today's letter. A persisted close rolls
    ``next_session_type`` with ``next_letter_after`` (#951) while
    ``session_type`` stays the letter that closed. Parent complete alone
    must not pin the next wake. Same-wake parent complete also advances
    next_session_type.
    """
    from .timeutil import local_today_iso
    from .training_day import (
        closed_ppl_for_planning,
        day_complete_for_planning,
        frozen_plan_remainder,
        last_wake_from,
        planning_window_sessions,
        ppl_logged_for_planning,
        remainder_is_history,
        remainder_public,
    )
    from .workout_planner import (
        next_letter_after,
        next_session_type,
        normalize_goals,
    )

    plan = dict(workout) if isinstance(workout, dict) else {}
    continuity = slim_training_continuity(sessions, as_of=as_of)
    plan["training_continuity"] = continuity
    ctx = dict(plan.get("context") or {})
    ctx["training_continuity"] = continuity
    ctx["days_since_last"] = continuity.get("days_since")
    day = str(as_of or local_today_iso())[:10]
    wake = last_wake_from(recovery=recovery, last_wake_at=last_wake_at)
    if not isinstance(training_objective, dict):
        saved_objective = plan.get("training_objective")
        if not isinstance(saved_objective, dict):
            saved_objective = ctx.get("training_objective")
        training_objective = saved_objective if isinstance(saved_objective, dict) else None
    from .session_work import session_plan_objective

    snap = session_plan_objective(sessions or [], day=day)
    if snap:
        training_objective = snap

    logged = ppl_logged_for_planning(
        sessions or [],
        as_of=day,
        last_wake_at=wake,
        now=now,
    )
    window = planning_window_sessions(
        sessions or [],
        as_of=day,
        last_wake_at=wake,
        now=now,
    )
    remainder = frozen_plan_remainder(training_objective, window)
    if remainder_is_history(window, day, remainder):
        # #1304: the window is last night's session, closed before civil
        # midnight of the plan day. Its frozen remainder is history and must
        # not keep the letter open: the plan day rolls to the next letter.
        remainder = None
        training_objective = None
    closed = closed_ppl_for_planning(
        sessions or [],
        as_of=day,
        last_wake_at=wake,
        now=now,
        training_objective=training_objective,
    )
    day_complete = day_complete_for_planning(
        train_parent_completed,
        ppl_logged_today=logged,
        last_wake_at=wake,
        as_of=day,
        now=now,
        remainder_open=bool(remainder is not None and not remainder["done"]),
    )
    public = remainder_public(remainder)
    if public is not None:
        plan["remainder"] = public
        plan["training_objective"] = training_objective
        ctx["remainder"] = public
        ctx["training_objective"] = training_objective
    norms = normalize_goals(goals) if _rotation_set(goals) else {}
    rollover = bool(closed) or day_complete

    next_st = None
    override = str(next_st_override or "").strip().lower()
    today_pin = None
    if logged and not rollover:
        next_st = logged
    elif rollover:
        pin = closed or logged or str(plan.get("session_type") or "").lower()
        if pin not in ("push", "pull", "legs") and _rotation_set(goals):
            pin = next_session_type(sessions or [], norms)
        if pin in ("push", "pull", "legs"):
            today_pin = pin
            next_st = next_letter_after(pin, norms)
        elif override:
            next_st = override
        elif _rotation_set(goals):
            next_st = next_session_type(sessions or [], norms)
    elif override:
        next_st = override
    elif _rotation_set(goals):
        next_st = next_session_type(sessions or [], norms)
    plan["next_session_type"] = next_st
    ctx["next_session_type"] = next_st
    if closed:
        plan["session_closed_today"] = True
        ctx["session_closed_today"] = True
        plan["ppl_logged_today"] = closed
        ctx["ppl_logged_today"] = closed
        plan["session_type"] = closed
        plan["is_rest_day"] = False
        plan["already_trained_today"] = True
        ctx["already_trained_today"] = True
        plan["context"] = ctx
        if "exercises" not in plan:
            plan["exercises"] = []
        return _stamp_progress(plan, sessions, training_objective, day)
    if logged:
        plan["ppl_logged_today"] = logged
        ctx["ppl_logged_today"] = logged
        if plan.get("session_type") in (None, "", "rest"):
            plan["session_type"] = logged
        plan["is_rest_day"] = False
        plan["already_trained_today"] = bool(day_complete)
        ctx["already_trained_today"] = bool(day_complete)
        plan["context"] = ctx
        if "exercises" not in plan:
            plan["exercises"] = []
        return _stamp_progress(plan, sessions, training_objective, day)
    if day_complete:
        if today_pin and plan.get("session_type") in (None, "", "rest"):
            plan["session_type"] = today_pin
        plan["already_trained_today"] = True
        ctx["already_trained_today"] = True
        plan["is_rest_day"] = False
        plan["context"] = ctx
        if "exercises" not in plan:
            plan["exercises"] = []
        return _stamp_progress(plan, sessions, training_objective, day)
    if plan.get("session_type") in (None, ""):
        plan["session_type"] = next_st
    plan["already_trained_today"] = False
    ctx["already_trained_today"] = False
    plan["context"] = ctx

    if "exercises" not in plan:
        plan["exercises"] = []

    plan = apply_rest_gate(plan, goals if isinstance(goals, dict) else {}, recovery or {})
    # progress is attached on the way out; rest gate may replace fields first
    gate = plan.get("rest_gate") or {}
    if fill_rest and gate.get("force_rest"):
        plan["is_rest_day"] = True
        plan["session_type"] = "rest"
        reason = gate.get("reason")
        if reason and (plan.get("empty") or not (plan.get("message") or "").strip()):
            plan["message"] = reason
        elif reason and "below threshold" not in str(plan.get("message") or ""):
            plan["message"] = reason
    return _stamp_progress(plan, sessions, training_objective, day)


def _stamp_progress(plan, sessions, objective, day):
    """In-progress copy for the coach card, e.g. '3 of 6 exercises'."""
    from .session_work import workout_progress

    if not isinstance(plan, dict):
        return plan
    letter = str(plan.get("ppl_logged_today") or plan.get("session_type") or "").lower()
    prog = None
    for session in sessions or []:
        st = str(getattr(session, "session_type", None) or (session.get("session_type") if isinstance(session, dict) else "") or "").lower()
        sday = str(getattr(session, "date", None) or (session.get("date") if isinstance(session, dict) else "") or "")[:10]
        if sday and sday != str(day or "")[:10]:
            continue
        if letter in ("push", "pull", "legs") and st and st != letter:
            continue
        hit = workout_progress(
            session,
            objective or getattr(session, "plan_objective", None) or (session.get("plan_objective") if isinstance(session, dict) else None),
        )
        if hit:
            prog = hit
            break
    if prog:
        plan["workout_progress"] = prog
        ctx = plan.get("context")
        if isinstance(ctx, dict):
            ctx["workout_progress"] = prog
    return plan


def build_training_pack(
    goals: dict,
    catalog: dict,
    sessions: Sequence[Any],
    *,
    next_brief: Optional[dict] = None,
    limit: int = 5,
) -> Dict[str, Any]:
    """Ask/dashboard pack: goals + last 3–5 sessions + catalog names + next slot."""
    brief = next_brief or next_session_brief(sessions, goals)
    return {
        "goals": goals,
        "sessions": brief_sessions(sessions, limit=limit),
        "catalog_names": catalog_names(catalog),
        "next_session_type": brief.get("next_session_type"),
        "next_session_line": brief.get("line"),
    }


def rest_gate(
    goals: dict,
    recovery: Optional[dict],
    *,
    sparse: Optional[bool] = None,
) -> Dict[str, Any]:
    """Force rest when score < goals.rest_if_recovery_below AND data is not sparse.

    Caution 30–39 still rests (threshold is 40, not the Needs Rest label < 30).
    Sparse sleep (missing logs looking like low recovery) must not trigger rest.
    """
    goals = normalize_goals(goals if isinstance(goals, dict) else None)
    threshold = int(goals.get("rest_if_recovery_below") or 40)
    rec = recovery if isinstance(recovery, dict) else {}
    if sparse is None:
        sparse = bool(rec.get("sparse"))
    score = rec.get("score")
    try:
        score_f = float(score) if score is not None else None
    except (TypeError, ValueError):
        score_f = None
    inputs = rec.get("inputs") if isinstance(rec.get("inputs"), dict) else {}
    rhr_under = bool(rec.get("rhr_under_recovered") or inputs.get("rhr_under_recovered"))
    rhr_delta = rec.get("rhr_delta_bpm")
    if rhr_delta is None:
        rhr_delta = inputs.get("rhr_delta_bpm")
    try:
        rhr_delta_f = float(rhr_delta) if rhr_delta is not None else None
    except (TypeError, ValueError):
        rhr_delta_f = None
    # +8 bpm vs personal median is a rest-day flag even when sleep is sparse.
    rhr_rest = rhr_under and rhr_delta_f is not None and rhr_delta_f >= 8.0
    score_rest = score_f is not None and score_f < threshold and not bool(sparse)
    force = bool(score_rest or rhr_rest)
    reason = None
    if rhr_rest:
        today_bpm = rec.get("rhr_today_bpm")
        if today_bpm is None:
            today_bpm = inputs.get("rhr_today_bpm")
        baseline = rec.get("rhr_baseline_bpm")
        if baseline is None:
            baseline = inputs.get("rhr_baseline_bpm")
        window = rec.get("rhr_baseline_days") or inputs.get("rhr_baseline_days") or 14
        try:
            today_txt = f"{float(today_bpm):.0f}"
        except (TypeError, ValueError):
            today_txt = "—"
        try:
            base_txt = f"{float(baseline):.0f}"
        except (TypeError, ValueError):
            base_txt = "—"
        reason = (
            f"RHR {today_txt} bpm is +{rhr_delta_f:.0f} vs "
            f"{int(window)}d median {base_txt} — under-recovered. "
            "Suggested rest or light walk/mobility only."
        )
    elif score_rest:
        reason = (
            f"Recovery score {score_f:.0f} is below threshold "
            f"({threshold}). Suggested rest or light walk/mobility only."
        )
    return {
        "force_rest": force,
        "threshold": threshold,
        "score": score_f,
        "sparse": bool(sparse),
        "reason": reason,
        "rhr_under_recovered": rhr_under,
        "rhr_delta_bpm": rhr_delta_f,
    }


def apply_rest_gate(
    workout_plan: Optional[dict],
    goals: dict,
    recovery: Optional[dict],
    *,
    sparse: Optional[bool] = None,
) -> dict:
    """Stamp rest-gate as planner INPUT. Never omit the slot or next PPL.

    Grok may emit a rest day as the plan. That is a plan, not an empty hole.
    """
    gate = rest_gate(goals, recovery, sparse=sparse)
    plan = dict(workout_plan) if isinstance(workout_plan, dict) else {}
    stamp = {
        "force_rest": gate["force_rest"],
        "threshold": gate["threshold"],
        "sparse": gate["sparse"],
        "score": gate["score"],
        "reason": gate.get("reason"),
    }
    plan["rest_gate"] = stamp
    ctx = dict(plan.get("context") or {})
    ctx["rest_gate"] = stamp
    ctx["rest_if_recovery_below"] = gate["threshold"]
    plan["context"] = ctx
    return plan


def load_catalog_and_goals(
    client: GitHubLiftClient,
    *,
    bundled_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Load the exercise catalog and goals.

    Catalog order: bundled app-tree copy, then GitHub (if a token), then the
    local workspace checkout, then the in-code default. A stale
    ``LOCAL_WORKSPACE_DIR`` checkout must not win, even when the client has
    ``prefer_local=True``. Goals stay on the existing prefer-local path
    (workspace-sync treats goals.json as durable user data).
    """
    bundled = read_bundled_catalog(bundled_path)
    catalog: Optional[dict] = None
    kind = "default"
    path_s = "default"
    digest = ""

    if bundled:
        catalog, path, digest = bundled
        kind = "bundled"
        path_s = str(path)
    else:
        # Bundled file missing: GitHub then local, never prefer_local-first.
        catalog, cat_src = read_nutrition_file(
            client,
            CATALOG_PATH,
            default_catalog(),
            prefer_local=False,
        )
        if not _exercise_rows(catalog):
            catalog, cat_src = default_catalog(), "default"
        if cat_src == "github":
            kind = "github"
            path_s = CATALOG_PATH
        elif cat_src in ("local", "local_fallback"):
            kind = "local"
            base = Path(client.local_fallback_dir or "")
            path_s = str(base / CATALOG_PATH) if client.local_fallback_dir else CATALOG_PATH
        else:
            kind = "default"
            path_s = "default"
        digest = hashlib.md5(
            json.dumps(catalog, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest()
        _LOG.warning(
            "catalog fallback source=%s path=%s rows=%s (bundled app-tree catalog missing)",
            kind,
            path_s,
            len(_exercise_rows(catalog)),
        )

    # Prefer the bundled copy when a fallback catalog is thinner.
    if bundled and catalog is not bundled[0]:
        chosen_avail = catalog_available_count(catalog)
        bundled_avail = catalog_available_count(bundled[0])
        if chosen_avail < bundled_avail:
            _LOG.warning(
                "catalog source=%s available=%s is thinner than bundled available=%s; preferring bundled %s",
                kind,
                chosen_avail,
                bundled_avail,
                bundled[1],
            )
            catalog, path, digest = bundled
            kind = "bundled"
            path_s = str(path)
        elif kind != "bundled":
            _LOG.warning(
                "catalog source=%s path=%s; not using bundled %s",
                kind,
                path_s,
                bundled[1],
            )

    goals, goals_src = read_nutrition_file(
        client, GOALS_PATH, normalize_goals(default_goals())
    )
    # Seed goals on first run. Never write the catalog into the local
    # checkout — that is how a stale file starts shadowing the app tree.
    if client.local_fallback_dir:
        goals_path = Path(client.local_fallback_dir) / GOALS_PATH
        if not goals_path.is_file():
            from .workout_planner import save_json_file

            save_json_file(goals_path, normalize_goals(goals))
    if not isinstance(catalog, dict) or not _exercise_rows(catalog):
        catalog = default_catalog()
        kind = "default"
        path_s = "default"
        digest = hashlib.md5(
            json.dumps(catalog, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest()
    return {
        "catalog": catalog,
        "goals": normalize_goals(goals if isinstance(goals, dict) else None),
        "sources": {
            "catalog": catalog_source_info(
                catalog, kind=kind, path=path_s, digest=digest
            ),
            "goals": goals_src,
        },
    }


def write_catalog(client: GitHubLiftClient, catalog: dict, message: str) -> dict:
    return write_nutrition_file(client, CATALOG_PATH, catalog, message=message)


def write_goals(client: GitHubLiftClient, goals: dict, message: str) -> dict:
    return write_nutrition_file(
        client, GOALS_PATH, normalize_goals(goals), message=message
    )
