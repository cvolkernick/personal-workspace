"""Saved 7-day meal-prep weeks in Turso.

A saved week is independent of ``nutrition_meal_plan``. Saving a week
does not overwrite Today's plan, write stock, or add food logs.

The table is created with ``CREATE TABLE IF NOT EXISTS`` only. Existing
rows are never dropped or rewritten by schema setup.
"""

from __future__ import annotations

import copy
import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

ENSURE_RECIPE_WEEKS_SQL = """
CREATE TABLE IF NOT EXISTS nutrition_recipe_weeks (
  user_id TEXT NOT NULL,
  week_start TEXT NOT NULL,
  revision INTEGER NOT NULL,
  status TEXT NOT NULL,
  target_snapshot TEXT NOT NULL,
  days TEXT NOT NULL,
  cooking_batches TEXT NOT NULL,
  frozen_recipe_quantities TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (user_id, week_start, revision)
)
"""

STATUS_DRAFT = "draft"
STATUS_SAVED = "saved"
STATUSES = (STATUS_DRAFT, STATUS_SAVED)


def _iso_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _turso():
    from .turso_http import connect, turso_enabled

    return connect, turso_enabled


def missing_week_table(exc: BaseException) -> bool:
    """True only when the weeks table itself is absent."""
    text = str(exc or "").lower()
    return "no such table" in text and "nutrition_recipe_weeks" in text


def _dumps(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), default=str)


def _loads(raw: Any, default: Any) -> Any:
    if raw in (None, ""):
        return default
    if isinstance(raw, (dict, list)):
        return raw
    try:
        parsed = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return default
    return parsed


def _row_get(row: Any, key: str, index: int) -> Any:
    if isinstance(row, dict):
        return row.get(key)
    try:
        return row[index]
    except Exception:
        return None


def row_to_week(row: Any) -> Optional[dict]:
    if not row:
        return None
    keys = (
        "user_id",
        "week_start",
        "revision",
        "status",
        "target_snapshot",
        "days",
        "cooking_batches",
        "frozen_recipe_quantities",
        "created_at",
        "updated_at",
    )
    data = {}
    for i, key in enumerate(keys):
        data[key] = _row_get(row, key, i)
    if not data.get("week_start"):
        return None
    try:
        revision = int(data.get("revision") or 0)
    except (TypeError, ValueError):
        revision = 0
    return {
        "user_id": str(data.get("user_id") or ""),
        "week_start": str(data.get("week_start") or "")[:10],
        "revision": revision,
        "plan_revision": revision,
        "status": str(data.get("status") or STATUS_DRAFT),
        "target_snapshot": copy.deepcopy(_loads(data.get("target_snapshot"), {})),
        "days": copy.deepcopy(_loads(data.get("days"), [])),
        "cooking_batches": copy.deepcopy(_loads(data.get("cooking_batches"), [])),
        "frozen_recipe_quantities": copy.deepcopy(_loads(data.get("frozen_recipe_quantities"), {})),
        "created_at": data.get("created_at"),
        "updated_at": data.get("updated_at"),
    }


class MemoryWeekStore:
    def __init__(self) -> None:
        self.rows: Dict[Tuple[str, str, int], dict] = {}

    def ensure(self) -> None:
        return None

    def put(self, row: dict) -> dict:
        key = (str(row["user_id"]), str(row["week_start"])[:10], int(row["revision"]))
        stored = dict(row)
        stored["week_start"] = key[1]
        stored["revision"] = key[2]
        self.rows[key] = stored
        return row_to_week(stored) or stored

    def get(
        self,
        user_id: str,
        week_start: str,
        *,
        revision: Optional[int] = None,
        saved_only: bool = False,
    ) -> Optional[dict]:
        uid = str(user_id or "")
        start = str(week_start or "")[:10]
        matches = [
            row
            for (row_uid, row_start, _rev), row in self.rows.items()
            if row_uid == uid and row_start == start
        ]
        if saved_only:
            matches = [row for row in matches if row.get("status") == STATUS_SAVED]
        if revision is not None:
            matches = [row for row in matches if int(row.get("revision") or 0) == int(revision)]
        if not matches:
            return None
        matches.sort(key=lambda row: int(row.get("revision") or 0), reverse=True)
        return row_to_week(matches[0])

    def latest_saved(self, user_id: str) -> Optional[dict]:
        uid = str(user_id or "")
        matches = [
            row
            for (row_uid, _start, _rev), row in self.rows.items()
            if row_uid == uid and row.get("status") == STATUS_SAVED
        ]
        if not matches:
            return None
        matches.sort(
            key=lambda row: (str(row.get("week_start") or ""), int(row.get("revision") or 0)),
            reverse=True,
        )
        return row_to_week(matches[0])

    def list_weeks(self, user_id: str) -> List[dict]:
        uid = str(user_id or "")
        latest: Dict[str, dict] = {}
        for (row_uid, start, rev), row in self.rows.items():
            if row_uid != uid:
                continue
            prev = latest.get(start)
            if prev is None or int(rev) > int(prev.get("revision") or 0):
                latest[start] = row
        out = [row_to_week(row) for row in latest.values()]
        out = [row for row in out if row]
        out.sort(key=lambda row: str(row.get("week_start") or ""), reverse=True)
        return out

    def next_revision(self, user_id: str, week_start: str) -> int:
        current = self.get(user_id, week_start)
        if not current:
            return 1
        return int(current.get("revision") or 0) + 1


