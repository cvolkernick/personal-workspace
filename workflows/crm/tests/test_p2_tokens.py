"""CRM P2 (#1097) PR 2: per-seat tokens and scopes. Fixtures only, no network."""

from __future__ import annotations

import contextlib
import io
import json
import secrets
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from workflows.crm import cli  # noqa: E402
from workflows.crm.api import dispatch  # noqa: E402
from workflows.crm.auth import SEAT_SCOPES, Actor, CrmError, require  # noqa: E402
from workflows.crm.core import CrmDB, token_hash  # noqa: E402


class TokenCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.path = self.root / "db" / "crm.db"
        self.db = CrmDB(self.path)
        self.grok = self.db.actor_for_seat("grok")
        party, _ = self.db.create_party(
            self.grok, {"type": "lead", "display_name": "Fixture Lead", "phone": "+12395550101"}
        )
        self.party = party["id"]

    def tearDown(self) -> None:
        self.db.close()
        self.tmp.cleanup()

    def call(self, method, path, token="", body=None, extra=None):
        headers = {"Authorization": "Bearer " + token} if token else {}
        headers.update(extra or {})
        raw = json.dumps(body).encode() if body is not None else b""
        return dispatch(self.db, method, path, headers, raw)

    def run_cli(self, *args, stdin=""):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err),                 mock.patch.object(sys, "stdin", io.StringIO(stdin)):
            code = cli.main(["--db", str(self.path), *args])
        return code, out.getvalue(), err.getvalue()

    def issue(self, seat, name=None):
        path = self.root / "secrets" / ((name or seat) + ".token")
        code, out, err = self.run_cli("token", seat, "--out", str(path))
        self.assertEqual(code, 0, err)
        secret = path.read_text().strip()
        self.assertNotIn(secret, out + err)
        return json.loads(out), secret, path

    def who(self, secret, extra=None):
        return self.call("GET", "/v1/whoami", secret, extra=extra)

    def interaction(self, secret, **kw):
        body = {
            "party_id": self.party,
            "channel": "sms",
            "direction": "in",
            "provider": "bland",
            "provider_msg_id": "fixture-1",
            "summary": "fixture",
        }
        body.update(kw)
        return self.call("POST", "/v1/interactions", secret, body)

    def active_ids(self, seat=None):
        return {
            r["cred_id"] for r in self.db.list_credentials(seat or "") if not r["revoked"]
        }

    def test_missing_or_invalid_token_returns_401(self):
        routes = [
            ("GET", "/v1/whoami"),
            ("GET", f"/v1/parties/{self.party}"),
            ("POST", "/v1/interactions"),
            ("POST", "/v1/tasks"),
            ("DELETE", f"/v1/parties/{self.party}"),
            ("DELETE", "/v1/contacts/by-phone"),
            ("GET", "/v1/unknown"),
        ]
        for method, path in routes:
            with self.subTest(method=method, path=path):
                self.assertEqual(self.call(method, path)[0], 401)
                self.assertEqual(self.call(method, path, "crm_invalid")[0], 401)
        self.assertEqual(
            self.call("GET", "/v1/whoami", extra={"X-CRM-Scope": "grok"})[0], 401
        )
        self.assertEqual(self.call("GET", "/health"), (200, {"ok": True}))

    def test_every_non_grok_seat_gets_403_on_forget(self):
        others = [s for s in SEAT_SCOPES if s not in ("grok", "retention")]
        for seat in others:
            with self.subTest(seat=seat):
                token = self.db.issue_token(seat)["token"]
                status, _ = self.call(
                    "DELETE", "/v1/contacts/by-phone", token,
                    extra={"X-CRM-Scope": "contact:forget", "X-CRM-Seat": "grok"},
                )
                self.assertEqual(status, 403)
        denied = self.db.conn.execute(
            "SELECT seat, outcome FROM privacy_audit WHERE operation = 'forget'"
        ).fetchall()
        self.assertEqual(len(denied), len(others))
        self.assertTrue(all(r["outcome"] == "denied" for r in denied))

    def test_grok_forget_scope_is_authorization_only(self):
        meta, secret, _ = self.issue("grok")
        self.assertIn("contact:forget", meta["scopes"])
        before = self.db.count_parties()
        status, body = self.call("DELETE", "/v1/contacts/by-phone", secret)
        self.assertIn(status, (400, 404))
        self.assertEqual(body.get("deleted", 0), 0)
        self.assertEqual(self.db.count_parties(), before)
        with self.assertRaises(CrmError):
            require(self.grok, "contact:forget")

    def test_forget_scope_never_comes_from_wildcard_or_another_seat(self):
        for scopes in ({"*"}, {"contact:*"}, {"read:*", "write:*", "delete"}, {"contact:forget:all"}):
            actor = Actor("grok", "fixture-cred", frozenset(scopes))
            with self.assertRaises(CrmError) as caught:
                require(actor, "contact:forget")
            self.assertEqual(caught.exception.status, 403)
        chris = self.db.issue_token("chris")
        with self.assertRaises(CrmError) as caught:
            self.db.issue_token("buzz", ["read:*", "contact:forget"])
        self.assertEqual(caught.exception.status, 403)
        # Even a stored row altered by hand cannot give another seat this scope.
        self.db.conn.execute(
            "UPDATE credential SET scopes = ? WHERE id = ?",
            (json.dumps(["*", "contact:forget"]), chris["cred_id"]),
        )
        self.assertEqual(self.call("DELETE", "/v1/contacts/by-phone", chris["token"])[0], 403)

    def test_grok_seat_cannot_be_issued_to_a_second_client(self):
        self.issue("grok")
        path = self.root / "secrets" / "second.token"
        code, out, err = self.run_cli("token", "grok", "--out", str(path))
        self.assertEqual(code, 1)
        self.assertFalse(path.exists())
        self.assertEqual(len(self.active_ids("grok")), 1)

    def test_caller_context_is_read_only(self):
        meta, secret, _ = self.issue("caller-context")
        self.assertEqual(meta["scopes"], ["read:caller-context"])
        self.assertEqual(self.who(secret)[0], 200)
        writes = [
            ("POST", "/v1/parties", {"type": "lead", "display_name": "No"}),
            ("PATCH", f"/v1/parties/{self.party}", {"display_name": "No"}),
            ("DELETE", f"/v1/parties/{self.party}", None),
            ("POST", "/v1/parties/merge", {}),
            ("POST", "/v1/interactions", {"party_id": self.party}),
            ("POST", "/v1/tasks", {"party_id": self.party, "title": "No"}),
            ("DELETE", "/v1/contacts/by-phone", None),
        ]
        for method, path, body in writes:
            with self.subTest(method=method, path=path):
                self.assertEqual(self.call(method, path, secret, body)[0], 403)
        self.assertEqual(self.call("GET", f"/v1/parties/{self.party}", secret)[0], 403)
        actor = self.db.authenticate(secret)
        with self.assertRaises(CrmError) as caught:
            self.db.create_party(actor, {"type": "lead"})
        self.assertEqual(caught.exception.status, 403)
        with self.assertRaises(CrmError):
            self.db.issue_token("caller-context", ["read:*", "write:party"])

    def test_stored_credential_decides_scope_not_header(self):
        _, caller, _ = self.issue("caller-context")
        _, grok, _ = self.issue("grok")
        status, body = self.who(caller, {"X-CRM-Scope": "read:* write:*"})
        self.assertEqual(status, 200)
        self.assertEqual(body["scopes"], ["read:caller-context"])
        self.assertEqual(
            self.interaction(caller)[0], 403
        )
        self.assertEqual(
            self.call("POST", "/v1/interactions", caller, {"party_id": self.party},
                      extra={"X-CRM-Scope": "write:interaction"})[0],
            403,
        )
        status, body = self.who(grok, {"X-CRM-Scope": "caller-context"})
        self.assertEqual(body["seat"], "grok")
        self.assertEqual(
            self.call("GET", f"/v1/parties/{self.party}", grok,
                      extra={"X-CRM-Scope": "caller-context"})[0],
            200,
        )
        self.db.conn.execute(
            "UPDATE credential SET scopes = ? WHERE token_hash = ?",
            (json.dumps([]), token_hash(grok)),
        )
        self.assertEqual(
            self.call("GET", f"/v1/parties/{self.party}", grok,
                      extra={"X-CRM-Scope": "read:*"})[0],
            403,
        )

    def test_relay_writes_interactions_and_only_linked_tasks(self):
        _, secret, _ = self.issue("relay")
        status, interaction = self.interaction(secret, logged_by="grok")
        self.assertEqual(status, 201, interaction)
        self.assertEqual(interaction["logged_by"], "relay")
        self.assertEqual(
            self.call("POST", "/v1/tasks", secret,
                      {"party_id": self.party, "title": "Unlinked"})[0],
            403,
        )
        status, task = self.call(
            "POST", "/v1/tasks", secret,
            {"interaction_id": interaction["id"], "title": "Call back"},
        )
        self.assertEqual(status, 201, task)
        row = self.db.conn.execute(
            "SELECT party_id, interaction_id FROM task WHERE id = ?", (task["id"],)
        ).fetchone()
        self.assertEqual(tuple(row), (self.party, interaction["id"]))
        self.assertEqual(
            self.call("PATCH", f"/v1/tasks/{task['id']}", secret, {"status": "done"})[0], 403
        )
        self.assertEqual(self.call("GET", f"/v1/parties/{self.party}", secret)[0], 403)
        self.assertEqual(self.call("POST", "/v1/parties", secret, {"type": "lead"})[0], 403)
        other, _ = self.db.create_party(self.grok, {"type": "other", "display_name": "Other fixture"})
        self.assertEqual(
            self.call("POST", "/v1/tasks", secret,
                      {"party_id": other["id"], "interaction_id": interaction["id"],
                       "title": "Wrong party"})[0],
            400,
        )
        self.assertEqual(
            self.interaction(secret, party_id=other["id"], outcome="changed")[0], 409
        )

    def test_gmail_poller_ingests_only_gmail_metadata(self):
        from unittest import mock

        flag = mock.patch.dict("os.environ", {"CRM_P2_GMAIL_INGEST": "on"})
        flag.start()
        self.addCleanup(flag.stop)
        _, secret, _ = self.issue("gmail-poller")
        self.assertEqual(self.interaction(secret)[0], 403)
        gmail = {
            "channel": "email", "provider": "gmail", "provider_msg_id": "gmail:fixture-1",
        }
        status, body = self.interaction(secret, **gmail)
        self.assertEqual(status, 201, body)
        self.assertEqual(body["logged_by"], "gmail-poller")
        self.assertEqual(
            self.interaction(secret, **{**gmail, "provider_msg_id": "gmail:fixture-2"},
                             body="full body")[0],
            400,
        )
        self.assertEqual(
            self.call("POST", "/v1/tasks", secret, {"party_id": self.party, "title": "No"})[0],
            403,
        )
        self.assertEqual(self.call("GET", "/v1/search?q=", secret)[0], 403)

    def test_buzz_phone_read_and_existing_seat_scopes(self):
        narrow = self.db.issue_token("buzz", ["read:phone"])["token"]
        self.assertIn("read:phone", SEAT_SCOPES["buzz"])
        status, body = self.call("GET", "/v1/parties/by-identity?phone=%2B12395550101", narrow)
        self.assertEqual(status, 200, body)
        self.assertEqual(body["id"], self.party)
        self.assertEqual(self.call("GET", f"/v1/parties/{self.party}", narrow)[0], 403)
        self.assertEqual(
            SEAT_SCOPES["chris"], ("read:*", "write:*", "delete", "merge")
        )

    def test_retention_seat_cannot_receive_a_token(self):
        path = self.root / "secrets" / "retention.token"
        code, _, _ = self.run_cli("token", "retention", "--out", str(path))
        self.assertEqual(code, 1)
        self.assertFalse(path.exists())
        self.assertEqual(self.db.list_credentials(), [])

    def test_issue_to_file_is_private_and_stores_only_hash(self):
        meta, secret, path = self.issue("buzz")
        self.assertTrue(secret.startswith("crm_"))
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
        row = self.db.conn.execute("SELECT * FROM credential").fetchone()
        self.assertEqual(row["token_hash"], token_hash(secret))
        dump = "\n".join(self.db.conn.iterdump())
        self.assertNotIn(secret, dump)
        code, out, err = self.run_cli("token-list")
        self.assertEqual(code, 0, err)
        self.assertIn(meta["cred_id"], out)
        self.assertNotIn(secret, out)
        self.assertNotIn(token_hash(secret), out)
        code, out, err = self.run_cli("token-verify", "--file", str(path))
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["seat"], "buzz")

    def test_issue_from_stdin_never_prints_secret(self):
        secret = "crm_" + secrets.token_urlsafe(32)
        code, out, err = self.run_cli("token", "relay", "--from-stdin", stdin=secret + "\n")
        self.assertEqual(code, 0, err)
        self.assertNotIn(secret, out + err)
        self.assertEqual(self.who(secret)[1]["seat"], "relay")
        code, out, err = self.run_cli("token", "buzz", "--from-stdin", stdin=secret)
        self.assertEqual(code, 1)
        self.assertNotIn(secret, out + err)
        for bad in ("", "short", secret + " extra"):
            code, out, err = self.run_cli("token", "buzz", "--from-stdin", stdin=bad)
            self.assertEqual(code, 1)
            self.assertNotIn(secret, out + err)
        self.assertEqual(len(self.db.list_credentials()), 1)

    def test_cli_refuses_printing_overwriting_and_repository_paths(self):
        code, out, err = self.run_cli("token", "buzz")
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertEqual(self.db.list_credentials(), [])

        _, secret, path = self.issue("buzz")
        code, out, err = self.run_cli("token", "alexandra", "--out", str(path))
        self.assertEqual(code, 1)
        self.assertEqual(path.read_text().strip(), secret)

        repo = self.root / "repo"
        (repo / ".git").mkdir(parents=True)
        inside = repo / "token"
        code, _, _ = self.run_cli("token", "alexandra", "--out", str(inside))
        self.assertEqual(code, 1)
        self.assertFalse(inside.exists())

        link = self.root / "link.token"
        link.symlink_to(path)
        code, _, _ = self.run_cli("token", "alexandra", "--out", str(link))
        self.assertEqual(code, 1)
        self.assertEqual(len(self.db.list_credentials()), 1)

        path.chmod(0o644)
        code, out, err = self.run_cli("token-verify", "--file", str(path))
        self.assertEqual(code, 1)
        self.assertNotIn(secret, out + err)

        missing = self.root / "missing.db"
        with contextlib.redirect_stderr(io.StringIO()):
            code = cli.main(["--db", str(missing), "token-list"])
        self.assertEqual(code, 1)
        self.assertFalse(missing.exists())

    def test_revoked_token_fails_and_revoke_is_idempotent(self):
        meta, secret, path = self.issue("alexandra")
        _, other, _ = self.issue("buzz")
        self.assertEqual(self.who(secret)[0], 200)
        # A separate connection models the CLI revoking while the API is running.
        other_db = CrmDB(self.path)
        try:
            other_db.revoke_token(meta["cred_id"])
        finally:
            other_db.close()
        self.assertEqual(self.who(secret)[0], 401)
        self.assertEqual(self.interaction(secret)[0], 401)
        self.assertEqual(self.who(other)[0], 200)
        code, out, _ = self.run_cli("token-revoke", meta["cred_id"])
        self.assertEqual(code, 0)
        self.assertFalse(json.loads(out)["changed"])
        self.assertEqual(self.run_cli("token-verify", "--file", str(path))[0], 1)
        self.assertEqual(self.run_cli("token-revoke", "unknown-id")[0], 1)

    def test_rotation_overlaps_then_revokes_only_old_credential(self):
        old, old_secret, _ = self.issue("grok", "grok-old")
        _, buzz, _ = self.issue("buzz")
        new_path = self.root / "secrets" / "grok-new.token"
        code, out, err = self.run_cli("token-rotate", old["cred_id"], "--out", str(new_path))
        self.assertEqual(code, 0, err)
        new = json.loads(out)
        new_secret = new_path.read_text().strip()
        self.assertNotEqual(old_secret, new_secret)
        self.assertNotIn(new_secret, out + err)
        self.assertEqual(new["seat"], "grok")
        self.assertEqual(self.who(old_secret)[1]["seat"], "grok")
        self.assertEqual(self.run_cli("token-verify", "--file", str(new_path))[0], 0)

        buzz_id = next(iter(self.active_ids("buzz")))
        code, _, _ = self.run_cli(
            "token-finish-rotation", old["cred_id"], "--new", buzz_id
        )
        self.assertEqual(code, 1)
        self.assertEqual(self.who(old_secret)[0], 200)

        code, out, err = self.run_cli(
            "token-finish-rotation", old["cred_id"], "--new", new["cred_id"]
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(self.who(old_secret)[0], 401)
        self.assertEqual(self.who(new_secret)[1]["seat"], "grok")
        self.assertEqual(self.who(buzz)[1]["seat"], "buzz")

    def test_rotation_preserves_or_refreshes_scopes_and_failure_keeps_old(self):
        old = self.db.issue_token("grok", ["read:party"])
        path = self.root / "secrets" / "rotated.token"
        code, out, err = self.run_cli("token-rotate", old["cred_id"], "--out", str(path))
        self.assertEqual(code, 0, err)
        first = json.loads(out)
        self.assertEqual(first["scopes"], ["read:party"])
        self.db.revoke_token(first["cred_id"])

        code, _, _ = self.run_cli("token-rotate", old["cred_id"], "--out", str(path))
        self.assertEqual(code, 1)
        self.assertEqual(self.active_ids("grok"), {old["cred_id"]})

        fresh = self.root / "secrets" / "fresh.token"
        code, out, err = self.run_cli(
            "token-rotate", old["cred_id"], "--out", str(fresh), "--refresh-scopes"
        )
        self.assertEqual(code, 0, err)
        self.assertIn("contact:forget", json.loads(out)["scopes"])
        self.assertEqual(self.who(old["token"])[0], 200)

        self.db.revoke_token(old["cred_id"])
        again = self.root / "secrets" / "again.token"
        code, _, _ = self.run_cli("token-rotate", old["cred_id"], "--out", str(again))
        self.assertEqual(code, 1)
        self.assertFalse(again.exists())

    def test_failed_file_write_rolls_back_credential(self):
        path = self.root / "secrets" / "failed.token"
        with mock.patch("workflows.crm.tokens.os.fsync", side_effect=OSError("disk")):
            code, out, err = self.run_cli("token", "buzz", "--out", str(path))
        self.assertEqual(code, 1)
        self.assertFalse(path.exists())
        self.assertEqual(self.db.list_credentials(), [])

    def test_legacy_delete_route_is_disabled(self):
        chris = self.db.issue_token("chris")["token"]
        _, alex, _ = self.issue("alexandra")
        path = f"/v1/parties/{self.party}"
        self.assertEqual(self.call("DELETE", path, alex)[0], 403)
        with mock.patch.dict("os.environ", {
            "CRM_FORGET_MODE": "enforce", "CRM_RETENTION_MODE": "enforce",
        }):
            self.assertEqual(self.call("DELETE", path, chris)[0], 410)
        self.assertIsNotNone(self.db._party_row(self.party))

    def test_credential_changes_do_not_rewrite_export(self):
        export = self.root / "roadside" / "store.json"
        export.parent.mkdir()
        export.write_text('{"fixture": true}')
        self.db.set_export_path(export)
        meta, _, _ = self.issue("buzz")
        self.db.revoke_token(meta["cred_id"])
        self.assertEqual(export.read_text(), '{"fixture": true}')


if __name__ == "__main__":
    unittest.main()
