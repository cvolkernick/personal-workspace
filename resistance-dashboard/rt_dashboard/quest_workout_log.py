"""Quest complete → today's workout log (lift leaves only).

Checking off a training/lift leaf upserts that exercise into today's session.
Non-lift quests (meals, hydration, shopping, sleep, cardio) are ignored. Numbers come
from today's plan or the quest title — never invented. Quest-seeded rows are
not auto-PR tagged. Uncheck removes the row only while it is still unedited.
"""

from __future__ import annotations

import re
from copy import deepcopy
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

from .models import ExerciseEntry, Session, SetEntry, is_planner_status_exercise_name
from .timeutil import local_today_iso

SESSION_TYPES = ("push", "pull", "legs")
SEED_PREFIX = "quest-seeded:"
LIFT_GROUPS = frozenset({"training", "train"})
NON_LIFT_GROUPS = frozenset(
    {"nutrition", "shopping", "sleep", "recovery", "other", "cardio", "hydration"}
)

# Session-level / rest / non-exercise training actions.
_SKIP_TITLE = re.compile(
    r"^(already trained today|complete today|rest day|protect |cover remaining|eat through|eat:|"
    r"cardio|walk · zone 2|hydration —|hydration -|"
    r"sleep —|sleep -|sleep battery)",
    re.I,
)
# Quest titles: "DB Press — 50 lb × 10 reps × 3 sets" and legacy "DB Press (50 lb 3×10)".


def _norm(name: str) -> str:
    return re.sub(r"\s+", " ", (name or "").strip().lower())


def seed_fingerprint(sets: Sequence[SetEntry]) -> str:
    if not sets:
        return f"{SEED_PREFIX}movement"
    parts = []
    for s in sets:
        w = s.weight_lbs
        w_bit = f"{w:g}" if w is not None else ""
        parts.append(f"{w_bit}/{s.sets}/{s.reps}")
    return SEED_PREFIX + ",".join(parts)


def is_unedited_seed(entry: ExerciseEntry) -> bool:
    """True only while the row is still the auto-added, unedited seed."""
    raw = str(getattr(entry, "raw", "") or "")
    flagged = bool(getattr(entry, "quest_seeded", False)) or raw.startswith(
        SEED_PREFIX
    )
    if not flagged or getattr(entry, "is_pr", False):
        return False
    if raw.startswith(SEED_PREFIX):
        return raw == seed_fingerprint(entry.sets or [])
    return flagged


def _as_exercise_entry(ex: Any) -> Optional[ExerciseEntry]:
    if isinstance(ex, ExerciseEntry):
        return ex
    if not isinstance(ex, dict):
        return None
    name = str(ex.get("name") or "").strip()
    if not name:
        return None
    sets: List[SetEntry] = []
    raw_sets = ex.get("sets")
    if isinstance(raw_sets, list):
        for st in raw_sets:
            if isinstance(st, SetEntry):
                sets.append(st)
                continue
            if not isinstance(st, dict):
                continue
            try:
                sets.append(
                    SetEntry(
                        weight_lbs=float(st.get("weight_lbs") or 0),
                        sets=int(st.get("sets") or 1),
                        reps=int(st.get("reps") or 0),
                    )
                )
            except (TypeError, ValueError):
                continue
    return ExerciseEntry(
        name=name,
        sets=sets,
        is_pr=bool(ex.get("is_pr")),
        raw=str(ex.get("raw") or ""),
        quest_seeded=bool(ex.get("quest_seeded") or ex.get("movement_only")),
    )


def exercise_is_real_log(ex: Any) -> bool:
    """True when this row is a Log-tab / edited lift, not an unedited seed."""
    entry = _as_exercise_entry(ex)
    if entry is None or not str(entry.name or "").strip():
        return False
    return not is_unedited_seed(entry)


