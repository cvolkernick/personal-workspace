"""CRM P2 PR 8 retention. Synthetic fixtures and an injected clock only."""

from __future__ import annotations

import json
import os
import socket
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from workflows.crm import backup as bk
from workflows.crm import retention
from workflows.crm.core import CrmDB
from workflows.crm.tests.test_backup import KEY, FakeDrive

NOW = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)


class RetentionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from workflows.crm.tests import test_backup
        test_backup.BackupTests.setUpClass()
        cls.public = test_backup.BackupTests.public
        cls.home = test_backup.BackupTests.home

    @classmethod
    def tearDownClass(cls):
        from workflows.crm.tests import test_backup
        test_backup.BackupTests.tearDownClass()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.relay = self.root / "relay"
        self.legacy = self.root / "legacy"
        self.relay.mkdir()
        self.legacy.mkdir()
        self.dbpath = self.root / "crm.db"
        self.db = CrmDB(self.dbpath)
        self.addCleanup(self.db.close)
        self.actor = self.db.actor_for_seat("grok")
        keyfile = self.root / "key"
        keyfile.write_bytes(KEY)
        keyfile.chmod(0o600)
        self.env = {
            "CRM_RETENTION_MODE": "enforce",
            bk.FLAG: "on",
            "CRM_BACKUP_DIR": str(self.root / "backups"),
            "CRM_BACKUP_GPG_PUBLIC_KEY": str(self.public),
            "CRM_BACKUP_GPG_HOME": str(self.home),
            "CRM_TOMBSTONE_KEY_FILE": str(keyfile),
            "BLAND_RELAY_STATE_DIR": str(self.relay),
            "CRM_BACKUP_LEGACY_DIR": str(self.legacy),
            "CRM_DB_PATH": str(self.dbpath),
        }
        for name in ("connect", "connect_ex"):
            patch = mock.patch.object(socket.socket, name, side_effect=AssertionError("network disabled"))
            patch.start()
            self.addCleanup(patch.stop)
        self.drive = FakeDrive()
        patch_env = mock.patch.dict(os.environ, {"CRM_TOMBSTONE_KEY_FILE": str(keyfile)}, clear=False)
        patch_env.start()
        self.addCleanup(patch_env.stop)
        self.pid = self.party("+12395550101")

    def party(self, phone, **extra):
        return self.db.create_party(self.actor, {
            "type": "customer", "display_name": "Fixture", "phone": phone, **extra,
        })[0]["id"]

    def interaction(self, pid, at, mid):
        return self.db.add_interaction(self.actor, {
            "party_id": pid, "channel": "sms", "direction": "in",
            "provider": "smsgate", "provider_msg_id": mid,
            "summary": "fixture", "occurred_at": at,
        })[0]["id"]

    def age(self, days, pid=None, mid=None):
        at = (NOW - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        return self.interaction(pid or self.pid, at, mid or f"m-{days}")

    def run_job(self, **kw):
        return retention.run(self.dbpath, env=self.env, now=NOW, drive=self.drive, **kw)

    def count(self, sql="SELECT count(*) FROM interaction"):
        return self.db.conn.execute(sql).fetchone()[0]

    def force_enforce(self):
        self.db.conn.execute(
            "INSERT OR REPLACE INTO schema_meta(key, value) VALUES (?, '7')",
            (retention.COUNTER,),
        )

    def test_boundary_179_180_181_days(self):
        kept_179 = self.age(179, mid="d179")
        kept_180 = self.age(180, mid="d180")
        gone_181 = self.age(181, mid="d181")
        self.force_enforce()
        result = self.run_job()
        self.assertEqual(result["outcome"], "success")
        ids = {r[0] for r in self.db.conn.execute("SELECT id FROM interaction")}
        self.assertIn(kept_179, ids)
        self.assertIn(kept_180, ids)
        self.assertNotIn(gone_181, ids)

    def test_dry_run_changes_nothing(self):
        old = self.age(200, mid="old")
        self.env["CRM_RETENTION_MODE"] = "dry_run"
        before = self.count()
        result = self.run_job()
        self.assertEqual(result["outcome"], "preview")
        self.assertTrue(result["dry_run"])
        self.assertEqual(self.count(), before)
        self.assertEqual(self.db.conn.execute("SELECT count(*) FROM tombstone").fetchone()[0], 0)
        self.assertEqual(self.drive.files, {})
        self.assertEqual(self.db.conn.execute("SELECT id FROM interaction").fetchone()[0], old)

    def test_first_seven_runs_never_delete(self):
        self.age(200, mid="old")
        for n in range(1, 8):
            result = self.run_job()
            self.assertEqual(result["outcome"], "preview", n)
            self.assertTrue(result["forced_dry_run"], n)
            self.assertEqual(self.count(), 1, n)
        result = self.run_job()
        self.assertEqual(result["outcome"], "success")
        self.assertEqual(self.count(), 0)

    def test_flag_off_does_nothing(self):
        self.age(200, mid="old")
        for value in (None, "off", "unexpected"):
            if value is None:
                self.env.pop("CRM_RETENTION_MODE", None)
            else:
                self.env["CRM_RETENTION_MODE"] = value
            result = self.run_job()
            self.assertEqual(result["outcome"], "disabled")
            self.assertEqual(self.count(), 1)
        self.assertEqual(
            self.db.conn.execute(
                "SELECT value FROM schema_meta WHERE key=?", (retention.COUNTER,)
            ).fetchone(),
            None,
        )

    def test_backup_failure_deletes_nothing(self):
        self.age(200, mid="old")
        self.force_enforce()
        self.drive.fail = True
        result = self.run_job()
        self.assertEqual(result["outcome"], "backup_failed")
        self.assertEqual(self.count(), 1)
        self.assertEqual(self.db.conn.execute("SELECT count(*) FROM tombstone").fetchone()[0], 0)

    def test_abort_thresholds(self):
        self.force_enforce()
        self.db.conn.execute(
            "INSERT OR REPLACE INTO schema_meta(key, value) VALUES (?, '0')",
            (retention.PREVIOUS,),
        )
        # previous 0 => limit is 50. 51 candidates abort.
        for i in range(51):
            self.age(200, mid=f"many-{i}")
        result = self.run_job()
        self.assertEqual(result["outcome"], "aborted_threshold")
        self.assertEqual(self.count(), 51)

        self.db.conn.execute("DELETE FROM interaction")
        self.db.conn.execute(
            "INSERT OR REPLACE INTO schema_meta(key, value) VALUES (?, '300')",
            (retention.PREVIOUS,),
        )
        for i in range(501):
            self.age(200, mid=f"cap-{i}")
        result = self.run_job()
        self.assertEqual(result["outcome"], "aborted_threshold")
        self.assertEqual(self.count(), 501)

    def test_replay_does_not_recreate_purged_rows(self):
        self.age(200, mid="smsgate:gone")
        self.force_enforce()
        self.assertEqual(self.run_job()["outcome"], "success")
        self.assertEqual(self.count(), 0)
        with self.assertRaises(Exception) as caught:
            self.db.add_interaction(self.actor, {
                "party_id": self.pid, "channel": "sms", "direction": "in",
                "provider": "smsgate", "provider_msg_id": "smsgate:gone",
                "occurred_at": (NOW - timedelta(days=200)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            })
        self.assertEqual(getattr(caught.exception, "status", None), 409)
        self.assertEqual(self.count(), 0)

        from workflows.crm import ingest as ing
        worker = ing.Ingestor(self.db, key=KEY, environ={ing.FLAG: "on", "CRM_TOMBSTONE_KEY_FILE": self.env["CRM_TOMBSTONE_KEY_FILE"]})
        result = worker.ingest({
            "channel": "sms", "direction": "inbound", "provider": "smsgate",
            "provider_msg_id": "smsgate:gone", "from_addr": "+12395550101",
            "to_addr": "+19043343975", "occurred_at": "2026-12-01T00:00:00Z",
        })
        self.assertEqual(result, "blocked")
        self.assertEqual(self.count(), 0)

    def test_holds_are_respected(self):
        held = self.party("+12075550101")
        self.db.add_task(self.actor, {"party_id": held, "title": "Call back"})
        old = self.age(200, pid=held, mid="held-old")
        gone = self.age(200, mid="free-old")
        self.force_enforce()
        result = self.run_job()
        self.assertEqual(result["outcome"], "success")
        ids = {r[0] for r in self.db.conn.execute("SELECT id FROM interaction")}
        self.assertIn(old, ids)
        self.assertNotIn(gone, ids)
        self.assertTrue(result["held"])
        self.assertEqual(result["held"][0]["flag"], "hold")

    def test_fallback_index_and_outbox_are_mirrored(self):
        self.age(200, mid="crm-old")
        index = self.relay / "caller_index.sqlite"
        conn = sqlite3.connect(index)
        conn.execute(
            """CREATE TABLE interaction (
                 provider TEXT, provider_msg_id TEXT, phone TEXT, channel TEXT,
                 direction TEXT, occurred_at TEXT,
                 PRIMARY KEY (provider, provider_msg_id))"""
        )
        old = (NOW - timedelta(days=200)).strftime("%Y-%m-%dT%H:%M:%SZ")
        recent = (NOW - timedelta(days=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
        conn.execute("INSERT INTO interaction VALUES ('bland','call:old','+12395550101','call','out',?)", (old,))
        conn.execute("INSERT INTO interaction VALUES ('bland','call:new','+12395550101','call','out',?)", (recent,))
        conn.commit()
        conn.close()
        outbox = self.relay / "crm_outbox.jsonl"
        outbox.write_text(
            json.dumps({"provider": "smsgate", "provider_msg_id": "smsgate:old", "direction": "out",
                        "to_addr": "+12395550101", "occurred_at": old}) + "\n"
            + json.dumps({"provider": "smsgate", "provider_msg_id": "smsgate:new", "direction": "out",
                          "to_addr": "+12395550101", "occurred_at": recent}) + "\n"
        )
        self.force_enforce()
        result = self.run_job()
        self.assertEqual(result["outcome"], "success")
        conn = sqlite3.connect(index)
        ids = {r[0] for r in conn.execute("SELECT provider_msg_id FROM interaction")}
        conn.close()
        self.assertEqual(ids, {"call:new"})
        lines = [json.loads(line) for line in outbox.read_text().splitlines() if line.strip()]
        self.assertEqual([r["provider_msg_id"] for r in lines], ["smsgate:new"])

    def test_on_read_purge_does_not_delete(self):
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "deploy" / "bland-relay"))
        # caller_context is loaded through bland_relay in production; import the file directly if possible.
        import importlib.util
        path = Path(__file__).resolve().parents[3] / "deploy" / "bland-relay" / "caller_context.py"
        spec = importlib.util.spec_from_file_location("caller_context_retention", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        index = self.relay / "caller_index.sqlite"
        store = mod.CallerIndex(index)
        old = (NOW - timedelta(days=200)).strftime("%Y-%m-%dT%H:%M:%SZ")
        store.upsert(("bland", "call:old", "+12395550101", "call", "out", "", "", "", "unknown", 0, old))
        report = store.purge(NOW)
        self.assertEqual(report["deleted"], 0)
        self.assertEqual(store.count(), 1)
        store.close()


if __name__ == "__main__":
    unittest.main()
