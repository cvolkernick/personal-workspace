"""CRM P2 PR 9 forget-me. Synthetic fixtures and an injected clock only."""

from __future__ import annotations

import json
import os
import socket
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from workflows.crm import backup as bk
from workflows.crm import forget
from workflows.crm.api import dispatch
from workflows.crm.auth import CrmError
from workflows.crm.core import CrmDB
from workflows.crm.tests.test_backup import KEY, FakeDrive

NOW = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
PHONE = "+12395550101"
OTHER = "+12395550102"


class ForgetTests(unittest.TestCase):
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
            "CRM_FORGET_MODE": "enforce",
            bk.FLAG: "on",
            "CRM_BACKUP_DIR": str(self.root / "backups"),
            "CRM_BACKUP_GPG_PUBLIC_KEY": str(self.public),
            "CRM_BACKUP_GPG_HOME": str(self.home),
            "CRM_TOMBSTONE_KEY_FILE": str(keyfile),
            "BLAND_RELAY_STATE_DIR": str(self.relay),
            "CRM_BACKUP_LEGACY_DIR": str(self.legacy),
        }
        patch_env = mock.patch.dict(os.environ, {"CRM_TOMBSTONE_KEY_FILE": str(keyfile)}, clear=False)
        patch_env.start()
        self.addCleanup(patch_env.stop)
        for name in ("connect", "connect_ex"):
            patch = mock.patch.object(socket.socket, name, side_effect=AssertionError("network disabled"))
            patch.start()
            self.addCleanup(patch.stop)
        self.drive = FakeDrive()
        self.pid = self.party(PHONE, name="Target")
        self.other = self.party(OTHER, name="Other")

    def party(self, phone, name="Fixture"):
        return self.db.create_party(self.actor, {
            "type": "customer", "display_name": name, "phone": phone,
            "vehicle": {"make": "Kia", "model": "Rio", "plate": "ABC123"},
        })[0]["id"]

    def preview(self, phone=PHONE, now=NOW):
        return forget.preview(self.dbpath, phone, env=self.env, now=now)

    def confirm(self, token, phone=PHONE, now=NOW, dry_run=False, ref="chris-ok-1", **kw):
        return forget.confirm(
            self.dbpath, phone, token=token, confirmation_ref=ref, dry_run=dry_run,
            env=self.env, now=now, drive=self.drive, **kw,
        )

    def parties(self):
        return {r[0] for r in self.db.conn.execute("SELECT id FROM party")}

    def test_three_rehearsals_delete_nothing(self):
        for i in range(3):
            preview = self.preview()
            self.assertIn("confirm_token", preview)
            result = self.confirm(preview["confirm_token"], dry_run=True, ref=f"rehearsal-{i}")
            self.assertEqual(result["outcome"], "preview")
            self.assertEqual(result["deleted"], 0)
            self.assertIn(self.pid, self.parties())
        self.assertEqual(self.db.conn.execute("SELECT count(*) FROM privacy_audit WHERE confirmation_ref LIKE 'rehearsal-%'").fetchone()[0], 3)

    def test_preview_is_default_and_flag_off_deletes_nothing(self):
        preview = self.preview()
        self.assertTrue(preview["dry_run"])
        self.assertIn(self.pid, self.parties())
        self.env["CRM_FORGET_MODE"] = "off"
        result = self.confirm(preview["confirm_token"], dry_run=False)
        self.assertEqual(result["outcome"], "disabled")
        self.assertIn(self.pid, self.parties())

    def test_confirmed_forget_deletes_contact_and_keeps_vehicle_and_other_contact(self):
        self.db.add_note(self.actor, {"party_id": self.pid, "body": "private note"})
        self.db.add_interaction(self.actor, {
            "party_id": self.pid, "channel": "sms", "direction": "in",
            "provider": "smsgate", "provider_msg_id": "smsgate:forget-me",
            "occurred_at": "2026-12-01T00:00:00Z",
        })
        (self.relay / "crm_outbox.jsonl").write_text(json.dumps({
            "provider": "smsgate", "from_addr": PHONE, "provider_msg_id": "smsgate:forget-me",
        }) + "\n" + json.dumps({
            "provider": "smsgate", "from_addr": OTHER, "provider_msg_id": "keep",
        }) + "\n")
        (self.legacy / "store.json").write_text(json.dumps({
            "leads": {
                self.pid: {"id": self.pid, "phone": PHONE},
                self.other: {"id": self.other, "phone": OTHER},
            }
        }))
        (self.relay / "first_contact_audit.jsonl").write_text(json.dumps({
            "to": PHONE, "at": "2026-12-01T00:00:00Z", "body": "hello",
        }) + "\n")
        preview = self.preview()
        result = self.confirm(preview["confirm_token"])
        self.assertEqual(result["outcome"], "success", result)
        self.assertNotIn(self.pid, self.parties())
        self.assertIn(self.other, self.parties())
        vehicles = self.db.conn.execute("SELECT party_id, make FROM vehicle").fetchall()
        self.assertTrue(any(row[1] == "Kia" for row in vehicles))
        self.assertFalse(any(row[0] == self.pid for row in vehicles))
        outbox = (self.relay / "crm_outbox.jsonl").read_text()
        self.assertNotIn(PHONE, outbox)
        self.assertIn(OTHER, outbox)
        store = json.loads((self.legacy / "store.json").read_text())
        self.assertNotIn(self.pid, store["leads"])
        self.assertIn(self.other, store["leads"])
        fc = (self.relay / "first_contact_audit.jsonl").read_text()
        self.assertNotIn(PHONE, fc)
        self.assertIn("hash", fc)
        audit = self.db.conn.execute(
            "SELECT confirmation_ref FROM privacy_audit WHERE operation='forget' AND confirmation_ref='chris-ok-1'"
        ).fetchall()
        self.assertTrue(audit)
        blob = " ".join(
            (r[0] or "") + (r[1] or "")
            for r in self.db.conn.execute("SELECT before_json, after_json FROM audit")
        )
        self.assertNotIn(PHONE, blob)
        self.assertNotIn("Target", blob)

    def test_non_grok_seats_are_forbidden(self):
        for seat in ("alexandra", "buzz", "roadside-pipeline", "chris", "relay", "gmail-poller", "caller-context"):
            status, body = dispatch(
                self.db, "DELETE", "/v1/contacts/by-phone?pn=" + PHONE.replace("+", "%2B"),
                {"Authorization": "Bearer " + self._token(seat)},
                b"",
            )
            self.assertEqual(status, 403, (seat, status, body))
        self.assertIn(self.pid, self.parties())

    def _token(self, seat):
        issued = self.db.issue_token(seat)
        return issued["token"]

    def test_expired_reused_and_stale_tokens(self):
        preview = self.preview()
        token = preview["confirm_token"]
        with self.assertRaises(CrmError) as expired:
            self.confirm(token, now=NOW + timedelta(minutes=11))
        self.assertEqual(expired.exception.status, 409)

        preview = self.preview()
        token = preview["confirm_token"]
        first = self.confirm(token, dry_run=True)
        self.assertEqual(first["outcome"], "preview")
        with self.assertRaises(CrmError) as reused:
            self.confirm(token, dry_run=True)
        self.assertEqual(reused.exception.status, 409)

        preview = self.preview()
        token = preview["confirm_token"]
        self.db.add_note(self.actor, {"party_id": self.pid, "body": "changed"})
        with self.assertRaises(CrmError) as stale:
            self.confirm(token)
        self.assertEqual(stale.exception.status, 409)
        self.assertIn(self.pid, self.parties())

    def test_holds_are_respected(self):
        self.db.add_task(self.actor, {"party_id": self.pid, "title": "Call back"})
        preview = self.preview()
        self.assertEqual(preview["outcome"], "held")
        self.assertNotIn("confirm_token", preview)
        self.assertIn(self.pid, self.parties())

    def test_backup_failure_deletes_nothing(self):
        preview = self.preview()
        self.env[bk.FLAG] = "off"
        result = self.confirm(preview["confirm_token"])
        self.assertEqual(result["outcome"], "backup_failed")
        self.assertIn(self.pid, self.parties())

    def test_partial_relay_failure_is_retried(self):
        (self.relay / "crm_outbox.jsonl").write_text(json.dumps({"from_addr": PHONE, "provider_msg_id": "x"}) + "\n")
        preview = self.preview()
        result = self.confirm(preview["confirm_token"], fail_relay=True)
        self.assertEqual(result["outcome"], "pending_relay")
        self.assertNotIn(self.pid, self.parties())
        self.assertEqual(self.db.conn.execute("SELECT count(*) FROM forget_pending").fetchone()[0], 1)
        retry = forget.cleanup_pending(self.dbpath, self.env)
        self.assertEqual(retry["pending"], 0)
        self.assertNotIn(PHONE, (self.relay / "crm_outbox.jsonl").read_text())

    def test_tombstone_blocks_reimport(self):
        preview = self.preview()
        result = self.confirm(preview["confirm_token"])
        self.assertEqual(result["outcome"], "success", result)
        with self.assertRaises(CrmError) as caught:
            self.db.create_party(self.actor, {"type": "customer", "display_name": "Again", "phone": PHONE})
        self.assertEqual(caught.exception.status, 409)
        self.assertNotIn(self.pid, self.parties())

    def test_retention_redacts_duplicate_copies(self):
        from workflows.crm import retention
        old = (NOW - timedelta(days=200)).strftime("%Y-%m-%dT%H:%M:%SZ")
        iid = self.db.add_interaction(self.actor, {
            "party_id": self.other, "channel": "sms", "direction": "in",
            "provider": "smsgate", "provider_msg_id": "smsgate:old-copy",
            "summary": "secret-summary", "occurred_at": old,
        })[0]["id"]
        self.db.conn.execute(
            "UPDATE party SET ext_json=? WHERE id=?",
            (json.dumps({"roadside_lead": {"events": [{"at": old, "text": "secret-summary"}]}}), self.other),
        )
        self.db.conn.execute(
            "INSERT INTO audit(at, actor_seat, actor_cred_id, entity, entity_id, op, before_json, after_json) VALUES (?,?,?,?,?,?,?,?)",
            (old, "grok", "cred", "interaction", iid, "create", None, json.dumps({"summary": "secret-summary", "id": iid})),
        )
        self.db.conn.commit()
        env = dict(self.env)
        env["CRM_RETENTION_MODE"] = "enforce"
        self.db.conn.execute(
            "INSERT OR REPLACE INTO schema_meta(key, value) VALUES ('retention_nightly_runs', '7')"
        )
        self.db.conn.commit()
        result = retention.run(self.dbpath, env=env, now=NOW, drive=self.drive)
        self.assertEqual(result["outcome"], "success", result)
        blob = " ".join(
            (r[0] or "") + (r[1] or "")
            for r in self.db.conn.execute("SELECT before_json, after_json FROM audit")
        )
        self.assertNotIn("secret-summary", blob)
        ext = self.db.conn.execute("SELECT ext_json FROM party WHERE id=?", (self.other,)).fetchone()[0]
        self.assertNotIn("secret-summary", ext)