def training_log_hit(
    sessions: Sequence[Any] = (),
    *,
    as_of: Optional[str] = None,
    last_wake_at: Any = None,
    now: Any = None,
    tz_name: Optional[str] = None,
) -> bool:
    """True when today's PPL log has at least one real (non-quest-seed) lift.

    Quest-seeded-only rows from checking a lift leaf must not complete the
    Training parent (#527). A Log-tab or edited session does (#604).

    Wake currency is vs civil today, not ``as_of``. A weeks-old last_wake
    still covers that old as_of, and a date-only noon close then sits in
    ``[stale_wake, now]``. After-midnight on the current wake still uses
    the wake window.
    """
    from .timeutil import local_today_iso as _today
    from .training_day import ppl_logged_for_planning, session_in_wake, wake_is_current

    civil = _today(tz_name, now=now)
    use_wake = wake_is_current(last_wake_at, civil, now=now, tz_name=tz_name)
    day = str(as_of or civil)[:10]
    letter = ppl_logged_for_planning(
        sessions,
        as_of=day,
        last_wake_at=last_wake_at if use_wake else None,
        now=now,
        tz_name=tz_name,
    )
    if letter not in SESSION_TYPES:
        return False
    for session in sessions or []:
        st = str(
            getattr(session, "session_type", None)
            or (session.get("session_type") if isinstance(session, dict) else "")
            or ""
        ).lower()
        if st != letter:
            continue
        if use_wake:
            if not session_in_wake(
                session, last_wake_at=last_wake_at, now=now, tz_name=tz_name
            ):
                continue
        else:
            sdate = str(
                getattr(session, "date", None)
                or (session.get("date") if isinstance(session, dict) else "")
                or ""
            )[:10]
            if sdate != day:
                continue
        exercises = (
            getattr(session, "exercises", None)
            or (session.get("exercises") if isinstance(session, dict) else None)
            or []
        )
        for ex in exercises:
            if exercise_is_real_log(ex):
                return True
    return False


def parse_quest_title(title: str) -> Dict[str, Any]:
    """Pull exercise name + optional prescription baked into the quest title.

    Accepts ``Name — 75 lb × 5 reps × 3 sets`` and legacy ``Name (75.0 lb 3×5)``.
    """
    from .rx_format import parse_rx, split_lift_title

    text = (title or "").strip()
    out: Dict[str, Any] = {
        "name": "",
        "weight_lbs": None,
        "sets": None,
        "reps": None,
    }
    if not text:
        return out
    name, detail = split_lift_title(text)
    if not detail:
        out["name"] = text
        return out
    out["name"] = name
    weight, reps, sets = parse_rx(detail)
    out["weight_lbs"] = weight
    out["reps"] = reps
    out["sets"] = sets
    return out


def _skip_title(title: str) -> bool:
    return bool(_SKIP_TITLE.search((title or "").strip()))


def looks_like_lift_quest(
    *,
    group: str = "",
    title: str = "",
    slug: str = "",
    today_workout: Optional[dict] = None,
) -> bool:
    """True for training/lift leaves; false for meals, hydration, rest, etc."""
    g = str(group or "").strip().lower()
    slug_l = str(slug or "").strip().lower()
    title_s = str(title or "").strip()
    if g in NON_LIFT_GROUPS:
        return False
    if _skip_title(title_s):
        return False
    if slug_l.startswith("ex-"):
        return True
    if g in LIFT_GROUPS:
        parsed = parse_quest_title(title_s)
        if parsed.get("name") and (
            parsed.get("weight_lbs") is not None
            or parsed.get("sets") is not None
            or _planned_match(today_workout, parsed["name"])
        ):
            return True
        # Training leaf with a human exercise name (no session-level skip).
        if parsed.get("name") and g in LIFT_GROUPS and not _skip_title(parsed["name"]):
            return True
    planned = _planned_match(today_workout, parse_quest_title(title_s).get("name") or title_s)
    return planned is not None


def ppl_session_type(*candidates: Any) -> str:
    """First push/pull/legs among values. Ignores rest / empty / junk."""
    for raw in candidates:
        st = str(raw or "").lower().strip()
        if st in SESSION_TYPES:
            return st
    return ""