class TursoWeekStore:
    def ensure(self) -> None:
        connect, turso_enabled = _turso()
        if not turso_enabled():
            return
        with connect() as conn:
            conn.execute(ENSURE_RECIPE_WEEKS_SQL)

    def put(self, row: dict) -> dict:
        connect, turso_enabled = _turso()
        if not turso_enabled():
            raise RuntimeError("turso env missing")
        self.ensure()
        payload = {
            "user_id": str(row["user_id"]),
            "week_start": str(row["week_start"])[:10],
            "revision": int(row["revision"]),
            "status": str(row.get("status") or STATUS_DRAFT),
            "target_snapshot": row.get("target_snapshot")
            if isinstance(row.get("target_snapshot"), str)
            else _dumps(row.get("target_snapshot") or {}),
            "days": row.get("days") if isinstance(row.get("days"), str) else _dumps(row.get("days") or []),
            "cooking_batches": row.get("cooking_batches")
            if isinstance(row.get("cooking_batches"), str)
            else _dumps(row.get("cooking_batches") or []),
            "frozen_recipe_quantities": row.get("frozen_recipe_quantities")
            if isinstance(row.get("frozen_recipe_quantities"), str)
            else _dumps(row.get("frozen_recipe_quantities") or {}),
            "created_at": str(row.get("created_at") or _iso_now()),
            "updated_at": str(row.get("updated_at") or _iso_now()),
        }
        with connect() as conn:
            conn.execute(
                """
                INSERT INTO nutrition_recipe_weeks(
                  user_id, week_start, revision, status, target_snapshot, days,
                  cooking_batches, frozen_recipe_quantities, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id, week_start, revision) DO UPDATE SET
                  status = excluded.status,
                  target_snapshot = excluded.target_snapshot,
                  days = excluded.days,
                  cooking_batches = excluded.cooking_batches,
                  frozen_recipe_quantities = excluded.frozen_recipe_quantities,
                  updated_at = excluded.updated_at
                """,
                (
                    payload["user_id"],
                    payload["week_start"],
                    payload["revision"],
                    payload["status"],
                    payload["target_snapshot"],
                    payload["days"],
                    payload["cooking_batches"],
                    payload["frozen_recipe_quantities"],
                    payload["created_at"],
                    payload["updated_at"],
                ),
            )
        return row_to_week(payload) or payload

    def get(
        self,
        user_id: str,
        week_start: str,
        *,
        revision: Optional[int] = None,
        saved_only: bool = False,
    ) -> Optional[dict]:
        connect, turso_enabled = _turso()
        if not turso_enabled():
            return None
        uid = str(user_id or "")
        start = str(week_start or "")[:10]
        sql = """
            SELECT user_id, week_start, revision, status, target_snapshot, days,
                   cooking_batches, frozen_recipe_quantities, created_at, updated_at
            FROM nutrition_recipe_weeks
            WHERE user_id = ? AND week_start = ?
        """
        params: List[Any] = [uid, start]
        if revision is not None:
            sql += " AND revision = ?"
            params.append(int(revision))
        if saved_only:
            sql += " AND status = ?"
            params.append(STATUS_SAVED)
        sql += " ORDER BY revision DESC"
        try:
            with connect() as conn:
                row = conn.execute(sql, tuple(params)).fetchone()
        except Exception as exc:
            # Missing table is "no saved week". Reads never create schema.
            # Any other database error must raise so a later save cannot
            # treat the failure as revision 1.
            if missing_week_table(exc):
                return None
            raise
        return row_to_week(row)

    def latest_saved(self, user_id: str) -> Optional[dict]:
        connect, turso_enabled = _turso()
        if not turso_enabled():
            return None
        try:
            with connect() as conn:
                row = conn.execute(
                    """
                    SELECT user_id, week_start, revision, status, target_snapshot, days,
                           cooking_batches, frozen_recipe_quantities, created_at, updated_at
                    FROM nutrition_recipe_weeks
                    WHERE user_id = ? AND status = ?
                    ORDER BY week_start DESC, revision DESC
                    """,
                    (str(user_id or ""), STATUS_SAVED),
                ).fetchone()
        except Exception as exc:
            if missing_week_table(exc):
                return None
            raise
        return row_to_week(row)

    def list_weeks(self, user_id: str) -> List[dict]:
        connect, turso_enabled = _turso()
        if not turso_enabled():
            return []
        try:
            with connect() as conn:
                rows = conn.execute(
                    """
                    SELECT user_id, week_start, revision, status, target_snapshot, days,
                           cooking_batches, frozen_recipe_quantities, created_at, updated_at
                    FROM nutrition_recipe_weeks
                    WHERE user_id = ?
                    ORDER BY week_start DESC, revision DESC
                    """,
                    (str(user_id or ""),),
                ).fetchall()
        except Exception as exc:
            if missing_week_table(exc):
                return []
            raise
        latest: Dict[str, dict] = {}
        for row in rows or []:
            parsed = row_to_week(row)
            if not parsed:
                continue
            start = parsed["week_start"]
            if start not in latest:
                latest[start] = parsed
        return list(latest.values())

    def next_revision(self, user_id: str, week_start: str) -> int:
        current = self.get(user_id, week_start)
        if not current:
            return 1
        return int(current.get("revision") or 0) + 1


_MEMORY = MemoryWeekStore()


def default_store():
    _connect, turso_enabled = _turso()
    if turso_enabled():
        return TursoWeekStore()
    return _MEMORY


def reset_memory_store() -> MemoryWeekStore:
    global _MEMORY
    _MEMORY = MemoryWeekStore()
    return _MEMORY
