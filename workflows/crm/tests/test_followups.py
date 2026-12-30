"""CRM P2 PR 6: purpose enforcement and follow-ups. Fixture-only, no network."""

from __future__ import annotations

import json
import os
import socket
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from workflows.crm import followups as fu
from workflows.crm import gmail_ingest as gm
from workflows.crm import importer
from workflows.crm import ingest as ing
from workflows.crm.api import dispatch
from workflows.crm.core import CrmDB
from workflows.crm.schema import privacy_mode

A = "+12395550101"
B = "+12075550199"
KEY = b"synthetic-followup-tombstone-key-0001"


class FollowupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        env = mock.patch.dict(os.environ, {fu.FLAG: "on"}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        for name in ("connect", "connect_ex"):
            p = mock.patch.object(socket.socket, name, side_effect=AssertionError("network disabled"))
            p.start()
            self.addCleanup(p.stop)
        self.db = CrmDB(self.root / "crm.db")
        self.addCleanup(self.db.close)
        self.grok = self.db.actor_for_seat("grok")
        self.tokens = {
            s: self.db.issue_token(s)
            for s in ("grok", "chris", "buzz", "alexandra", "relay", "gmail-poller", "caller-context")
        }
        self.pid = self.db.create_party(self.grok, {
            "type": "lead", "status": "new", "display_name": "Fixture Lead",
            "phone": A, "email": "lead@example.com",
        })[0]["id"]
        self.other = self.db.create_party(self.grok, {
            "type": "customer", "status": "new", "display_name": "Fixture Customer", "phone": B,
        })[0]["id"]
        self.seq = 0

    def req(self, method, path, body=None, seat="grok"):
        headers = {"Authorization": "Bearer " + self.tokens[seat]["token"]} if seat else {}
        return dispatch(self.db, method, path, headers, json.dumps(body).encode() if body is not None else b"")

    def interaction(self, seat="grok", **kw):
        self.seq += 1
        body = {
            "party_id": self.pid, "channel": "call", "direction": "out",
            "provider": "bland", "provider_msg_id": f"fixture-{self.seq}",
            "purpose": "storage",
        }
        body.update(kw)
        body = {k: v for k, v in body.items() if v is not ...}
        return self.req("POST", "/v1/interactions", body, seat)

    def follow(self, **kw):
        body = {"party_id": self.pid, "title": "Call back about storage"}
        body.update(kw)
        return self.req("POST", "/v1/followups", body)

    def count(self, table):
        return self.db.conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]

    def tombstone(self, kind, value=A):
        keyfile = self.root / "tombstone.key"
        keyfile.write_bytes(KEY)
        keyfile.chmod(0o600)
        os.environ["CRM_TOMBSTONE_KEY_FILE"] = str(keyfile)
        self.db.conn.execute(
            "INSERT INTO tombstone(kind,hmac,created_at) VALUES (?,?,?)",
            (kind, ing.tombstone_hmac(KEY, kind, value), "2026-12-30T00:00:00Z"),
        )

    def record(self, mid="smsgate:m1", **kw):
        data = {
            "channel": "sms", "direction": "outbound", "provider": "smsgate",
            "provider_msg_id": mid, "from_addr": "+19043343975", "to_addr": A,
            "summary": "Fixture message", "occurred_at": "2026-10-10T15:00:00Z",
        }
        data.update(kw)
        return data

    def worker(self):
        return ing.Ingestor(self.db, key=KEY, environ={
            ing.FLAG: "on", fu.FLAG: "on",
            **({"CRM_TOMBSTONE_KEY_FILE": os.environ["CRM_TOMBSTONE_KEY_FILE"]}
               if "CRM_TOMBSTONE_KEY_FILE" in os.environ else {}),
        })

    def test_every_fixed_purpose_is_stored(self):
        self.assertEqual(set(fu.PURPOSES), {
            "first_contact", "sales_outreach", "follow_up", "reply", "rental",
            "storage", "vendor", "appointment", "support", "owner_management",
            "billing", "other",
        })
        for purpose in fu.PURPOSES:
            with self.subTest(purpose=purpose):
                status, row = self.interaction(purpose=purpose)
                self.assertEqual(status, 201)
                self.assertEqual(row["purpose"], purpose)
                self.assertEqual(row["placed_by"], "grok")
                self.assertEqual(row["purpose_flags"], [])
                self.assertTrue(row["outreach_eligible"])
        for purpose in ("appointment", "owner_management", "billing"):
            status, row = self.interaction(purpose=..., metadata={"purpose": purpose})
            self.assertEqual((status, row["purpose"]), (201, purpose))

    def test_manual_outbound_rejects_missing_or_invalid_purpose(self):
        for value in (..., "", " ", "not recorded", "unlisted purpose", 42, ["storage"]):
            with self.subTest(value=value):
                self.assertEqual(self.interaction(purpose=value)[0], 400)
        self.assertEqual(self.interaction(direction="", purpose=...)[0], 400)
        self.assertEqual(self.interaction(direction="UNKNOWN", purpose=...)[0], 400)
        self.assertEqual(self.interaction(metadata={"purpose": "reply"})[0], 400)
        self.assertEqual(self.interaction(purpose=..., logged_by="importer")[0], 400)
        self.assertEqual(self.count("interaction"), 0)

    def test_inbound_does_not_require_purpose(self):
        status, row = self.interaction(direction="in", purpose=...)
        self.assertEqual(status, 201)
        self.assertEqual(row["purpose_flags"], [])

    def test_relay_and_poller_preserve_and_flag_missing_purposes(self):
        status, row = self.interaction(seat="relay", purpose=...)
        self.assertEqual(status, 201)
        self.assertEqual(row["purpose"], "not recorded")
        self.assertIn("missing_purpose", row["purpose_flags"])
        worker = self.worker()
        self.assertEqual(worker.ingest(self.record()), "created")
        self.assertEqual(worker.ingest(self.record()), "duplicate")
        self.assertEqual(worker.ingest(self.record("smsgate:m2", metadata={"purpose": "rental"})), "created")
        self.assertEqual(
            worker.ingest(self.record("smsgate:m3", metadata={"purpose": "storage lot lease inquiry"})),
            "created",
        )
        status, report = self.req("GET", "/v1/interactions/purpose-flags")
        self.assertEqual(status, 200)
        self.assertEqual(report["counts"], {"missing_purpose": 2, "invalid_purpose": 1})
        self.assertEqual(worker.ingest(self.record(metadata={"purpose": "follow_up"})), "updated")
        report = self.req("GET", "/v1/interactions/purpose-flags")[1]
        self.assertEqual(report["counts"], {"missing_purpose": 1, "invalid_purpose": 1})

    def test_gmail_outbound_is_flagged_without_storing_body(self):
        actor = self.db.authenticate(self.tokens["gmail-poller"]["token"])
        item = {
            "mailbox": gm.MAILBOX, "id": "m1", "thread_id": "t1",
            "from": gm.MAILBOX, "to": "lead@example.com",
            "occurred_at": "2026-10-10T15:00:00Z", "subject": "Fixture subject",
        }
        self.assertEqual(gm.store(self.db, actor, item, {gm.FLAG: "on", fu.FLAG: "on"}), "created")
        row = self.db.conn.execute("SELECT purpose, body FROM interaction").fetchone()
        self.assertEqual((row["purpose"], row["body"]), ("not recorded", ""))
        self.assertEqual(self.req("GET", "/v1/interactions/purpose-flags")[1]["counts"], {"missing_purpose": 1})

    def test_importer_and_roadside_events_flag_historical_records(self):
        path = self.root / "outreach.jsonl"
        path.write_text(json.dumps({"id": "one", "phone": A, "direction": "out"}) + "\n")
        with self.db._tx():
            importer._import_outreach_log(self.db, self.grok, path)
            importer._import_outbox(self.db, self.grok, {"outbox": [
                {"provider_msg_id": "two", "lead_id": self.pid, "to": A, "purpose": "rental"},
            ]})
            self.db._sync_lead_events(self.grok, self.pid, [
                {"op": "sms_sent", "at": "2026-10-10T15:00:00Z"},
            ])
        rows = self.db.conn.execute("SELECT purpose FROM interaction ORDER BY rowid").fetchall()
        self.assertEqual([r["purpose"] for r in rows], ["not recorded", "rental", "not recorded"])
        self.assertEqual(self.req("GET", "/v1/interactions/purpose-flags")[1]["total"], 2)

    def test_duplicate_can_fill_missing_purpose(self):
        _, first = self.interaction(seat="relay", purpose=..., provider_msg_id="same")
        status, again = self.interaction(provider_msg_id="same", purpose="reply")
        self.assertEqual(status, 200)
        self.assertEqual(again["id"], first["id"])
        self.assertEqual(again["purpose"], "reply")
        self.assertEqual(self.interaction(provider_msg_id="same", direction="in", purpose=...)[0], 409)
        self.assertEqual(self.count("interaction"), 1)

    def test_create_list_assign_and_complete_followups(self):
        _, interaction = self.interaction()
        status, first = self.req("POST", f"/v1/contacts/{self.pid}/followups", {
            "title": "Chris to call back", "interaction_id": interaction["id"],
            "due_at": "2026-12-31T10:00:00-05:00", "assignee_seat": "chris",
        })
        self.assertEqual(status, 201)
        self.assertEqual(first["interaction_id"], interaction["id"])
        self.assertEqual(first["due_at"], "2026-12-31T15:00:00Z")
        self.assertEqual(first["assignee_seat"], "chris")
        self.assertTrue(first["outreach_eligible"])
        status, second = self.follow(party_id=self.other, due_at="2026-12-30")
        self.assertEqual(status, 201)
        self.assertEqual(second["assignee_seat"], "grok")
        rows = self.req("GET", f"/v1/contacts/{self.pid}/followups?status=open")[1]["results"]
        self.assertEqual([r["id"] for r in rows], [first["id"]])
        self.assertEqual(len(self.req("GET", "/v1/followups")[1]["results"]), 2)
        status, assigned = self.req("PATCH", f"/v1/followups/{first['id']}/assignee", {"assignee_seat": "alexandra"})
        self.assertEqual((status, assigned["assignee_seat"]), (200, "alexandra"))
        rows = self.req("GET", "/v1/followups?assignee=alexandra", seat="buzz")[1]["results"]
        self.assertEqual([r["id"] for r in rows], [first["id"]])
        status, done = self.req("POST", f"/v1/followups/{first['id']}/complete", {}, seat="alexandra")
        self.assertEqual((status, done["status"], done["completed_by"]), (200, "done", "alexandra"))
        self.assertTrue(done["completed_at"])
        audits = self.count("audit")
        self.assertEqual(self.req("POST", f"/v1/followups/{first['id']}/complete")[1], done)
        self.assertEqual(self.count("audit"), audits)
        rows = self.req("GET", "/v1/followups?status=done")[1]["results"]
        self.assertEqual([r["id"] for r in rows], [first["id"]])
        self.assertEqual(
            self.req("PATCH", f"/v1/followups/{first['id']}/assignee", {"assignee_seat": "chris"})[0], 409
        )

    def test_invalid_followups_are_rejected(self):
        _, interaction = self.interaction()
        cases = [
            ({"title": ""}, 400),
            ({"assignee_seat": "nobody"}, 400),
            ({"assignee_seat": "relay"}, 400),
            ({"due_at": "2026-02-30"}, 400),
            ({"due_at": "2026-12-31T10:00:00"}, 400),
            ({"party_id": "missing"}, 404),
            ({"party_id": self.other, "interaction_id": interaction["id"]}, 400),
            ({"send": True}, 400),
        ]
        for extra, expected in cases:
            with self.subTest(extra=extra):
                self.assertEqual(self.follow(**extra)[0], expected)
        self.assertEqual(self.req("POST", "/v1/followups/missing/complete")[0], 404)
        self.assertEqual(self.count("task"), 0)

    def test_followup_can_be_created_from_interaction_and_scrubs_pii(self):
        _, interaction = self.interaction()
        status, row = self.req("POST", "/v1/followups", {
            "interaction_id": interaction["id"],
            "title": "Call back 239-555-0101 about card 4111 1111 1111 1111",
        })
        self.assertEqual(status, 201)
        self.assertEqual(row["party_id"], self.pid)
        stored = self.db.conn.execute("SELECT title FROM task").fetchone()[0]
        self.assertNotIn("239-555-0101", stored)
        self.assertNotIn("4111", stored)

    def test_phone_suppression_blocks_new_followups_and_marks_existing(self):
        _, existing = self.follow()
        self.db.suppress(self.grok, [A], "opt-out")
        self.assertEqual(self.follow()[0], 409)
        self.assertEqual(self.req("POST", "/v1/tasks", {"party_id": self.pid, "title": "Legacy"})[0], 409)
        self.assertEqual(
            self.req("PATCH", f"/v1/followups/{existing['id']}/assignee", {"assignee_seat": "chris"})[0], 409
        )
        self.assertEqual(
            self.req("PATCH", f"/v1/tasks/{existing['id']}", {"assignee_seat": "chris"})[0], 409
        )
        row = self.req("GET", "/v1/followups")[1]["results"][0]
        self.assertFalse(row["outreach_eligible"])
        self.assertTrue(row["outreach_blocked"])
        status, logged = self.interaction()
        self.assertEqual(status, 201)
        self.assertIn("contact_suppressed", logged["purpose_flags"])
        self.assertEqual(self.req("POST", f"/v1/followups/{existing['id']}/complete")[0], 200)
        self.assertEqual(
            self.req("PATCH", f"/v1/tasks/{existing['id']}", {"status": "open"})[0], 409
        )
        self.assertEqual(self.count("task"), 1)

    def test_email_suppression_and_opt_out_tags(self):
        self.db.conn.execute(
            "INSERT INTO suppression(key_norm,reason,at) VALUES ('lead@example.com','opt-out','2026-12-30')"
        )
        self.assertEqual(self.follow()[0], 409)
        self.db.conn.execute("INSERT INTO party_tag(party_id,tag) VALUES (?, 'do-not-contact')", (self.other,))
        self.assertEqual(self.follow(party_id=self.other)[0], 409)
        self.assertEqual(self.count("task"), 0)

    def test_tombstones_block_followups_and_missing_key_fails_closed(self):
        self.tombstone("opt_out")
        self.assertEqual(self.follow()[0], 409)
        self.tombstone("do_not_contact", B)
        self.assertEqual(self.follow(party_id=self.other)[0], 409)
        del os.environ["CRM_TOMBSTONE_KEY_FILE"]
        self.assertEqual(self.follow()[0], 503)
        self.assertEqual(self.interaction()[0], 503)
        self.assertEqual(self.count("task"), 0)
        self.assertEqual(self.count("interaction"), 0)

    def test_contacts_outside_outreach_view_are_marked_ineligible(self):
        status, row = self.follow(party_id=self.other)
        self.assertEqual(status, 201)
        self.assertFalse(row["outreach_eligible"])
        self.assertFalse(row["outreach_blocked"])
        self.assertEqual(row["outreach_reasons"], ["not_in_outreach_eligible"])
        _, logged = self.interaction(to=B)
        self.assertTrue(logged["outreach_eligible"])
        self.db.suppress(self.grok, [B], "opt-out")
        _, logged = self.interaction(to=B)
        self.assertFalse(logged["outreach_eligible"])
        self.assertIn("contact_suppressed", logged["purpose_flags"])

    def test_ingested_followup_is_skipped_for_suppressed_contact(self):
        worker = self.worker()
        followup = {"title": "Call back", "assignee_seat": "chris"}
        self.assertEqual(worker.ingest(self.record("smsgate:a", followup=followup)), "created")
        self.db.suppress(self.grok, [A], "opt-out")
        self.assertEqual(worker.ingest(self.record("smsgate:b", followup=followup)), "created")
        self.assertEqual(self.count("interaction"), 2)
        self.assertEqual(self.count("task"), 1)

    def test_authentication_and_seat_permissions(self):
        _, task = self.follow()
        routes = [
            ("GET", "/v1/followups", None),
            ("POST", "/v1/followups", {"party_id": self.pid, "title": "Call"}),
            ("GET", f"/v1/contacts/{self.pid}/followups", None),
            ("POST", f"/v1/followups/{task['id']}/complete", {}),
            ("PATCH", f"/v1/followups/{task['id']}/assignee", {"assignee_seat": "chris"}),
            ("GET", "/v1/interactions/purpose-flags", None),
        ]
        for method, path, body in routes:
            with self.subTest(method=method, path=path):
                self.assertEqual(self.req(method, path, body, seat="")[0], 401)
                for seat in ("relay", "gmail-poller", "caller-context"):
                    self.assertEqual(self.req(method, path, body, seat=seat)[0], 403)
                if method != "GET":
                    self.assertEqual(self.req(method, path, body, seat="buzz")[0], 403)
        self.db.conn.execute("UPDATE credential SET revoked=1 WHERE id=?", (self.tokens["grok"]["cred_id"],))
        self.assertEqual(self.req("GET", "/v1/followups")[0], 401)

    def test_no_delete_endpoints_and_no_sending(self):
        _, task = self.follow()
        self.assertEqual(self.req("DELETE", f"/v1/followups/{task['id']}", seat="chris")[0], 405)
        self.assertEqual(self.req("POST", f"/v1/followups/{task['id']}/send", {})[0], 404)
        self.assertEqual(self.count("task"), 1)
        self.assertEqual(self.count("outbox"), 0)

    def test_flag_off_preserves_previous_behavior(self):
        for value in (None, "off", "unexpected"):
            with self.subTest(value=value):
                if value is None:
                    os.environ.pop(fu.FLAG, None)
                else:
                    os.environ[fu.FLAG] = value
                os.environ[ing.FLAG] = "on"
                os.environ[gm.FLAG] = "on"
                self.assertEqual(self.req("POST", "/v1/followups", {"party_id": self.pid, "title": "Call"})[0], 404)
                self.assertEqual(self.req("GET", "/v1/followups")[0], 404)
                self.assertEqual(self.req("GET", "/v1/interactions/purpose-flags")[0], 404)
                status, row = self.interaction(purpose=...)
                self.assertEqual(status, 201)
                self.assertNotIn("purpose_flags", row)
                self.assertEqual(self.req("POST", "/v1/tasks", {"party_id": self.pid, "title": "Legacy"})[0], 201)
        self.assertFalse(ing.enabled({fu.FLAG: "on"}))
        self.assertFalse(gm.enabled({fu.FLAG: "on"}))
        self.assertEqual(privacy_mode("CRM_RETENTION_MODE"), "off")
        self.assertEqual(privacy_mode("CRM_FORGET_MODE"), "off")


if __name__ == "__main__":
    unittest.main()