def _planned_exercises(today_workout: Optional[dict]) -> List[dict]:
    if not isinstance(today_workout, dict):
        return []
    # Rest-gated Today still keeps the prescription list — match it.
    out = []
    for ex in today_workout.get("exercises") or []:
        if isinstance(ex, dict) and str(ex.get("name") or "").strip():
            out.append(ex)
    return out


def _planned_match(today_workout: Optional[dict], name: str) -> Optional[dict]:
    key = _norm(name)
    if not key:
        return None
    for ex in _planned_exercises(today_workout):
        if _norm(str(ex.get("name") or "")) == key:
            return ex
    return None


def _rx_from_plan(ex: dict) -> Dict[str, Any]:
    rx = ex.get("prescription") if isinstance(ex.get("prescription"), dict) else {}
    return {
        "weight_lbs": rx.get("weight_lbs", ex.get("weight_lbs")),
        "sets": rx.get("sets", ex.get("sets")),
        "reps": rx.get("reps", ex.get("reps")),
    }


def seed_exercise(
    name: str,
    *,
    planned: Optional[dict] = None,
    title_rx: Optional[dict] = None,
) -> ExerciseEntry:
    """Build a quest-seeded row. Full rx → copy; otherwise movement-only."""
    rx = dict(title_rx or {})
    if planned:
        plan_rx = _rx_from_plan(planned)
        for key in ("weight_lbs", "sets", "reps"):
            if plan_rx.get(key) is not None:
                rx[key] = plan_rx[key]
        name = str(planned.get("name") or name).strip() or name
    sets: List[SetEntry] = []
    w, sn, r = rx.get("weight_lbs"), rx.get("sets"), rx.get("reps")
    # All three present → seed. Any missing → movement-only (null load).
    if w is not None and sn is not None and r is not None:
        try:
            wf = float(w)
            sni = int(sn)
            ri = int(r)
        except (TypeError, ValueError):
            wf = sni = ri = None  # type: ignore[assignment]
        if wf is not None and sni is not None and ri is not None and sni >= 1 and ri >= 1:
            sets = [SetEntry(weight_lbs=wf, sets=sni, reps=ri)]
    entry = ExerciseEntry(
        name=name.strip(),
        sets=sets,
        is_pr=False,
        quest_seeded=True,
        raw=seed_fingerprint(sets),
    )
    return entry


def resolve_session_type(
    *,
    payload_st: str = "",
    today_workout: Optional[dict] = None,
    sessions: Sequence[Session] = (),
    today: str = "",
    next_session_type: str = "",
) -> str:
    tw = today_workout if isinstance(today_workout, dict) else {}
    ctx = tw.get("context") if isinstance(tw.get("context"), dict) else {}
    st = ppl_session_type(
        payload_st,
        next_session_type,
        tw.get("session_type"),
        tw.get("next_session_type"),
        ctx.get("next_session_type"),
    )
    if st:
        return st
    found = [
        s
        for s in sessions
        if s.date == today and str(s.session_type or "").lower() in SESSION_TYPES
    ]
    types = {str(s.session_type).lower() for s in found}
    if len(types) == 1:
        return next(iter(types))
    return ""


def find_today_session(
    sessions: Sequence[Session], today: str, session_type: str
) -> Optional[Session]:
    for s in sessions:
        if s.date == today and str(s.session_type or "").lower() == session_type:
            return s
    return None


def find_exercise(session: Session, name: str) -> Tuple[Optional[int], Optional[ExerciseEntry]]:
    key = _norm(name)
    if not key:
        return None, None
    for i, ex in enumerate(session.exercises or []):
        if _norm(ex.name) == key:
            return i, ex
    return None, None


_UNCHECKED_KEY = "quest_unchecked"


