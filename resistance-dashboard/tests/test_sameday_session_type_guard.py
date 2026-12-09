"""Same-day guard: a second log on a date keeps that date's session letter."""

from rt_dashboard.models import Session
from rt_dashboard.quest_workout_log import apply_quest_to_session
from rt_dashboard.workout_log import (
    same_day_default_session_type,
    session_type_is_explicit,
)


def _s(day, st, closed=""):
    return Session(date=day, session_type=st, exercises=[], closed_at=closed or None)


DAY = "2026-12-08"


def test_second_log_defaults_to_existing_letter():
    history = [_s(DAY, "push", "2026-12-09T07:09:07-05:00")]
    assert same_day_default_session_type(history, DAY, "pull") == "push"


def test_explicit_choice_wins():
    history = [_s(DAY, "push", "2026-12-09T07:09:07-05:00")]
    assert same_day_default_session_type(history, DAY, "pull", explicit=True) == "pull"


def test_no_session_on_date_keeps_requested():
    history = [_s("2026-12-06", "legs")]
    assert same_day_default_session_type(history, DAY, "pull") == "pull"


def test_open_session_on_date_counts():
    open_row = _s(DAY, "push")
    open_row.status = "in_progress"
    assert same_day_default_session_type([open_row], DAY, "legs") == "push"


def test_two_letters_latest_close_wins():
    history = [
        _s(DAY, "push", "2026-12-09T07:09:07-05:00"),
        _s(DAY, "pull", "2026-12-09T07:41:27-05:00"),
    ]
    assert same_day_default_session_type(history, DAY, "legs") == "pull"
    # Requested letter already on the date is kept.
    assert same_day_default_session_type(history, DAY, "push") == "push"


def test_explicit_flag_parsing():
    assert session_type_is_explicit({"session_type_explicit": True})
    assert session_type_is_explicit({"session_type_explicit": "true"})
    assert not session_type_is_explicit({"session_type_explicit": False})
    assert not session_type_is_explicit({})
    assert not session_type_is_explicit(None)


def test_quest_log_second_lift_same_day_joins_existing_letter():
    history = [_s(DAY, "push", "2026-12-09T07:09:07-05:00")]
    session, info = apply_quest_to_session(
        completed=True,
        group="training",
        title="DB Incline Press (40 lb 2x8)",
        slug="ex-db-incline-press",
        session_type="pull",
        today_workout={"session_type": "pull"},
        sessions=history,
        today=DAY,
    )
    assert info.get("session_type") == "push"
    assert session is not None and session.session_type == "push"
