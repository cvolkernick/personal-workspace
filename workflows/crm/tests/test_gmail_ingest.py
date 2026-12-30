"""Fixture-only tests for read-only Panamerica Gmail metadata ingestion."""

from __future__ import annotations

import contextlib
import io
import json
import socket
import tempfile
import unittest
import urllib.error
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from workflows.crm import gmail_ingest as gm
from workflows.crm.api import dispatch
from workflows.crm.core import CrmDB
from workflows.crm.ingest import tombstone_hmac

KEY = b"synthetic-gmail-tombstone-key-0001"


def mail(mid="m1", sender="Customer <Customer@example.com>", to=gm.MAILBOX,
         subject="Rental question", at="2026-10-09T14:00:00Z"):
    stamp = int(datetime.fromisoformat(at.replace("Z", "+00:00")).timestamp() * 1000)
    return {
        "id": mid,
        "threadId": "t-" + mid,
        "internalDate": str(stamp),
        "labelIds": ["INBOX"],
        "snippet": "PRIVATE SNIPPET",
        "payload": {
            "headers": [
                {"name": "From", "value": sender},
                {"name": "To", "value": to},
                {"name": "Subject", "value": subject},
            ],
            "body": {"data": "PRIVATE BODY"},
            "parts": [{"filename": "private.pdf", "body": {"attachmentId": "private"}}],
        },
    }


class Response:
    def __init__(self, data):
        self.raw = json.dumps(data).encode()
    def __enter__(self):
        return self
    def __exit__(self, *args):
        return False
    def read(self, size=-1):
        return self.raw


class FakeGoogle:
    def __init__(self):
        self.mailbox = gm.MAILBOX
        self.scope = gm.SCOPE
        self.messages = {"m1": mail()}
        self.requests = []
        self.fail_list = False
        self.page_size = 100

    def open(self, req, timeout=None):
        self.requests.append(req)
        url = urllib.parse.urlparse(req.full_url)
        if req.full_url == gm.TOKEN_URL:
            return Response({"access_token": "fixture-access"})
        if req.full_url == gm.TOKENINFO_URL:
            return Response({"scope": self.scope})
        if url.path.endswith("/profile"):
            return Response({"emailAddress": self.mailbox})
        if url.path.endswith("/messages"):
            if self.fail_list:
                raise urllib.error.HTTPError(req.full_url, 503, "unavailable", {}, None)
            query = urllib.parse.parse_qs(url.query)
            offset = int(query.get("pageToken", ["0"])[0])
            ids = list(self.messages)
            result = {"messages": [{"id": mid} for mid in ids[offset:offset + self.page_size]]}
            if offset + self.page_size < len(ids):
                result["nextPageToken"] = str(offset + self.page_size)
            return Response(result)
        mid = urllib.parse.unquote(url.path.rsplit("/", 1)[-1])
        if mid not in self.messages:
            raise urllib.error.HTTPError(req.full_url, 404, "missing", {}, None)
        return Response(self.messages[mid])


class GmailTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db = CrmDB(self.root / "crm.db")
        self.addCleanup(self.db.close)
        self.grok = self.db.actor_for_seat("grok")
        self.party = self.db.create_party(self.grok, {
            "type": "customer", "display_name": "Fixture Customer",
            "email": "customer@example.com", "phone": "+12395550101",
        })[0]["id"]
        self.token = self.db.issue_token("gmail-poller")
        self.actor = self.db.authenticate(self.token["token"])
        self.env = {gm.FLAG: "on"}
        patcher = mock.patch.object(socket.socket, "connect", side_effect=AssertionError("network disabled"))
        patcher.start()
        self.addCleanup(patcher.stop)
        flags = mock.patch.dict("os.environ", {gm.FLAG: "on", "CRM_TOMBSTONE_KEY_FILE": ""})
        flags.start()
        self.addCleanup(flags.stop)
        self.google = FakeGoogle()
        self.credentials = self.private("google.json", json.dumps({
            "refresh_token": "fixture-refresh", "client_id": "fixture-client",
            "client_secret": "fixture-secret", "scopes": [gm.SCOPE],
        }))
        self.reader = gm.GmailReader(str(self.credentials), opener=self.google)

    def private(self, name, value):
        path = self.root / name
        path.write_text(value)
        path.chmod(0o600)
        return path

    def api(self, item, token=None):
        token = self.token["token"] if token is None else token
        return dispatch(self.db, "POST", "/v1/ingest/gmail",
                        {"Authorization": "Bearer " + token} if token else {},
                        json.dumps(item).encode())

    def submit(self, item):
        status, body = self.api(item)
        self.assertIn(status, (200, 201), body)
        return body["result"]

    def run_poll(self):
        return gm.poll(self.reader, self.submit, environ=self.env)

    def rows(self):
        return [dict(r) for r in self.db.conn.execute("SELECT * FROM interaction")]

    def tombstone(self, kind, value):
        self.db.conn.execute(
            "INSERT INTO tombstone(kind,hmac,created_at) VALUES (?,?,?)",
            (kind, tombstone_hmac(KEY, kind, value), "2026-12-30T00:00:00Z"),
        )
        path = self.private("tombstone-key", KEY.decode())
        import os
        os.environ["CRM_TOMBSTONE_KEY_FILE"] = str(path)

    def test_reads_only_panamerica_metadata(self):
        self.google.messages["m2"] = mail(
            "m2", sender=gm.MAILBOX, to="customer@example.com", subject="Rental details")
        result = self.run_poll()
        self.assertEqual(result, {"counts": {"created": 2}, "errors": []})
        rows = {r["provider_msg_id"]: r for r in self.rows()}
        incoming = rows["gmail:m1"]
        self.assertEqual(incoming["party_id"], self.party)
        self.assertEqual(incoming["from_addr"], "customer@example.com")
        self.assertEqual(incoming["to_addr"], gm.MAILBOX)
        self.assertEqual(incoming["subject"], "Rental question")
        self.assertEqual(incoming["thread_id"], "t-m1")
        self.assertEqual(incoming["occurred_at"], "2026-10-09T14:00:00Z")
        self.assertEqual(incoming["direction"], "in")
        self.assertEqual(incoming["logged_by"], "gmail-poller")
        self.assertEqual(rows["gmail:m2"]["direction"], "out")
        self.assertTrue(all(r["body"] == "" for r in rows.values()))
        dump = "\n".join(self.db.conn.iterdump())
        for secret in ("PRIVATE SNIPPET", "PRIVATE BODY", "private.pdf"):
            self.assertNotIn(secret, dump)

        for req in self.google.requests:
            if req.full_url in (gm.TOKEN_URL, gm.TOKENINFO_URL):
                self.assertEqual(req.get_method(), "POST")  # OAuth verification only
                continue
            self.assertEqual(req.get_method(), "GET")
            self.assertIsNone(req.data)
            self.assertTrue(req.full_url.startswith(gm.API + "/"))
            parsed = urllib.parse.urlparse(req.full_url)
            query = urllib.parse.parse_qs(parsed.query)
            if parsed.path.endswith("/m1") or parsed.path.endswith("/m2"):
                self.assertEqual(query["format"], ["metadata"])
                self.assertEqual(query["metadataHeaders"], ["From", "To", "Subject"])
                self.assertNotIn("snippet", query["fields"][0])
                self.assertNotIn("body", query["fields"][0])
        for method in ("send", "modify", "label", "archive", "delete"):
            self.assertFalse(hasattr(self.reader, method))

    def test_wrong_mailbox_reads_no_messages(self):
        self.google.mailbox = "personal@example.org"
        with self.assertRaises(gm.IngestError):
            self.run_poll()
        paths = [urllib.parse.urlparse(r.full_url).path for r in self.google.requests]
        self.assertFalse(any("/messages" in p for p in paths))
        self.assertEqual(self.rows(), [])
        item, _ = gm.extract_metadata(mail())
        item["mailbox"] = "personal@example.org"
        self.assertEqual(self.api(item)[0], 403)

    def test_rejects_broader_or_missing_google_scopes(self):
        for scope in ("https://www.googleapis.com/auth/gmail.modify",
                      gm.SCOPE + " https://www.googleapis.com/auth/gmail.send", ""):
            self.google.scope = scope
            self.google.requests.clear()
            with self.assertRaises(gm.IngestError):
                self.run_poll()
            self.assertFalse(any(r.full_url.startswith(gm.API) for r in self.google.requests))
        data = json.loads(self.credentials.read_text())
        data["scopes"] = ["https://mail.google.com/"]
        self.credentials.write_text(json.dumps(data))
        self.google.requests.clear()
        with self.assertRaises(gm.IngestError):
            self.run_poll()
        self.assertEqual(self.google.requests, [])

    def test_deduplicates_replays_and_paginates(self):
        self.google.page_size = 1
        self.google.messages["m2"] = mail("m2")
        self.assertEqual(self.run_poll()["counts"], {"created": 2})
        self.assertEqual(self.run_poll()["counts"], {"duplicate": 2})
        self.assertEqual(len(self.rows()), 2)

    def test_tombstones_block_message_and_contact_reimport(self):
        self.tombstone("message", "gmail:m1")
        self.tombstone("identity", "customer@example.com")
        self.google.messages["m2"] = mail("m2")
        self.assertEqual(self.run_poll()["counts"], {"blocked": 2})
        self.assertEqual(self.rows(), [])

    def test_phone_tombstone_on_same_contact_blocks_email(self):
        self.tombstone("opt_out", "+12395550101")
        self.assertEqual(self.run_poll()["counts"], {"blocked": 1})
        self.assertEqual(self.rows(), [])

    def test_message_tombstone_blocks_previously_created_message(self):
        self.assertEqual(self.run_poll()["counts"], {"created": 1})
        self.tombstone("message", "gmail:m1")
        self.assertEqual(self.run_poll()["counts"], {"blocked": 1})
        self.assertEqual(len(self.rows()), 1)

    def test_missing_tombstone_key_fails_closed(self):
        self.db.conn.execute(
            "INSERT INTO tombstone(kind,hmac,created_at) VALUES ('identity','fixture','2026-12-30')"
        )
        item, _ = gm.extract_metadata(mail())
        self.assertEqual(self.api(item)[0], 503)
        self.assertEqual(self.rows(), [])

    def test_flag_defaults_off_independently(self):
        for env in ({}, {gm.FLAG: "off"}, {"CRM_P2_INGEST": "on"}, {gm.FLAG: "unexpected"}):
            with mock.patch("workflows.crm.gmail_ingest.GmailReader", side_effect=AssertionError("reader created")):
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    self.assertEqual(gm.main([], environ=env), 0)
                self.assertEqual(json.loads(output.getvalue()), {"disabled": True})
            submit = mock.Mock()
            self.assertEqual(gm.poll(self.reader, submit, environ=env), {"disabled": True})
            submit.assert_not_called()
        self.assertEqual(self.google.requests, [])
        item, _ = gm.extract_metadata(mail())
        with mock.patch.dict("os.environ", {gm.FLAG: "off"}):
            self.assertEqual(self.api(item)[0], 503)
            status, _ = dispatch(
                self.db, "POST", "/v1/interactions",
                {"Authorization": "Bearer " + self.token["token"]},
                json.dumps({
                    "party_id": self.party, "channel": "email", "provider": "gmail",
                    "provider_msg_id": "gmail:legacy",
                }).encode(),
            )
            self.assertEqual(status, 403)
        self.assertEqual(self.rows(), [])

    def test_scrubs_pii_and_rejects_body_fields(self):
        self.google.messages["m1"] = mail(
            subject="Card 4111 1111 1111 1111 email other@example.com gate code 4417 call 239-555-0101")
        self.assertEqual(self.run_poll()["counts"], {"created": 1})
        row = self.rows()[0]
        for secret in ("4111", "other@example.com", "4417", "239-555-0101"):
            self.assertNotIn(secret, row["subject"])
            self.assertNotIn(secret, row["summary"])
        item, _ = gm.extract_metadata(mail("m2"))
        item["body"] = "full private body"
        self.assertEqual(self.api(item)[0], 400)

        status, body = dispatch(
            self.db, "POST", "/v1/interactions",
            {"Authorization": "Bearer " + self.token["token"]},
            json.dumps({
                "party_id": self.party, "channel": "email", "provider": "gmail",
                "provider_msg_id": "gmail:legacy", "summary": "SSN 123-45-6789",
                "transcript_ref": "private-reference",
            }).encode(),
        )
        self.assertEqual(status, 201, body)
        legacy = [r for r in self.rows() if r["provider_msg_id"] == "gmail:legacy"][0]
        self.assertNotIn("123-45-6789", legacy["summary"])
        self.assertEqual(legacy["transcript_ref"], "")

    def test_skips_unmatched_group_old_and_excluded_mail(self):
        self.google.messages = {
            "unknown": mail("unknown", sender="unknown@example.com"),
            "group": mail("group", sender=gm.MAILBOX, to="customer@example.com, other@example.com"),
            "old": mail("old", at="2026-10-09T03:59:59Z"),
            "draft": dict(mail("draft"), labelIds=["DRAFT"]),
        }
        self.assertEqual(
            self.run_poll()["counts"],
            {"unmatched": 1, "ambiguous": 1, "before_backfill": 1, "excluded": 1},
        )
        self.assertEqual(self.rows(), [])
        self.assertEqual(self.db.conn.execute("SELECT COUNT(*) FROM party").fetchone()[0], 1)

    def test_only_gmail_poller_can_write(self):
        item, _ = gm.extract_metadata(mail())
        self.assertEqual(self.api(item, token="")[0], 401)
        for seat in ("grok", "relay", "caller-context", "buzz"):
            token = self.db.issue_token(seat)["token"]
            self.assertEqual(self.api(item, token=token)[0], 403, seat)
        headers = {"Authorization": "Bearer " + self.token["token"]}
        self.assertEqual(dispatch(self.db, "GET", "/v1/search?q=x", headers, b"")[0], 403)
        self.db.revoke_token(self.token["cred_id"])
        self.assertEqual(self.api(item)[0], 401)
        with self.assertRaises(gm.CrmError):
            gm.store(self.db, self.actor, item, environ=self.env)
        self.assertEqual(self.rows(), [])

    def test_provider_failure_is_retryable(self):
        self.google.fail_list = True
        result = self.run_poll()
        self.assertEqual(result["errors"], ["gmail list failed"])
        self.google.fail_list = False
        self.assertEqual(self.run_poll()["counts"], {"created": 1})

    def test_skips_archived_contact(self):
        self.db.conn.execute("UPDATE party SET archived=1 WHERE id=?", (self.party,))
        self.assertEqual(self.run_poll()["counts"], {"archived": 1})

    def test_cli_checks_crm_seat_and_saves_checkpoint(self):
        crm_file = self.private("crm-token", self.token["token"])
        state = self.root / "state" / "gmail.json"
        env = {
            gm.FLAG: "on",
            "CRM_GMAIL_TOKEN_FILE": str(self.credentials),
            "CRM_GMAIL_POLLER_TOKEN_FILE": str(crm_file),
            "CRM_GMAIL_STATE_FILE": str(state),
        }
        owner = self

        class Opener:
            def open(inner, req, timeout=None):
                route = urllib.parse.urlparse(req.full_url).path
                status, body = dispatch(
                    owner.db, req.get_method(), route,
                    {"Authorization": req.get_header("Authorization")},
                    req.data or b"",
                )
                if status >= 400:
                    raise urllib.error.HTTPError(req.full_url, status, "error", {}, None)
                return Response(body)

        real = gm.CrmClient
        with mock.patch.object(gm, "CrmClient", side_effect=lambda token: real(token, opener=Opener())), \
             mock.patch.object(gm, "GmailReader", return_value=self.reader):
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(gm.main([], environ=env), 0)
            self.assertEqual(json.loads(output.getvalue())["counts"], {"created": 1})
            self.assertEqual(json.loads(state.read_text())["mailbox"], gm.MAILBOX)
            before = state.read_text()
            self.google.fail_list = True
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(gm.main([], environ=env), 1)
            self.assertEqual(state.read_text(), before)

            other = self.db.issue_token("grok")["token"]
            crm_file.write_text(other)
            self.google.requests.clear()
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(gm.main([], environ=env), 1)
            self.assertEqual(self.google.requests, [])


if __name__ == "__main__":
    unittest.main()