def _session_on_training_day(session: Session, day: str) -> bool:
    from .training_day import session_training_day

    target = str(day or "").strip()[:10]
    # Persistence is keyed by session.date, so both dates must match.
    return (
        bool(target)
        and str(getattr(session, "date", "") or "") == target
        and str(session_training_day(session) or "")[:10] == target
    )


def _stored_unchecked(session: Session) -> List[str]:
    plan = getattr(session, "plan_objective", None)
    if not isinstance(plan, dict):
        return []
    values = plan.get(_UNCHECKED_KEY)
    return [str(v) for v in values] if isinstance(values, list) else []


def _matching_entries_on_day(
    sessions: Sequence[Session], day: str, keys: Set[str]
) -> List[Tuple[Session, int, ExerciseEntry]]:
    target_day = str(day or "").strip()[:10]
    if not target_day or not keys:
        return []
    matches: List[Tuple[Session, int, ExerciseEntry]] = []
    for session in sessions or []:
        if not _session_on_training_day(session, target_day):
            continue
        for idx, ex in enumerate(session.exercises or []):
            if _norm(ex.name) in keys:
                matches.append((session, idx, ex))
    return matches


def apply_quest_to_session(
    *,
    completed: bool,
    group: str = "",
    title: str = "",
    slug: str = "",
    session_type: str = "",
    today_workout: Optional[dict] = None,
    sessions: Sequence[Session] = (),
    today: str = "",
) -> Tuple[Optional[Session], Dict[str, Any]]:
    """Pure merge. Returns (session to persist or None, info)."""
    info: Dict[str, Any] = {
        "ok": True,
        "wrote": False,
        "action": "ignore",
        "reason": "",
    }
    # A checked lift leaf is work done — write even when Today is rest-gated
    # (session_type=rest). Rest / session-level titles are already not_lift.
    if not looks_like_lift_quest(
        group=group, title=title, slug=slug, today_workout=today_workout
    ):
        info["reason"] = "not_lift"
        return None, info

    parsed = parse_quest_title(title)
    raw_name = str(parsed.get("name") or "").strip()
    planned = _planned_match(today_workout, raw_name) if raw_name else None
    name = str(planned.get("name") or raw_name).strip() if planned else raw_name
    if not name:
        info["reason"] = "no_exercise_name"
        return None, info
    if is_planner_status_exercise_name(name):
        info["action"] = "ignore"
        info["reason"] = "status_message"
        return None, info

    st = resolve_session_type(
        payload_st=session_type,
        today_workout=today_workout,
        sessions=sessions,
        today=today,
    )
    if st in SESSION_TYPES:
        from .workout_log import same_day_default_session_type

        st = same_day_default_session_type(sessions, today, st)

    if completed:
        if st not in SESSION_TYPES:
            info["ok"] = False
            info["reason"] = "session_type_required"
            return None, info
        existing = find_today_session(sessions, today, st)
        idx, found = find_exercise(existing, name) if existing else (None, None)
        if found is not None:
            info["action"] = "dedupe"
            info["reason"] = "already_logged"
            info["name"] = found.name
            info["session_type"] = st
            info["exercise"] = found.to_dict()
            return None, info
        seeded = seed_exercise(name, planned=planned, title_rx=parsed)
        if existing:
            session = deepcopy(existing)
            session.exercises = list(session.exercises or [])
            session.exercises.append(seeded)
        else:
            session = Session(
                date=today,
                session_type=st,
                exercises=[seeded],
                notes="",
                source_file="",
            )
        info["action"] = "upsert"
        info["wrote"] = True
        info["name"] = seeded.name
        info["session_type"] = st
        info["date"] = str(session.date)[:10]
        info["quest_seeded"] = True
        info["movement_only"] = not bool(seeded.sets)
        info["exercise"] = seeded.to_dict()
        return session, info

    # Uncheck only the current training day's session, across its session types.
    match_keys = {k for k in (_norm(raw_name), _norm(name)) if k}
    existing = find_today_session(sessions, today, st) if st in SESSION_TYPES else None
    idx, found = find_exercise(existing, name) if existing else (None, None)
    if existing is not None and not _session_on_training_day(existing, today):
        existing = None
        idx, found = None, None
    if found is not None and existing is not None:
        if not is_unedited_seed(found):
            info["action"] = "uncheck_keep"
            info["reason"] = "edited"
            info["name"] = found.name
            return None, info
        session = deepcopy(existing)
        session.exercises = [
            ex for i, ex in enumerate(session.exercises or []) if i != idx
        ]
        info["action"] = "uncheck_remove"
        info["wrote"] = True
        info["name"] = found.name
        info["session_type"] = st
        info["date"] = str(session.date)[:10]
        return session, info

    today_matches = _matching_entries_on_day(sessions, today, match_keys)
    if today_matches:
        if len(today_matches) == 1:
            t_session, t_idx, t_entry = today_matches[0]
            if not is_unedited_seed(t_entry):
                info["action"] = "uncheck_keep"
                info["reason"] = "edited"
                info["name"] = t_entry.name
                return None, info
            session = deepcopy(t_session)
            session.exercises = [
                ex for i, ex in enumerate(session.exercises or []) if i != t_idx
            ]
            info["action"] = "uncheck_remove"
            info["wrote"] = True
            info["name"] = t_entry.name
            info["session_type"] = str(t_session.session_type or "").lower()
            info["date"] = str(session.date)[:10]
            return session, info
        for _s, _i, entry in today_matches:
            if not is_unedited_seed(entry):
                info["action"] = "uncheck_keep"
                info["reason"] = "edited"
                info["name"] = entry.name
                return None, info
        info["action"] = "uncheck_noop"
        info["reason"] = "ambiguous"
        return None, info

    # Never fall back to another training day, including on the first uncheck.
    info["action"] = "uncheck_noop"
    info["reason"] = "not_logged"
    return None, info


