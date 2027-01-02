"""Life Quest XP ledger and badge shelf.

Additive only: two ``CREATE TABLE IF NOT EXISTS`` statements. Existing FitDash
tables are never altered. A single git revert of the Life Quest commit removes
the feature; leftover tables are unused by the rest of FitDash.

Backends match biomarkers_store:
- Turso when ``TURSO_*`` is set
- Local SQLite otherwise (``FITDASH_LIFEQUEST_DB`` or
  ``~/.config/resistance-dashboard/lifequest.sqlite3``)
``FITDASH_LIFEQUEST_BACKEND=sqlite`` forces the local file.
"""

from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

MIGRATION_SQL: Tuple[str, ...] = (
    """CREATE TABLE IF NOT EXISTS lifequest_xp_ledger (
  user_id TEXT NOT NULL,
  grant_id TEXT NOT NULL,
  campaign TEXT NOT NULL,
  quest_id TEXT NOT NULL,
  period_key TEXT NOT NULL,
  base_xp REAL NOT NULL,
  weight REAL NOT NULL,
  xp REAL NOT NULL,
  source_kind TEXT NOT NULL,
  source_ref TEXT NOT NULL,
  source_date TEXT,
  awarded_at TEXT NOT NULL,
  PRIMARY KEY (user_id, grant_id)
)""",
    """CREATE TABLE IF NOT EXISTS lifequest_badges (
  user_id TEXT NOT NULL,
  badge_id TEXT NOT NULL,
  campaign TEXT NOT NULL,
  unlocked_at TEXT NOT NULL,
  source_ref TEXT NOT NULL,
  PRIMARY KEY (user_id, badge_id)
)""",
)


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _uid(user_id: str) -> str:
    return (user_id or "").strip() or "local"


def backend() -> str:
    forced = (os.environ.get("FITDASH_LIFEQUEST_BACKEND") or "").strip().lower()
    if forced in ("sqlite", "local"):
        return "sqlite"
    from .turso_http import turso_enabled

    return "turso" if turso_enabled() else "sqlite"


def db_path() -> Path:
    override = (os.environ.get("FITDASH_LIFEQUEST_DB") or "").strip()
    if override:
        return Path(override).expanduser()
    cfg = (os.environ.get("RESISTANCE_DASHBOARD_CONFIG_DIR") or "").strip()
    base = Path(cfg).expanduser() if cfg else Path.home() / ".config" / "resistance-dashboard"
    return base / "lifequest.sqlite3"


class _Sqlite:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        new = not path.exists()
        self._c = sqlite3.connect(str(path))
        self._c.row_factory = sqlite3.Row
        if new:
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass

    def execute(self, sql: str, params: Sequence[Any] = ()):
        cur = self._c.execute(sql, tuple(params))
        self._c.commit()
        return cur

    def execute_transaction(self, statements: Sequence[Tuple[str, Sequence[Any]]]) -> None:
        with self._c:
            for sql, params in statements:
                self._c.execute(sql, tuple(params))

    def close(self) -> None:
        self._c.close()


def _connect():
    if backend() == "turso":
        from .turso_http import connect

        return connect()
    return _Sqlite(db_path())


def migrate(conn=None) -> None:
    own = conn is None
    conn = conn or _connect()
    try:
        for stmt in MIGRATION_SQL:
            conn.execute(stmt)
    finally:
        if own:
            conn.close()


def _rows(cur) -> List[dict]:
    fetched = cur.fetchall() if hasattr(cur, "fetchall") else list(cur)
    out = []
    for row in fetched:
        if isinstance(row, dict):
            out.append(dict(row))
        else:
            out.append({k: row[k] for k in row.keys()})
    return out


def replace_ledger(user_id: str, grants: Sequence[dict]) -> None:
    """Rebuild this user's XP ledger from a full recompute. Idempotent."""
    uid = _uid(user_id)
    migrate()
    conn = _connect()
    try:
        conn.execute("DELETE FROM lifequest_xp_ledger WHERE user_id = ?", (uid,))
        now = _now()
        for g in grants:
            conn.execute(
                """INSERT INTO lifequest_xp_ledger (
                  user_id, grant_id, campaign, quest_id, period_key,
                  base_xp, weight, xp, source_kind, source_ref, source_date, awarded_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    uid,
                    str(g["grant_id"]),
                    str(g["campaign"]),
                    str(g["quest_id"]),
                    str(g["period_key"]),
                    float(g["base_xp"]),
                    float(g["weight"]),
                    float(g["xp"]),
                    str(g["source_kind"]),
                    str(g["source_ref"]),
                    g.get("source_date"),
                    now,
                ),
            )
    finally:
        conn.close()


def unlock_badges(user_id: str, badges: Sequence[dict]) -> None:
    """Insert badges once. Existing rows stay; recompute never duplicates."""
    uid = _uid(user_id)
    migrate()
    conn = _connect()
    try:
        now = _now()
        for b in badges:
            conn.execute(
                """INSERT OR IGNORE INTO lifequest_badges (
                  user_id, badge_id, campaign, unlocked_at, source_ref
                ) VALUES (?, ?, ?, ?, ?)""",
                (
                    uid,
                    str(b["badge_id"]),
                    str(b.get("campaign") or ""),
                    now,
                    str(b.get("source_ref") or ""),
                ),
            )
    finally:
        conn.close()


def load_ledger(user_id: str) -> List[dict]:
    uid = _uid(user_id)
    migrate()
    conn = _connect()
    try:
        cur = conn.execute(
            """SELECT grant_id, campaign, quest_id, period_key, base_xp, weight, xp,
                      source_kind, source_ref, source_date, awarded_at
               FROM lifequest_xp_ledger WHERE user_id = ?
               ORDER BY period_key, grant_id""",
            (uid,),
        )
        return _rows(cur)
    finally:
        conn.close()


def load_badges(user_id: str) -> List[dict]:
    uid = _uid(user_id)
    migrate()
    conn = _connect()
    try:
        cur = conn.execute(
            """SELECT badge_id, campaign, unlocked_at, source_ref
               FROM lifequest_badges WHERE user_id = ?
               ORDER BY badge_id""",
            (uid,),
        )
        return _rows(cur)
    finally:
        conn.close()


def ledger_total(user_id: str) -> float:
    return round(sum(float(r.get("xp") or 0) for r in load_ledger(user_id)), 4)
