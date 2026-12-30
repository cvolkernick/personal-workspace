"""CRM P2 PR 7 backup and restore tests. Synthetic data and fixture keys only."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import socket
import sqlite3
import stat
import subprocess
import tempfile
import unittest
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from workflows.crm import backup as bk
from workflows.crm import privacy
from workflows.crm.core import CrmDB
from workflows.crm.ingest import tombstone_hmac

NOW = datetime(2026, 12, 30, 14, 0, tzinfo=timezone.utc)
KEY = b"synthetic-backup-tombstone-key-00001"


class FakeDrive:
    def __init__(self):
        self.files = {}
        self.fail = False
        self.corrupt = False

    def check(self):
        pass

    def put(self, run_id, name, path):
        if self.fail:
            raise OSError("fixture upload failure")
        key = f"{run_id}-{name}"
        if key in self.files:
            raise AssertionError("backup rewrite")
        self.files[key] = path.read_bytes()
        return key

    def digest(self, file_id):
        data = b"corrupt" if self.corrupt else self.files[file_id]
        return hashlib.sha256(data).hexdigest()


class BackupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.keys = tempfile.TemporaryDirectory(prefix="crm-fixture-gpg-")
        cls.home = Path(cls.keys.name)
        cls.home.chmod(0o700)
        base = ["gpg", "--batch", "--no-tty", "--homedir", str(cls.home),
                "--pinentry-mode", "loopback", "--passphrase", ""]
        subprocess.run(
            base + ["--quick-generate-key", "CRM Fixture <fixture@example.invalid>",
                    "default", "default", "never"],
            check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        cls.public = cls.home / "public.asc"
        cls.public.write_bytes(subprocess.run(
            base + ["--armor", "--export", "fixture@example.invalid"],
            check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        ).stdout)

    @classmethod
    def tearDownClass(cls):
        subprocess.run(["gpgconf", "--homedir", str(cls.home), "--kill", "gpg-agent"],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
        cls.keys.cleanup()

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
            bk.FLAG: "on",
            "CRM_BACKUP_DIR": str(self.root / "backups"),
            "CRM_BACKUP_GPG_PUBLIC_KEY": str(self.public),
            "CRM_BACKUP_GPG_HOME": str(self.home),
            "CRM_TOMBSTONE_KEY_FILE": str(keyfile),
            "BLAND_RELAY_STATE_DIR": str(self.relay),
            "CRM_BACKUP_LEGACY_DIR": str(self.legacy),
            "CRM_RETENTION_MODE": "off",
            "CRM_FORGET_MODE": "off",
        }
        for name in ("connect", "connect_ex"):
            patch = mock.patch.object(socket.socket, name, side_effect=AssertionError("network disabled"))
            patch.start()
            self.addCleanup(patch.stop)
        self.drive = FakeDrive()
        self.pid = self.party("+12395550101", "Fixture Alpha")
        self.old = self.interaction(self.pid, "2026-01-01T00:00:00Z", "m-old")

    def party(self, phone, name="Fixture Contact", **extra):
        return self.db.create_party(self.actor, {
            "type": "customer", "display_name": name, "phone": phone, **extra,
        })[0]["id"]

    def interaction(self, pid, at, mid):
        return self.db.add_interaction(self.actor, {
            "party_id": pid, "channel": "sms", "direction": "in",
            "provider": "smsgate", "provider_msg_id": mid,
            "summary": "Private fixture summary", "occurred_at": at,
        })[0]["id"]

    def backup(self, **kw):
        result = bk.create_backup(self.dbpath, env=self.env, drive=self.drive, now=NOW, **kw)
        return Path(result["local"])

    def rows(self, path, sql, params=()):
        with contextlib.closing(sqlite3.connect(path)) as conn:
            return conn.execute(sql, params).fetchall()

    def tombstone(self, kind, value):
        self.db.conn.execute(
            "INSERT INTO tombstone(kind,hmac,created_at) VALUES (?,?,?)",
            (kind, tombstone_hmac(KEY, kind, value), "2026-12-30T00:00:00Z"),
        )

    def cli(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = bk.main(["--db", str(self.dbpath), *args], env=self.env)
        return code, json.loads(out.getvalue())

    def test_backup_includes_wal_auxiliary_files_and_verified_copies(self):
        self.db.conn.execute("PRAGMA wal_autocheckpoint=0")
        self.interaction(self.pid, "2026-12-01T00:00:00Z", "wal-message")
        (self.legacy / "store.json").write_text('{"leads": {}}')
        (self.relay / "crm_outbox.jsonl").write_text('{"fixture": 1}\n')
        with contextlib.closing(sqlite3.connect(self.relay / "caller_index.sqlite")) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("CREATE TABLE calls(id TEXT)")
            conn.execute("INSERT INTO calls VALUES ('fixture-call')")
            conn.commit()
            run = self.backup()
        self.assertEqual(stat.S_IMODE(run.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(run.parent.stat().st_mode), 0o700)
        for p in run.iterdir():
            self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o600)
        encrypted = (run / bk.BUNDLE).read_bytes()
        self.assertNotIn(b"Fixture Alpha", encrypted)
        self.assertNotIn(b"SQLite format", encrypted)
        self.assertEqual(len(self.drive.files), 2)
        with bk.open_backup(run, self.env, drive=self.drive, verify_remote=True) as (inner, paths, _):
            self.assertEqual(set(paths), {
                "crm.db", "legacy/store.json", "relay/crm_outbox.jsonl", "relay/caller_index.sqlite",
            })
            self.assertEqual(self.rows(paths["crm.db"], "SELECT count(*) FROM interaction"), [(2,)])
            self.assertEqual(self.rows(paths["relay/caller_index.sqlite"], "SELECT id FROM calls"), [("fixture-call",)])
        manifest = json.loads((run / bk.MANIFEST).read_text())
        self.assertEqual(manifest["retention_days"], 30)
        self.assertNotIn("Fixture Alpha", json.dumps(manifest))

    def test_first_contact_copy_keeps_only_hash_and_timestamp(self):
        source = self.relay / "first_contact_audit.jsonl"
        original = json.dumps({
            "at": "2026-12-01T00:00:00Z", "to": "+12395550101",
            "name": "Fixture Alpha", "event": "add",
        }) + "\n"
        source.write_text(original)
        run = self.backup()
        with bk.open_backup(run, self.env) as (_, paths, _):
            row = json.loads(paths["relay/first_contact_audit.jsonl"].read_text())
        self.assertEqual(set(row), {"hash", "at"})
        self.assertEqual(row["hash"], tombstone_hmac(KEY, "identity", "+12395550101"))
        self.assertEqual(row["at"], "2026-12-01T00:00:00Z")
        self.assertEqual(source.read_text(), original)

    def test_integrity_failure_aborts_before_encryption(self):
        with mock.patch.object(bk, "_integrity", side_effect=privacy.PrivacyError("database integrity check failed")):
            with mock.patch.object(bk, "encrypt") as encrypt:
                with self.assertRaises(privacy.PrivacyError):
                    self.backup()
                encrypt.assert_not_called()
        self.assertEqual(self.drive.files, {})
        self.assertEqual(self.db.conn.execute(
            "SELECT outcome FROM privacy_audit ORDER BY id DESC LIMIT 1"
        ).fetchone()[0], "failed")

    def test_local_and_drive_failures_abort(self):
        root = Path(self.env["CRM_BACKUP_DIR"])
        root.mkdir(mode=0o755)
        root.chmod(0o755)
        with self.assertRaisesRegex(privacy.PrivacyError, "mode 700"):
            self.backup()
        root.chmod(0o700)
        for mode in ("fail", "corrupt"):
            with self.subTest(mode=mode):
                setattr(self.drive, mode, True)
                with self.assertRaises(privacy.PrivacyError):
                    self.backup()
                setattr(self.drive, mode, False)
        for run in root.iterdir():
            self.assertFalse((run / bk.COMPLETE).exists())
            with self.assertRaises(privacy.PrivacyError):
                with bk.open_backup(run, self.env):
                    pass
        failures = self.rows(self.dbpath, "SELECT count(*) FROM privacy_audit WHERE outcome='failed'")
        self.assertEqual(failures, [(3,)])

    def test_backups_are_distinct_and_never_rewritten(self):
        first = self.backup()
        before = {p.name: p.read_bytes() for p in first.iterdir()}
        second = self.backup()
        self.assertNotEqual(first, second)
        self.assertEqual(before, {p.name: p.read_bytes() for p in first.iterdir()})
        with self.assertRaises(FileExistsError):
            bk._write_new(first / bk.BUNDLE, b"replacement")
        report = bk.inventory(self.env, now=datetime.now(timezone.utc) + timedelta(days=31))
        self.assertEqual(len(report["backups"]), 2)
        self.assertTrue(all(r["older_than_30_days"] for r in report["backups"]))
        self.assertTrue(first.exists() and second.exists())

    def test_checksum_mismatch_blocks_restore(self):
        run = self.backup()
        with open(run / bk.BUNDLE, "ab") as f:
            f.write(b"x")
        output = self.root / "restored.db"
        with self.assertRaisesRegex(privacy.PrivacyError, "checksum mismatch"):
            bk.restore(self.dbpath, run, env=self.env, output=output, apply=True)
        self.assertFalse(output.exists())

    def test_dry_run_holds_followups_and_rentals_without_pii(self):
        follow = self.party("+12075550101", "Follow Contact")
        self.db.add_task(self.actor, {"party_id": follow, "title": "Private follow-up"})
        active = self.party("+12075550102", "Active Contact", ext={
            "rentals": [{"start_at": "2026-12-29", "end_at": "2027-01-02"}]})
        upcoming = self.party("+12075550103", "Upcoming Contact", ext={
            "turo_booking": {"status": "upcoming"}})
        ended = self.party("+12075550104", "Ended Contact", ext={
            "rentals": [{"status": "completed"}]})
        for n, pid in enumerate((follow, active, upcoming, ended)):
            self.interaction(pid, "2026-01-01T00:00:00Z", f"held-{n}")
        bad = self.interaction(self.pid, "2026-01-01T00:00:00Z", "bad-date")
        self.db.conn.execute("UPDATE interaction SET occurred_at='unknown' WHERE id=?", (bad,))
        self.interaction(self.pid, "2026-12-29T00:00:00Z", "recent")
        (self.legacy / "store.json").write_text('{"leads":{"x":{"name":"Fixture Alpha"}}}')
        before = self.dbpath.read_bytes()
        changes = self.db.conn.total_changes
        report = bk.dry_run(self.dbpath, env=self.env, now=NOW)
        self.assertEqual(set(report["ids"]["interaction"]), {
            self.old,
            self.db.conn.execute("SELECT id FROM interaction WHERE party_id=?", (ended,)).fetchone()[0],
        })
        self.assertEqual({r["contact_id"] for r in report["held"]}, {follow, active, upcoming})
        self.assertEqual(report["unparseable"], [bad])
        self.assertEqual(report["deleted"], 0)
        rendered = json.dumps(report)
        for secret in ("Fixture Alpha", "+12395550101", "Private fixture summary", "Private follow-up"):
            self.assertNotIn(secret, rendered)
        self.assertEqual(before, self.dbpath.read_bytes())
        self.assertEqual(changes, self.db.conn.total_changes)
        forget = bk.dry_run(self.dbpath, env=self.env, kind="forget", contact_id=follow, now=NOW)
        self.assertEqual(forget["counts"], {})
        self.assertEqual(forget["held"][0]["reasons"], ["open_followup"])
        other = bk.dry_run(self.dbpath, env=self.env, kind="forget", contact_id=self.pid, now=NOW)
        self.assertEqual(other["ids"]["party"], [self.pid])
        self.assertNotIn("vehicle", other["counts"])

    def test_empty_selection_skips_backup(self):
        result = bk.create_backup(
            self.dbpath, env=self.env, drive=self.drive, kind="retention",
            now=datetime(2025, 12, 1, tzinfo=timezone.utc),
        )
        self.assertTrue(result["skipped"])
        self.assertEqual(self.drive.files, {})

    def test_privacy_audit_rejects_pii_and_is_append_only(self):
        run = bk._new_run()
        privacy.write_audit(self.db.conn, run_id=run, operation="dry_run", outcome="preview",
                            counts={"party": 1}, ids={"party": [self.pid]})
        for bad in (
            {"ids": {"party": ["+12395550101"]}},
            {"ids": {"party": ["person@example.com"]}},
            {"seat": "Fixture Alpha"},
            {"counts": {"person@example.com": 1}},
            {"cutoff": "2026-12-30 private"},
        ):
            args = {"run_id": run, "operation": "backup", "outcome": "success", **bad}
            with self.subTest(bad=bad), self.assertRaises(privacy.PrivacyError):
                privacy.write_audit(self.db.conn, **args)
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.conn.execute("UPDATE privacy_audit SET outcome='failed'")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.conn.execute("DELETE FROM privacy_audit")

    def test_default_restore_reinserts_only_run_rows_into_separate_file(self):
        recent = self.interaction(self.pid, "2026-12-29T00:00:00Z", "recent")
        run = self.backup(kind="retention")
        self.db.conn.execute("DELETE FROM interaction WHERE id IN (?,?)", (self.old, recent))
        later = self.interaction(self.pid, "2026-12-30T00:00:00Z", "later")
        output = self.root / "restored.db"
        preview = bk.restore(self.dbpath, run, env=self.env, output=output)
        self.assertTrue(preview["dry_run"])
        self.assertFalse(output.exists())
        result = bk.restore(self.dbpath, run, env=self.env, output=output, apply=True)
        self.assertEqual(result["counts"]["interaction"], 1)
        restored = {r[0] for r in self.rows(output, "SELECT id FROM interaction")}
        self.assertEqual(restored, {self.old, later})
        self.assertEqual({r[0] for r in self.rows(self.dbpath, "SELECT id FROM interaction")}, {later})
        self.assertTrue(Path(str(output) + ".store.json").exists())
        with self.assertRaises(privacy.PrivacyError):
            bk.restore(self.dbpath, run, env=self.env, output=output, apply=True)

    def test_restores_preserve_permanent_tombstones_and_suppressions(self):
        other = self.party("+12075550109", "Forgotten Contact")
        self.interaction(other, "2026-01-01T00:00:00Z", "forgotten-message")
        self.db.add_note(self.actor, {"party_id": other, "body": "Private note"})
        run = self.backup(kind="retention")
        full_run = self.backup()
        self.tombstone("identity", "+12075550109")
        self.tombstone("message", "m-old")
        self.db.suppress(self.actor, ["+12395550101"], "opt-out")
        credential = self.db.issue_token("buzz")
        self.db.conn.execute("UPDATE credential SET revoked=1 WHERE id=?", (credential["cred_id"],))

        partial = self.root / "partial.db"
        bk.restore(self.dbpath, run, env=self.env, output=partial, apply=True)
        # Existing live rows are preserved by a per-run restore; check a missing row.
        full = self.root / "full.db"
        bk.restore(self.dbpath, full_run, env=self.env, output=full, full=True, apply=True)
        self.assertEqual(self.rows(full, "SELECT id FROM party WHERE id=?", (other,)), [])
        self.assertEqual(self.rows(full, "SELECT count(*) FROM interaction"), [(0,)])
        self.assertEqual(self.rows(full, "SELECT count(*) FROM note"), [(0,)])
        for path in (partial, full):
            self.assertEqual(self.rows(path, "SELECT count(*) FROM tombstone"), [(2,)])
            self.assertEqual(self.rows(path, "SELECT count(*) FROM suppression"), [(1,)])
        self.assertEqual(self.rows(full, "SELECT revoked FROM credential WHERE id=?", (credential["cred_id"],)), [(1,)])
        self.assertEqual(self.rows(full, "SELECT count(*) FROM party_fts WHERE party_id=?", (other,)), [(0,)])

        self.db.conn.execute("DELETE FROM interaction WHERE id=?", (self.old,))
        partial2 = self.root / "partial2.db"
        bk.restore(self.dbpath, run, env=self.env, output=partial2, apply=True)
        self.assertEqual(self.rows(partial2, "SELECT id FROM interaction WHERE id=?", (self.old,)), [])

    def test_per_run_forget_restore_brings_back_contact_and_related_rows(self):
        other = self.party("+12075550108", "Recoverable Contact", tags=["fixture"])
        self.db.add_note(self.actor, {"party_id": other, "body": "Recover this note"})
        run = self.backup(kind="forget", contact_id=other)
        self.db.conn.execute("DELETE FROM party WHERE id=?", (other,))
        output = self.root / "contact.db"
        bk.restore(self.dbpath, run, env=self.env, output=output, apply=True)
        self.assertEqual(self.rows(output, "SELECT display_name FROM party WHERE id=?", (other,)), [("Recoverable Contact",)])
        self.assertEqual(self.rows(output, "SELECT count(*) FROM note WHERE party_id=?", (other,)), [(1,)])
        self.assertEqual(self.rows(output, "SELECT count(*) FROM party_fts WHERE party_id=?", (other,)), [(1,)])

    def test_live_full_restore_requires_stopped_writers_and_safety_backup(self):
        (self.legacy / "store.json").write_text('{"leads": {}}')
        run = self.backup()
        later = self.interaction(self.pid, "2026-12-30T00:00:00Z", "later")
        with self.assertRaises(privacy.PrivacyError):
            bk.restore(self.dbpath, run, env=self.env, full=True, apply=True, replace_live=True)
        self.drive.fail = True
        with self.assertRaises(privacy.PrivacyError):
            bk.restore(self.dbpath, run, env=self.env, full=True, apply=True,
                       replace_live=True, writers_stopped=True, drive=self.drive)
        self.assertEqual(len(self.rows(self.dbpath, "SELECT id FROM interaction WHERE id=?", (later,))), 1)
        self.drive.fail = False
        result = bk.restore(self.dbpath, run, env=self.env, full=True, apply=True,
                            replace_live=True, writers_stopped=True, drive=self.drive)
        self.assertTrue(result["safety_backup_id"])
        self.assertEqual(self.rows(self.dbpath, "SELECT id FROM interaction"), [(self.old,)])
        self.assertTrue((Path(result["auxiliary_output"]) / "legacy/store.json").exists())
        self.assertEqual(self.rows(self.dbpath, "PRAGMA integrity_check"), [("ok",)])

    def test_corrupt_full_restore_preserves_corrupt_file(self):
        run = self.backup()
        preserved_state = self.root / "current-state.db"
        bk._snapshot(self.dbpath, preserved_state)
        self.db.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        self.db.close()
        for suffix in ("-wal", "-shm"):
            p = Path(str(self.dbpath) + suffix)
            if p.exists():
                p.unlink()
        self.dbpath.write_bytes(b"corrupt fixture database")
        result = bk.restore(
            self.dbpath, run, env=self.env, full=True, apply=True, replace_live=True,
            writers_stopped=True, preservation_db=preserved_state, drive=self.drive,
        )
        self.assertEqual(
            (Path(result["preserved_corrupt_database"]) / self.dbpath.name).read_bytes(),
            b"corrupt fixture database",
        )
        self.assertEqual(self.rows(self.dbpath, "SELECT id FROM interaction"), [(self.old,)])

    def test_restore_requires_privacy_modes_off(self):
        run = self.backup()
        for mode in ("CRM_RETENTION_MODE", "CRM_FORGET_MODE"):
            env = {**self.env, mode: "dry_run"}
            with self.subTest(mode=mode), self.assertRaises(privacy.PrivacyError):
                bk.restore(self.dbpath, run, env=env, output=self.root / "x.db", apply=True)

    def test_rejects_private_encryption_key(self):
        secret = self.root / "secret.asc"
        secret.write_bytes(subprocess.run(
            ["gpg", "--batch", "--homedir", str(self.home), "--pinentry-mode", "loopback",
             "--passphrase", "", "--armor", "--export-secret-keys", "fixture@example.invalid"],
            check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        ).stdout)
        env = {**self.env, "CRM_BACKUP_GPG_PUBLIC_KEY": str(secret)}
        with self.assertRaisesRegex(privacy.PrivacyError, "public key only"):
            bk.create_backup(self.dbpath, env=env, drive=self.drive)

    def test_cli_defaults_to_preview_and_flag_is_off(self):
        self.env.pop(bk.FLAG)
        code, result = self.cli("backup")
        self.assertEqual(code, 0)
        self.assertTrue(result["dry_run"])
        code, result = self.cli("backup", "--apply")
        self.assertEqual(code, 1)
        self.assertIn("disabled", result["error"])
        code, result = self.cli("preview")
        self.assertEqual(code, 0)
        self.assertTrue(result["dry_run"])
        self.assertFalse(bk.enabled({}))
        self.assertEqual(self.rows(self.dbpath, "SELECT count(*) FROM privacy_audit"), [(0,)])


class DriveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        token = self.root / "drive.json"
        token.write_text(json.dumps({
            "refresh_token": "fixture-refresh", "client_id": "fixture-client",
            "client_secret": "fixture-secret",
        }))
        token.chmod(0o600)
        self.permissions = [{"type": "user", "role": "owner", "emailAddress": "owner@example.com"}]
        self.calls = []
        self.content = b""
        self.folder = "fixture_folder_123"
        self.store = bk.DriveStore({
            "CRM_BACKUP_DRIVE_FOLDER_ID": self.folder,
            "CRM_BACKUP_DRIVE_ALLOWED_PRINCIPALS": "owner@example.com",
            "CRM_BACKUP_DRIVE_TOKEN_FILE": str(token),
        }, opener=self)

    def open(self, req, timeout=None):
        self.calls.append((req.get_method(), req.full_url))
        url = req.full_url
        headers = {}
        if url == "https://oauth2.googleapis.com/token":
            body = json.dumps({"access_token": "fixture-access"}).encode()
        elif "/permissions?" in url:
            body = json.dumps({"permissions": self.permissions}).encode()
        elif "uploadType=resumable" in url:
            body = b""
            headers = {"Location": "https://www.googleapis.com/upload/drive/v3/files?upload_id=fixture"}
        elif "upload_id=fixture" in url:
            self.content = req.data
            body = json.dumps({"id": "uploaded_file", "parents": [self.folder]}).encode()
        elif "alt=media" in url:
            body = self.content
        else:
            body = json.dumps({
                "id": self.folder, "mimeType": "application/vnd.google-apps.folder", "trashed": False,
            }).encode()
        response = io.BytesIO(body)
        response.headers = headers
        return response

    def test_private_drive_upload_is_create_only_and_verifiable(self):
        self.store.check()
        path = self.root / "encrypted"
        path.write_bytes(b"fixture ciphertext")
        file_id = self.store.put("run-" + "a" * 32, bk.BUNDLE, path)
        self.assertEqual(self.store.digest(file_id), hashlib.sha256(b"fixture ciphertext").hexdigest())
        self.assertFalse(any(method in ("DELETE", "PATCH") for method, _ in self.calls))

    def test_shared_or_unapproved_drive_folder_is_rejected(self):
        for permission in (
            {"type": "anyone", "role": "reader"},
            {"type": "domain", "role": "reader"},
            {"type": "user", "role": "reader", "emailAddress": "other@example.com"},
        ):
            self.permissions = [permission]
            with self.subTest(permission=permission), self.assertRaises(privacy.PrivacyError):
                self.store.check()

    def test_drive_configuration_is_required(self):
        with self.assertRaises(privacy.PrivacyError):
            bk.DriveStore({})


if __name__ == "__main__":
    unittest.main()