def persist_quest_session(user_id: str, session: Session) -> Dict[str, Any]:
    """Turso on Vercel; SQLite on Pi. Fail honest if neither can write."""
    from .turso_http import turso_enabled

    if turso_enabled():
        from .turso_repo import save_preview_session

        return save_preview_session(user_id, session)
    from .workout_repo import WorkoutRepository, use_sqlite

    if use_sqlite():
        return WorkoutRepository(user_id=user_id).upsert_session(session)
    raise RuntimeError("no workout backend")


def _default_load_sessions(user_id: str) -> List[Session]:
    try:
        from api.dashboard import _load_sessions

        sessions, _err, _src = _load_sessions(user_id)
        return list(sessions or [])
    except Exception:
        pass
    try:
        from .workout_repo import WorkoutRepository, use_sqlite

        if use_sqlite():
            return WorkoutRepository(user_id=user_id).list_sessions()
    except Exception:
        pass
    return []


def _quest_tz_name(payload: dict, headers: Optional[dict] = None) -> Optional[str]:
    tz_name = None
    try:
        from api.dashboard import request_tz_name

        tz_name = request_tz_name(headers or {}, "")
    except Exception:  # noqa: BLE001
        tz_name = None
    if not tz_name:
        tz_name = str(payload.get("tz") or "").strip() or None
    return tz_name


def quest_log_day(
    payload: Optional[dict] = None,
    *,
    headers: Optional[dict] = None,
    now: Optional[datetime] = None,
    completed: Optional[bool] = None,
) -> str:
    """Session date a Quest lift check-off writes to. Never civil payload.date."""
    from .training_day import default_log_date, last_wake_from, resolve_log_date

    payload = payload if isinstance(payload, dict) else {}
    last_wake_at = last_wake_from(payload=payload)
    tz_name = _quest_tz_name(payload, headers)
    server_day = resolve_log_date(
        "",
        now=now,
        last_wake_at=last_wake_at,
        tz_name=tz_name,
    )
    completed_value = payload.get("completed")
    is_uncheck = completed_value is False or (
        isinstance(completed_value, str)
        and completed_value.lower() not in ("1", "true", "yes")
    )
    if completed is not None:
        is_uncheck = not bool(completed)
    if is_uncheck:
        from .training_day import current_plan_day

        # The server's current training day alone determines an uncheck.
        return current_plan_day(
            now=now,
            last_wake_at=last_wake_at,
            tz_name=tz_name,
        )
    day = default_log_date(
        payload.get("training_day"),
        now=now,
        last_wake_at=last_wake_at,
        tz_name=tz_name,
    )
    if day < server_day:
        return server_day
    return day


