"""CRM P2 (#1097) PR 1: additive schema, privacy modes default off.

Fixture databases only. No network.
"""

from __future__ import annotations

import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from workflows.crm import SCHEMA_VERSION  # noqa: E402
from workflows.crm.schema import connect, privacy_mode  # noqa: E402

# P1 schema as shipped in #1049, before the P2 columns. Used to prove the
# upgrade is additive on an existing database.
P1_TASK = """
CREATE TABLE task (
  id TEXT PRIMARY KEY,
  party_id TEXT,
  title TEXT NOT NULL DEFAULT '',
  due_at TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'open',
  assignee_seat TEXT NOT NULL DEFAULT '',
  created_by TEXT NOT NULL DEFAULT '',
  completed_by TEXT NOT NULL DEFAULT '',
  completed_at TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL
);
"""


def columns(conn, table):
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def objects(conn, kind):
    return {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = ?", (kind,))}


class P2SchemaCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "crm.db"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_fresh_database_has_p2_additions(self) -> None:
        conn = connect(self.path)
        self.assertIn("interaction_id", columns(conn, "task"))
        for col in ("purpose", "placed_by", "duration_s", "subject", "thread_id"):
            self.assertIn(col, columns(conn, "interaction"))
        self.assertIn("tombstone", objects(conn, "table"))
        self.assertIn("privacy_audit", objects(conn, "table"))
        self.assertIn("idx_task_interaction", objects(conn, "index"))
        triggers = objects(conn, "trigger")
        self.assertIn("privacy_audit_no_update", triggers)
        self.assertIn("privacy_audit_no_delete", triggers)
        version = conn.execute("SELECT value FROM schema_meta WHERE key = 'version'").fetchone()[0]
        self.assertEqual(version, "2")
        self.assertEqual(SCHEMA_VERSION, 2)
        conn.close()

    def test_upgrade_of_p1_database_keeps_rows_and_adds_columns(self) -> None:
        conn = connect(self.path)
        conn.execute(
            "INSERT INTO party(id, type, display_name, created_at, updated_at) "
            "VALUES ('p1', 'lead', 'Fixture Lead', '2026-10-09T00:00:00Z', '2026-10-09T00:00:00Z')"
        )
        conn.execute(
            "INSERT INTO task(id, party_id, title, created_at) "
            "VALUES ('t1', 'p1', 'Chris to call back', '2026-10-09T00:00:00Z')"
        )
        conn.execute(
            "INSERT INTO interaction(id, party_id, channel, direction, occurred_at) "
            "VALUES ('i1', 'p1', 'call', 'outbound', '2026-10-09T14:20:00Z')"
        )
        # Simulate the P1 shape: drop the P2 columns and tables, reset version.
        conn.execute("DROP INDEX IF EXISTS idx_task_interaction")
        conn.execute("ALTER TABLE task DROP COLUMN interaction_id")
        for col in ("purpose", "placed_by", "duration_s", "subject", "thread_id"):
            conn.execute(f"ALTER TABLE interaction DROP COLUMN {col}")
        conn.execute("DROP TABLE tombstone")
        conn.execute("DROP TABLE privacy_audit")
        conn.execute("UPDATE schema_meta SET value = '1' WHERE key = 'version'")
        conn.close()

        conn = connect(self.path)
        self.assertIn("interaction_id", columns(conn, "task"))
        self.assertIn("purpose", columns(conn, "interaction"))
        self.assertIn("tombstone", objects(conn, "table"))
        task = conn.execute("SELECT party_id, title, interaction_id FROM task WHERE id = 't1'").fetchone()
        self.assertEqual(tuple(task), ("p1", "Chris to call back", None))
        row = conn.execute(
            "SELECT purpose, placed_by, duration_s, subject, thread_id FROM interaction WHERE id = 'i1'"
        ).fetchone()
        self.assertEqual(tuple(row), ("", "", None, "", ""))
        self.assertEqual(
            conn.execute("SELECT display_name FROM party WHERE id = 'p1'").fetchone()[0], "Fixture Lead"
        )
        self.assertEqual(
            conn.execute("SELECT value FROM schema_meta WHERE key = 'version'").fetchone()[0], "2"
        )
        conn.close()

        # Second open is idempotent.
        conn = connect(self.path)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM task").fetchone()[0], 1)
        conn.close()

    def test_newer_version_marker_is_not_lowered(self) -> None:
        conn = connect(self.path)
        conn.execute("UPDATE schema_meta SET value = '3' WHERE key = 'version'")
        conn.close()
        conn = connect(self.path)
        self.assertEqual(
            conn.execute("SELECT value FROM schema_meta WHERE key = 'version'").fetchone()[0], "3"
        )
        conn.close()

    def test_tombstones_store_kind_and_hmac_only(self) -> None:
        conn = connect(self.path)
        for kind in ("identity", "message", "opt_out", "do_not_contact"):
            conn.execute(
                "INSERT INTO tombstone(kind, hmac, created_at) VALUES (?, ?, '2026-12-29T00:00:00Z')",
                (kind, "0" * 64),
            )
        with self.assertRaises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO tombstone(kind, hmac, created_at) VALUES ('phone', 'x', '2026-12-29T00:00:00Z')"
            )
        self.assertEqual(columns(conn, "tombstone"), {"kind", "hmac", "created_at", "reason"})
        conn.close()

    def test_privacy_audit_is_append_only_and_mode_checked(self) -> None:
        conn = connect(self.path)
        conn.execute(
            "INSERT INTO privacy_audit(at, run_id, operation, mode) "
            "VALUES ('2026-12-29T00:00:00Z', 'run-1', 'retention', 'dry_run')"
        )
        with self.assertRaises(sqlite3.DatabaseError):
            conn.execute("UPDATE privacy_audit SET outcome = 'changed'")
        with self.assertRaises(sqlite3.DatabaseError):
            conn.execute("DELETE FROM privacy_audit")
        with self.assertRaises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO privacy_audit(at, run_id, operation, mode) "
                "VALUES ('2026-12-29T00:00:00Z', 'run-2', 'retention', 'delete_all')"
            )
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM privacy_audit").fetchone()[0], 1)
        cols = columns(conn, "privacy_audit")
        for banned in ("phone", "name", "email", "body", "before_json", "after_json"):
            self.assertNotIn(banned, cols)
        conn.close()

    def test_privacy_modes_default_off_and_unknown_is_off(self) -> None:
        for name in ("CRM_RETENTION_MODE", "CRM_FORGET_MODE"):
            self.assertEqual(privacy_mode(name, {}), "off")
            self.assertEqual(privacy_mode(name, {name: ""}), "off")
            self.assertEqual(privacy_mode(name, {name: "yes"}), "off")
            self.assertEqual(privacy_mode(name, {name: "DRY_RUN"}), "dry_run")
            self.assertEqual(privacy_mode(name, {name: "enforce"}), "enforce")

    def test_pr1_adds_no_deletion_path(self) -> None:
        crm = Path(__file__).resolve().parents[1]
        source = "\n".join(p.read_text() for p in sorted(crm.glob("*.py")))
        self.assertNotIn("DELETE FROM tombstone", source)
        self.assertNotIn("DELETE FROM privacy_audit", source)
        # Nightly retention (PR 8) and forget-me (PR 9) are the only CRM modules allowed to delete interactions.
        others = "\n".join(q.read_text() for q in sorted(crm.glob("*.py")) if q.name not in ("retention.py", "forget.py"))
        self.assertNotIn("DELETE FROM interaction", others)


if __name__ == "__main__":
    unittest.main()
