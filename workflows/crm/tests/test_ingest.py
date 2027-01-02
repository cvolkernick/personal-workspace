"""CRM P2 PR 4 ingestion. Synthetic fixtures only; no network or live credentials."""

from __future__ import annotations

import contextlib
import io
import json
import os
import socket
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from workflows.crm.contacts import contact_by_phone
from workflows.crm.core import CrmDB
from workflows.crm import ingest as ing

A = "+12395550101"
B = "+12075550199"
LINE = "+19062406221"
L904 = "+19043343975"
KEY = b"synthetic-tombstone-key-for-tests-only"


class FakeClient:
    def __init__(self, responses=None):
        self.responses = responses or {}
        self.calls = []

    def get(self, path, params=None):
        self.calls.append((path, dict(params or {})))
        value = self.responses.get(path)
        if callable(value):
            value = value(params or {})
        if isinstance(value, Exception):
            raise value
        if value is None:
            defaults = {
                "/v1/calls": {"calls": []},
                "/v1/sms/conversations": {"data": []},
                "/messages": [],
                "/inbox": [],
            }
            return 200, defaults.get(path, {})
        if isinstance(value, tuple):
            return value
        return 200, value


class IngestTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.dbpath = self.root / "crm.db"
        self.db = CrmDB(self.dbpath)
        self.addCleanup(self.db.close)
        self.env = {ing.FLAG: "on"}
        self.worker = ing.Ingestor(self.db, key=KEY, environ=self.env)
        for name in ("connect", "connect_ex"):
            p = mock.patch.object(socket.socket, name, side_effect=AssertionError("network disabled"))
            p.start()
            self.addCleanup(p.stop)

    def rows(self, table="interaction"):
        return [dict(r) for r in self.db.conn.execute(f"SELECT * FROM {table}")]

    def call(self, cid="c5959d5f", phone=A, at="2026-10-09T14:20:00Z", **kw):
        data = {
            "call_id": cid,
            "from": LINE,
            "to": phone,
            "inbound": False,
            "created_at": at,
            "completed": True,
            "status": "completed",
            "answered_by": "voicemail",
            "call_length": 0.5,
            "summary": "Discussed vehicle storage",
            "metadata": {"purpose": "storage lot lease inquiry", "placed_by": "grok"},
        }
        data.update(kw)
        return data

    def sms(self, mid="m1", phone=A, text="Is the car available?", at="2026-10-09T15:00:00-04:00"):
        return {
            "event": "sms:received",
            "id": "event-" + mid,
            "payload": {
                "messageId": mid,
                "sender": phone,
                "recipient": L904,
                "message": text,
                "receivedAt": at,
            },
        }

    def inbound(self, mid="in-sms", phone=A, at="2027-01-02T14:00:00Z", **kw):
        data = {
            "schema": "panamerica.crm.interaction.v1",
            "channel": "sms",
            "direction": "in",
            "provider": "smsgate",
            "provider_msg_id": "smsgate:" + mid,
            "from_addr": phone,
            "to_addr": L904,
            "summary": "Inbound text on 904",
            "outcome": "received",
            "error_code": "",
            "occurred_at": at,
            "logged_by": "bland-relay",
            "metadata": {"stop": False},
            "party_hint": {"phone": None},
        }
        data.update(kw)
        return data

    def outbound(self, mid="m2", phone=A, at="2026-10-09T19:05:00Z"):
        return {
            "schema": "panamerica.crm.interaction.v1",
            "channel": "sms",
            "direction": "outbound",
            "provider": "smsgate",
            "provider_msg_id": "smsgate:" + mid,
            "from_addr": L904,
            "to_addr": phone,
            "summary": "Text reply from 904",
            "outcome": "sent",
            "error_code": "",
            "occurred_at": at,
            "logged_by": "bland-relay",
            "metadata": {"purpose": "rental availability", "placed_by": "grok"},
            "party_hint": {"phone": phone, "display_name": None, "type": None, "tags": [], "source": "904-sms"},
        }

    def write(self, records, blank=False):
        path = self.root / "crm_outbox.jsonl"
        text = "".join(json.dumps(r) + "\n" for r in records)
        if blank:
            text += "\n"
        path.write_text(text)
        return path

    def tombstone(self, kind, value):
        self.db.conn.execute(
            "INSERT INTO tombstone(kind,hmac,created_at) VALUES (?,?,?)",
            (kind, ing.tombstone_hmac(KEY, kind, value), "2026-12-30T00:00:00Z"),
        )

    def test_october_9_replay(self):
        calls = [
            self.call(metadata={}),
            self.call("storage-yard", B, "2026-10-09T16:40:00Z"),
        ]
        client = FakeClient({"/v1/calls": {"calls": calls}})
        result = ing.Poller(self.worker, bland=client).run(datetime(2026, 10, 9, 16, 50, tzinfo=timezone.utc))
        self.assertEqual(result["counts"]["created"], 2)
        self.assertEqual(client.calls[0][1]["start_date"], "2026-10-09T04:00:00+00:00")
        grok = self.db.actor_for_seat("grok")
        first = contact_by_phone(self.db, grok, A)["interactions"][0]
        second = contact_by_phone(self.db, grok, B)["interactions"][0]
        self.assertEqual(first["purpose"], "not recorded")
        self.assertEqual(first["outcome"], "voicemail")
        self.assertEqual(first["occurred_at"], "2026-10-09T10:20:00-04:00")
        self.assertEqual(second["purpose"], "storage lot lease inquiry")
        self.assertEqual({r["duration_s"] for r in self.rows()}, {30})
        self.assertEqual({r["type"] for r in self.rows("party")}, {"other"})

    def test_backfill_boundary_is_october_9_eastern(self):
        self.assertEqual(ing.Ingestor(self.db, environ=self.env).ingest(
            self.outbound(at="2026-10-09T04:00:00Z")), "created")
        with self.assertRaises(ing.Skip) as ctx:
            self.worker.ingest(self.outbound("older", at="2026-10-09T03:59:59Z"))
        self.assertEqual(ctx.exception.reason, "before_backfill")
        self.assertEqual(len(self.rows()), 1)

    def test_inbound_call_and_concurrency_rejection(self):
        inbound = self.call("in1", inbound=True, **{"from": A, "to": LINE},
                            answered_by="human", summary=None,
                            transcripts=[{"user": "user", "text": "I need to return a car"}])
        rejected = self.call("busy1", answered_by=None, completed=False,
                             error_message="concurrency limit reached")
        pending = self.call("pending1", completed=False, status="in-progress", answered_by=None)
        other = self.call("other1", **{"from": "+13055550100", "to": "+13055550101"})
        client = FakeClient({"/v1/calls": {"calls": [inbound, rejected, pending, other]}})
        result = ing.Poller(self.worker, bland=client).run()
        self.assertEqual(result["counts"]["created"], 2)
        self.assertEqual(result["counts"]["pending"], 1)
        self.assertEqual(result["counts"]["other_line"], 1)
        rows = {r["provider_msg_id"]: r for r in self.rows()}
        self.assertEqual(rows["in1"]["direction"], "in")
        self.assertEqual(rows["in1"]["summary"], "I need to return a car")
        self.assertEqual(rows["in1"]["body"], "")
        self.assertEqual(rows["busy1"]["outcome"], "concurrency-rejected")

    def test_smsgate_inbound_outbound_and_delivery_updates(self):
        self.assertEqual(self.worker.ingest(ing.smsgate(self.sms())), "created")
        self.assertEqual(self.worker.ingest(self.outbound()), "created")
        delivered = self.outbound(at="2026-10-09T19:06:00Z")
        delivered["outcome"] = "delivered"
        self.assertEqual(self.worker.ingest(delivered), "updated")
        self.assertEqual(self.worker.ingest(self.outbound()), "duplicate")
        rows = {r["provider_msg_id"]: r for r in self.rows()}
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows["smsgate:m2"]["outcome"], "delivered")
        self.assertEqual(rows["smsgate:m2"]["occurred_at"], "2026-10-09T19:05:00Z")
        self.assertEqual(rows["smsgate:m1"]["direction"], "in")
        self.assertEqual(len(self.rows("party")), 1)
        self.assertEqual(self.rows("party")[0]["status"], "new")

    def test_smsgate_webhook_failure_and_stop(self):
        failed = {
            "event": "sms:failed",
            "payload": {
                "messageId": "f1", "recipient": A, "failedAt": "2026-10-10T12:00:00Z",
                "reason": "unreachable",
            },
        }
        self.worker.ingest(ing.smsgate(failed))
        self.worker.ingest(ing.smsgate(self.sms("stop1", B, "STOP")))
        rows = {r["provider_msg_id"]: r for r in self.rows()}
        self.assertEqual(rows["smsgate:f1"]["outcome"], "failed")
        self.assertEqual(rows["smsgate:f1"]["error_code"], "unreachable")
        self.assertEqual(self.rows("suppression")[0]["key_norm"], "phone:2075550199")

    def test_duplicate_ids_across_outbox_and_poller(self):
        call = self.call()
        outbox = ing.bland_call(call)
        self.assertEqual(self.worker.ingest(outbox), "created")
        alias = dict(outbox, provider_msg_id="call:c5959d5f")
        self.assertEqual(self.worker.ingest(alias), "duplicate")
        client = FakeClient({"/v1/calls": {"calls": [call]}})
        self.assertEqual(ing.Poller(self.worker, bland=client).run()["counts"]["duplicate"], 1)
        self.assertEqual(len(self.rows()), 1)
        conflict = self.outbound()
        conflict["provider_msg_id"] = "smsgate:same"
        self.worker.ingest(conflict)
        with self.assertRaises(ing.IngestError):
            self.worker.ingest(self.outbound("same", B))
        self.assertEqual(len(self.rows()), 2)
        self.assertEqual(len(self.rows("party")), 1)

    def test_duplicate_fills_missing_metadata(self):
        self.worker.ingest(ing.bland_call(self.call(metadata={}, summary=None)))
        self.assertEqual(self.worker.ingest(ing.bland_call(self.call())), "updated")
        row = self.rows()[0]
        self.assertEqual(row["purpose"], "storage lot lease inquiry")
        self.assertEqual(row["summary"], "Discussed vehicle storage")

    def test_560_record_outbox_replay_preserves_file(self):
        records = []
        for n in range(361):
            phone = f"+1239555{n % 100:04d}"
            records.append(self.outbound(f"sms-{n}", phone))
        for n in range(199):
            phone = f"+1207555{n % 80:04d}"
            call = ing.bland_call(self.call(
                f"call-{n}", phone, inbound=True, **{"from": phone, "to": LINE}
            ))
            call["schema"] = "panamerica.crm.interaction.v1"
            records.append(call)
        records[-1] = dict(records[0])
        path = self.write(records, blank=True)
        original = path.read_bytes()
        self.assertEqual(len(original.splitlines()), 561)
        self.assertEqual(len({r["provider_msg_id"] for r in records}), 559)

        first = self.worker.drain(path)
        self.assertEqual(first["counts"]["records"], 560)
        self.assertEqual(first["counts"]["created"], 559)
        self.assertEqual(first["counts"]["duplicate"], 1)
        self.assertEqual(first["errors"], [])
        changes = self.db.conn.total_changes
        second = self.worker.drain(path)
        self.assertEqual(second["counts"]["duplicate"], 560)
        self.assertEqual(self.db.conn.total_changes, changes)
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(len(self.rows()), 559)

    def test_malformed_and_partial_lines_are_reported_without_data(self):
        path = self.write([self.outbound()])
        with path.open("ab") as f:
            f.write(b"private invalid content\n")
            f.write(b'{"provider":')
        result = self.worker.drain(path)
        self.assertEqual(result["counts"]["created"], 1)
        self.assertEqual(result["counts"]["invalid"], 1)
        self.assertEqual(result["counts"]["partial"], 1)
        self.assertNotIn("private invalid content", json.dumps(result))

    def test_linked_followup_is_created_once(self):
        record = ing.bland_call(self.call())
        record["followup"] = {
            "title": "Chris to call back",
            "due_at": "2026-10-10T09:00:00-04:00",
            "assignee_seat": "grok",
        }
        self.worker.ingest(record)
        self.db.conn.execute("UPDATE task SET status='done'")
        self.worker.ingest(record)
        tasks = self.rows("task")
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["status"], "done")
        self.assertEqual(tasks[0]["interaction_id"], self.rows()[0]["id"])

    def test_tombstones_block_contacts_and_messages(self):
        self.tombstone("identity", A)
        self.tombstone("message", "smsgate:deleted")
        self.assertEqual(self.worker.ingest(ing.smsgate(self.sms())), "blocked")
        self.assertEqual(self.worker.ingest(self.outbound("deleted", B)), "blocked")
        self.assertEqual(self.rows(), [])
        self.assertEqual(self.rows("party"), [])
        self.assertEqual(self.worker.ingest(self.outbound("allowed", B)), "created")

    def test_tombstones_block_updates_and_opt_out_reimport(self):
        self.worker.ingest(self.outbound())
        self.tombstone("opt_out", A)
        update = self.outbound()
        update["outcome"] = "delivered"
        self.assertEqual(self.worker.ingest(update), "blocked")
        self.assertEqual(self.rows()[0]["outcome"], "sent")
        self.tombstone("do_not_contact", B)
        self.assertEqual(self.worker.ingest(self.outbound("b1", B)), "blocked")

    def test_tombstone_key_is_only_required_when_tombstones_exist(self):
        self.assertIsNone(ing.load_tombstone_key(self.db, {}))
        self.tombstone("identity", A)
        with self.assertRaises(ing.IngestError):
            ing.load_tombstone_key(self.db, {})
        worker = ing.Ingestor(self.db, environ=self.env)
        with self.assertRaises(ing.IngestError):
            worker.ingest(self.outbound())
        path = self.root / "key"
        path.write_bytes(KEY)
        path.chmod(0o600)
        self.assertEqual(ing.load_tombstone_key(self.db, {"CRM_TOMBSTONE_KEY_FILE": str(path)}), KEY)
        path.chmod(0o644)
        with self.assertRaises(ing.IngestError):
            ing.load_tombstone_key(self.db, {"CRM_TOMBSTONE_KEY_FILE": str(path)})
        self.assertEqual(self.rows(), [])

    def test_flag_off_means_no_ingest(self):
        path = self.write([self.outbound()])
        for env in ({}, {ing.FLAG: "off"}, {ing.FLAG: "unexpected"}):
            worker = ing.Ingestor(self.db, environ=env)
            client = FakeClient()
            self.assertEqual(worker.ingest(self.outbound()), "disabled")
            self.assertEqual(worker.drain(path), {"disabled": True})
            self.assertEqual(ing.Poller(worker, bland=client).run(), {"disabled": True})
            output = io.StringIO()
            with mock.patch("workflows.crm.core.CrmDB", side_effect=AssertionError("database opened")):
                with contextlib.redirect_stdout(output):
                    code = ing.main(["--db", str(self.dbpath), "--outbox", str(path)], environ=env)
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(output.getvalue()), {"disabled": True})
            self.assertEqual(client.calls, [])
        self.assertEqual(self.rows(), [])

    def test_stored_content_is_scrubbed_and_export_is_untouched(self):
        export = self.root / "store.json"
        export.write_text('{"fixture": true}')
        self.db.set_export_path(export)
        before = export.read_bytes()
        text = "Card 4111 1111 1111 1111, email sam@example.com, gate code 4417"
        self.worker.ingest(ing.smsgate(self.sms(text=text)))
        dump = "\n".join(self.db.conn.iterdump())
        for secret in ("4111", "sam@example.com", "4417"):
            self.assertNotIn(secret, dump)
        self.assertEqual(self.rows()[0]["body"], "")
        self.assertEqual(export.read_bytes(), before)
        self.assertEqual(self.rows("credential"), [])

    def test_bland_sms_polling(self):
        conversation = {
            "id": "convo1", "user_number": A, "agent_number": LINE,
        }
        detail = dict(conversation, messages=[
            {"id": "1", "created_at": "2026-10-09T14:00:00Z", "sender": "USER", "message": "Hello"},
            {"id": "2", "created_at": "2026-10-09T14:01:00Z", "sender": "AGENT", "message": "How can I help?"},
        ])
        client = FakeClient({
            "/v1/sms/conversations": {"data": [conversation]},
            "/v1/sms/conversations/convo1": {"data": detail},
        })
        poller = ing.Poller(self.worker, bland=client)
        self.assertEqual(poller.run()["counts"]["created"], 2)
        self.assertEqual(poller.run()["counts"]["duplicate"], 2)
        self.assertEqual({r["direction"] for r in self.rows()}, {"in", "out"})

    def test_smsgate_polling(self):
        cloud = FakeClient({
            "/messages": [{
                "id": "out1", "state": "Delivered",
                "recipients": [{"phoneNumber": A}],
                "states": {"Pending": "2026-10-09T12:00:00Z"},
                "textMessage": {"text": "Rental confirmed"},
            }],
        })
        inbox = FakeClient({
            "/inbox": [{
                "id": "in1", "type": "SMS", "sender": B, "recipient": L904,
                "contentPreview": "Thanks", "createdAt": "2026-10-09T13:00:00Z",
            }],
        })
        result = ing.Poller(self.worker, smsgate_cloud=cloud, smsgate_inbox=inbox).run()
        self.assertEqual(result["counts"]["created"], 2)
        self.assertEqual({r["provider_msg_id"] for r in self.rows()}, {"smsgate:out1", "smsgate:in1"})

    def test_pagination(self):
        calls = [self.call(f"p{n}") for n in range(ing.PAGE_SIZE + 1)]

        def page(params):
            return {"calls": calls[params["from"]:params["to"]]}

        client = FakeClient({"/v1/calls": page})
        result = ing.Poller(self.worker, bland=client).run()
        self.assertEqual(result["counts"]["created"], ing.PAGE_SIZE + 1)
        self.assertEqual(len([c for c in client.calls if c[0] == "/v1/calls"]), 2)

    def test_provider_errors_retry_on_next_run(self):
        self.worker.ingest(self.outbound())
        client = FakeClient({"/v1/calls": (503, {})})
        poller = ing.Poller(self.worker, bland=client)
        result = poller.run()
        self.assertEqual(result["errors"], [{"source": "bland_calls", "error": "HTTP 503"}])
        self.assertEqual(self.db._meta("crm_p2_poll_bland_calls"), "")
        client.responses["/v1/calls"] = {"calls": [self.call()]}
        self.assertEqual(poller.run()["counts"]["created"], 1)
        self.assertTrue(self.db._meta("crm_p2_poll_bland_calls"))

    def test_rate_limit_stops_and_backs_off(self):
        client = FakeClient({"/v1/calls": (429, {})})
        gateway = FakeClient()
        poller = ing.Poller(self.worker, bland=client, smsgate_cloud=gateway)
        now = datetime(2026, 12, 30, 13, 0, tzinfo=timezone.utc)
        self.assertTrue(poller.run(now)["rate_limited"])
        self.assertTrue(poller.run(now)["rate_limited"])
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(gateway.calls, [])

    def test_http_client_only_sends_get(self):
        class Response:
            status = 200
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def read(self, size): return b'{"calls": []}'

        opener = mock.Mock()
        opener.open.return_value = Response()
        client = ing.ReadClient("https://provider.invalid", "fixture-key", opener=opener,
                                sleep=lambda _: None)
        self.assertEqual(client.get("/v1/calls", {"limit": 10})[0], 200)
        request = opener.open.call_args[0][0]
        self.assertEqual(request.get_method(), "GET")
        self.assertIsNone(request.data)
        self.assertFalse(hasattr(client, "post"))

    def test_anonymous_call_and_qa_record(self):
        anonymous = self.call("anon", inbound=True, **{"from": "", "to": LINE})
        self.assertEqual(self.worker.ingest(ing.bland_call(anonymous)), "created")
        self.assertEqual(self.worker.ingest(ing.bland_call(anonymous)), "duplicate")
        self.assertEqual(self.rows("identity"), [])
        qa = ing.bland_call(self.call("qa1", metadata={"qa": True}))
        counts_path = self.write([qa])
        self.assertEqual(self.worker.drain(counts_path)["counts"]["qa"], 1)

    def test_failed_write_rolls_back_new_contact(self):
        with mock.patch.object(self.db, "_audit", side_effect=RuntimeError("fixture failure")):
            with self.assertRaises(RuntimeError):
                self.worker.ingest(self.outbound())
        self.assertEqual(self.rows("party"), [])
        self.assertEqual(self.rows("identity"), [])
        self.assertEqual(self.rows(), [])

    def test_cli_enabled_drains_outbox(self):
        path = self.write([self.outbound()])
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = ing.main(
                ["--db", str(self.dbpath), "--outbox", str(path), "--outbox-only"],
                environ=self.env,
            )
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output.getvalue())["outbox"]["counts"]["created"], 1)
        self.assertEqual(os.path.exists(path), True)

    def test_short_code_inbound_is_skipped_and_phone_still_ingests(self):
        short = self.inbound(
            "short1",
            "22395",
            metadata={"stop": True},
            party_hint={"phone": None, "display_name": None, "type": None, "tags": []},
        )
        with self.assertRaises(ing.Skip) as ctx:
            ing.normalize_outbox(self.inbound("short-plus", " +22395 "))
        self.assertEqual(ctx.exception.reason, "short_code")
        normal = self.inbound("phone1", A)
        path = self.write([short, normal])
        original = path.read_bytes()
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = ing.main(
                ["--db", str(self.dbpath), "--outbox", str(path), "--outbox-only"],
                environ=self.env,
            )
        self.assertEqual(code, 0)
        result = json.loads(output.getvalue())["outbox"]
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["counts"]["short_code"], 1)
        self.assertEqual(result["counts"]["created"], 1)
        self.assertEqual(path.read_bytes(), original)
        rows = self.rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["provider_msg_id"], "smsgate:phone1")
        self.assertEqual(rows[0]["from_addr"], A)

    def test_empty_non_short_code_address_still_errors(self):
        empty = self.inbound("empty1", "")
        with self.assertRaises(ing.IngestError) as ctx:
            self.worker.ingest(empty)
        self.assertEqual(str(ctx.exception), "missing contact number")
        malformed = self.inbound("bad1", "12")
        with self.assertRaises(ing.IngestError) as ctx:
            self.worker.ingest(malformed)
        self.assertEqual(str(ctx.exception), "missing contact number")
        path = self.write([empty])
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = ing.main(
                ["--db", str(self.dbpath), "--outbox", str(path), "--outbox-only"],
                environ=self.env,
            )
        self.assertEqual(code, 1)
        result = json.loads(output.getvalue())["outbox"]
        self.assertEqual(result["counts"]["invalid"], 1)
        self.assertEqual(result["errors"][0]["error"], "missing contact number")
        self.assertEqual(self.rows(), [])


if __name__ == "__main__":
    unittest.main()