def quest_log_context(
    user_id: str,
    payload: Optional[dict] = None,
    *,
    headers: Optional[dict] = None,
    load_sessions: Optional[Callable[[str], Sequence[Session]]] = None,
    now: Optional[datetime] = None,
    completed: Optional[bool] = None,
) -> Tuple[str, List[Session], Dict[str, Any]]:
    """Training-day + sessions + PPL slot for a quest log write.

    Quest has no date picker. ``payload.date`` is the quest board's civil
    day (the GT / local leaf key), not a log-date choice, so it is ignored
    here. The log date comes from ``quest_log_day``: the server's current
    training day (4 AM cutoff / wake) is a floor so a stale client
    ``training_day`` from before the rollover cannot write to yesterday.
    #771 picker authority applies to ``#log-date`` and history Save date
    only. session_type prefers an explicit PPL value, then
    next_session_type — never ``rest``.
    """
    payload = payload if isinstance(payload, dict) else {}
    day = quest_log_day(payload, headers=headers, now=now, completed=completed)
    loader = load_sessions or _default_load_sessions
    try:
        sessions = list(loader(user_id) or [])
    except Exception:  # noqa: BLE001
        sessions = []
    next_st = ""
    try:
        from .workout_store import load_workspace_goals, next_session_brief

        goals, _src = load_workspace_goals()
        next_st = str(next_session_brief(sessions, goals).get("next_session_type") or "")
    except Exception:  # noqa: BLE001
        next_st = ""
    today_workout = {
        "session_type": ppl_session_type(
            payload.get("session_type"),
            payload.get("next_session_type"),
            next_st,
        ),
        "next_session_type": ppl_session_type(
            payload.get("next_session_type"),
            next_st,
        ),
        "exercises": [],
    }
    return day, sessions, today_workout


def attach_lift_quest_log(
    result: dict,
    payload: Optional[dict],
    completed: bool,
    *,
    user_id: str,
    sessions: Optional[Sequence[Session]] = None,
    today: Optional[str] = None,
    today_workout: Optional[dict] = None,
    persist: Optional[Callable[[str, Session], Dict[str, Any]]] = None,
    load_sessions: Optional[Callable[[str], Sequence[Session]]] = None,
    now: Optional[datetime] = None,
    headers: Optional[dict] = None,
    use_server_clock: bool = False,
) -> dict:
    """After a successful GT complete: maybe upsert/remove today's lift row.

    Quest complete stays 200 even if the log write fails — GT already flipped.
    ``workout_log`` on the result is honest about the write.
    """
    payload = payload if isinstance(payload, dict) else {}
    group = str(payload.get("group") or "").strip()
    title = str(payload.get("title") or "").strip()
    slug = str(payload.get("slug") or "").strip()
    session_type = ppl_session_type(
        payload.get("session_type"),
        payload.get("next_session_type"),
    )
    tw = today_workout
    if not looks_like_lift_quest(
        group=group, title=title, slug=slug, today_workout=tw
    ):
        result["workout_log"] = {
            "ok": True,
            "wrote": False,
            "action": "ignore",
            "reason": "not_lift",
        }
        return result

    # The day quest_log_context resolved. Never fall back to the civil
    # payload.date (quest board day), which skipped the 4 AM cutoff.
    day = str(today or quest_log_day(payload))[:10]
    try:
        if sessions is None:
            loader = load_sessions or _default_load_sessions
            sessions = loader(user_id)
        name_for_uncheck = _norm(str(parse_quest_title(title).get("name") or ""))
        if not completed:
            day = str(today)[:10] if today else ""
            if not day or now is not None or use_server_clock:
                from .training_day import current_plan_day, last_wake_from

                day = current_plan_day(
                    now=now,
                    last_wake_at=last_wake_from(payload=payload),
                    tz_name=_quest_tz_name(payload, headers),
                )
        session, info = apply_quest_to_session(
            completed=bool(completed),
            group=group,
            title=title,
            slug=slug,
            session_type=session_type,
            today_workout=tw,
            sessions=list(sessions or []),
            today=day,
        )
        def refuse_other_day(candidate):
            result["workout_log"] = {
                "ok": True,
                "wrote": False,
                "action": "uncheck_noop",
                "reason": "different_training_day",
                "date": day,
            }
            return result

        if not completed and session is not None and not _session_on_training_day(session, day):
            return refuse_other_day(session)

        if session is not None:
            from .workout_log import finalize_logged_session, find_same_day_session

            planned = []
            if str(session.date)[:10] == day:
                if isinstance(payload.get("planned_exercises"), list):
                    planned = payload.get("planned_exercises") or []
                elif isinstance(tw, dict) and isinstance(tw.get("exercises"), list):
                    planned = tw.get("exercises") or []
            prior = find_same_day_session(
                list(sessions or []), str(session.date)[:10], session.session_type
            )
            prior_unchecked = _stored_unchecked(session)
            if (
                prior_unchecked
                and isinstance(session.plan_objective, dict)
                and set(session.plan_objective) == {_UNCHECKED_KEY}
            ):
                session.plan_objective = None
            session = finalize_logged_session(
                session,
                existing=prior,
                plan_exercises=planned,
                week_sessions=list(sessions or []),
            )
            info["status"] = session.status
            if prior_unchecked:
                restored = deepcopy(session.plan_objective) if isinstance(session.plan_objective, dict) else {}
                restored[_UNCHECKED_KEY] = prior_unchecked
                session.plan_objective = restored
            if (
                not completed
                and info.get("action") == "uncheck_remove"
                and _session_on_training_day(session, day)
            ):
                plan = deepcopy(session.plan_objective) if isinstance(session.plan_objective, dict) else {}
                removed = list(_stored_unchecked(session))
                for key in (name_for_uncheck, _norm(str(info.get("name") or ""))):
                    if key and key not in removed:
                        removed.append(key)
                plan[_UNCHECKED_KEY] = removed
                session.plan_objective = plan
            if not completed:
                from .training_day import current_plan_day, last_wake_from

                if (
                    not _session_on_training_day(session, day)
                    or (
                        prior is not None
                        and not _session_on_training_day(prior, day)
                    )
                    or (
                        now is not None
                        and current_plan_day(
                            now=now,
                            last_wake_at=last_wake_from(payload=payload),
                            tz_name=_quest_tz_name(payload, headers),
                        ) != day
                    )
                ):
                    return refuse_other_day(session)
            writer = persist or persist_quest_session
            if not completed and use_server_clock:
                from .training_day import current_plan_day, last_wake_from

                latest = current_plan_day(
                    now=now,
                    last_wake_at=last_wake_from(payload=payload),
                    tz_name=_quest_tz_name(payload, headers),
                )
                if not _session_on_training_day(session, latest):
                    return refuse_other_day(session)
            write = writer(user_id, session)
            info["write"] = write
            if isinstance(write, dict) and write.get("ok") is False:
                info["ok"] = False
                info["wrote"] = False
                info["error"] = write.get("error") or "write_failed"
            else:
                info["wrote"] = True
        if session is not None:
            info["date"] = str(session.date)[:10]
        else:
            info.setdefault("date", day)
        result["workout_log"] = info
    except Exception as exc:  # noqa: BLE001
        result["workout_log"] = {
            "ok": False,
            "wrote": False,
            "error": str(exc) or type(exc).__name__,
        }
    return result
