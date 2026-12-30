"""#1097 PR 3: phone lookup and filtered caller context. In-process fixtures only."""

from __future__ import annotations

import json
import math
import os
import socket
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from workflows.crm.api import dispatch  # noqa: E402
from workflows.crm.contacts import contact_by_phone, to_et  # noqa: E402
from workflows.crm.core import CrmDB  # noqa: E402
from workflows.crm.ids import ulid  # noqa: E402
from workflows.crm.normalize import lookup_phone_e164  # noqa: E402
from workflows.crm.pii import scrub  # noqa: E402
from workflows.crm.schema import privacy_mode  # noqa: E402

PN = "+12395550101"
OTHER = "+12075550199"


def stamp(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def hdr(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"} if token else {}


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = CrmDB(Path(self.tmp.name) / "crm.db")
        self.addCleanup(self.db.close)
        self.grok_actor = self.db.actor_for_seat("grok")
        self.tokens = {
            seat: self.db.issue_token(seat)
            for seat in ("grok", "buzz", "caller-context", "relay", "gmail-poller", "alexandra")
        }
        self.grok = self.tokens["grok"]["token"]
        self.cc = self.tokens["caller-context"]["token"]
        patcher = mock.patch.object(socket.socket, "connect", side_effect=AssertionError("network disabled"))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.seq = 0

    def get(self, pn: str = PN, token: str | None = None, extra: str = ""):
        token = self.cc if token is None else token
        return dispatch(
            self.db, "GET", f"/v1/contacts/by-phone?pn={quote(pn)}{extra}", hdr(token), b""
        )

    def party(self, phone: str = PN, name: str = "Sam Rivera", **extra) -> str:
        doc, _ = self.db.create_party(
            self.grok_actor,
            {
                "type": "customer",
                "display_name": name,
                "status": "new",
                "phone": phone,
                **extra,
            },
        )
        return doc["id"]

    def interaction(self, pid: str, **extra) -> str:
        self.seq += 1
        payload = {
            "party_id": pid,
            "channel": "call",
            "direction": "out",
            "provider": "bland",
            "provider_msg_id": f"fixture:{self.seq}",
            "summary": "Asked about storage",
            "outcome": "answered",
            "occurred_at": stamp(datetime.now(timezone.utc) - timedelta(minutes=self.seq)),
        }
        purpose = extra.pop("purpose", "Discuss outdoor storage")
        payload.update(extra)
        row, _ = self.db.add_interaction(self.grok_actor, payload)
        self.db.conn.execute("UPDATE interaction SET purpose = ? WHERE id = ?", (purpose, row["id"]))
        return row["id"]

    def context(self, pid_token: str | None = None, now=None, limit=5):
        return contact_by_phone(
            self.db, self.db.actor_for_seat("caller-context"), PN, limit=limit, now=now
        )


class NormalizationTests(unittest.TestCase):
    def test_equivalents(self):
        for raw in (
            "(239) 555-0101", "239-555-0101", "+12395550101", "12395550101",
            "239.555.0101", "+1 (239) 555-0101", "01112395550101", "tel:+12395550101",
        ):
            with self.subTest(raw=raw):
                self.assertEqual(lookup_phone_e164(raw), PN)
        self.assertEqual(lookup_phone_e164("+44 20 7946 0958"), "+442079460958")
        self.assertEqual(lookup_phone_e164("011 44 20 7946 0958"), "+442079460958")

    def test_invalid(self):
        for raw in ("", "12345", "call2395550101", "2395550101 ext 2", "++12395550101",
                    "+0123456789", "1395550101", "abc", "+", "２３９５５５０１０１"):
            with self.subTest(raw=raw):
                self.assertEqual(lookup_phone_e164(raw), "")


class LookupTests(Base):
    def test_variants_match_stored_normalized_phone(self):
        pid = self.party(phone="(239) 555-0101")
        stored = self.db.conn.execute(
            "SELECT value_norm FROM identity WHERE party_id=? AND kind='phone'", (pid,)
        ).fetchone()[0]
        self.assertEqual(stored, PN)
        for raw in ("(239) 555-0101", "239-555-0101", PN, "12395550101", "239.555.0101"):
            for token in (self.cc, self.grok, self.tokens["buzz"]["token"]):
                status, body = self.get(raw, token)
                self.assertEqual(status, 200, raw)
                self.assertEqual(body["type"], "customer")
        status, body = dispatch(
            self.db, "GET", "/v1/contacts/by-phone?phone=2395550101", hdr(self.grok), b""
        )
        self.assertEqual((status, body["party"]["id"]), (200, pid))

    def test_legacy_stored_formats(self):
        pid = self.party()
        self.db.conn.execute(
            "UPDATE identity SET value_norm=? WHERE party_id=?", ("(239) 555-0101", pid)
        )
        self.assertEqual(self.get()[0], 200)
        other = self.party(OTHER, "Morgan Ellis")
        self.db.conn.execute(
            "UPDATE identity SET value_norm=? WHERE party_id=?", ("239-555-0101", other)
        )
        self.assertEqual(self.get(), (409, {"error": "ambiguous phone"}))

    def test_international_lookup(self):
        pid = self.party()
        self.db.conn.execute(
            "UPDATE identity SET value_norm=? WHERE party_id=?", ("+442079460958", pid)
        )
        self.assertEqual(self.get("+44 20 7946 0958")[0], 200)

    def test_unknown_archived_invalid_and_conflicting(self):
        pid = self.party()
        self.assertEqual(self.get(OTHER), (404, {"error": "not found"}))
        self.assertEqual(self.get("")[0], 400)
        self.assertEqual(self.get("invalid")[0], 400)
        self.assertEqual(self.get(PN, extra="&limit=x")[0], 400)
        self.assertEqual(self.get(PN, extra="&phone=" + quote(OTHER))[0], 400)
        self.db.conn.execute("UPDATE party SET archived=1 WHERE id=?", (pid,))
        self.assertEqual(self.get(), (404, {"error": "not found"}))

    def test_internal_response_followups_and_last_n(self):
        pid = self.party(tags=["storage"], email="sam@example.com")
        base = datetime(2026, 10, 9, 14, 20, tzinfo=timezone.utc)
        for i in range(8):
            self.interaction(
                pid, summary=f"contact number {i}", outcome="voicemail",
                body="PRIVATE FULL MESSAGE", occurred_at=stamp(base + timedelta(hours=i)),
            )
        self.db.add_task(self.grok_actor, {"party_id": pid, "title": "Call back about storage", "due_at": "2026-10-10T13:00:00Z"})
        self.db.add_task(self.grok_actor, {"party_id": pid, "title": "Send details", "due_at": "2026-10-12"})
        done = self.db.add_task(self.grok_actor, {"party_id": pid, "title": "Completed work"})
        self.db.update_task(self.grok_actor, done["id"], {"status": "done"})
        status, body = self.get(PN, self.grok, "&limit=3")
        self.assertEqual(status, 200)
        self.assertEqual(
            body["party"],
            {"id": pid, "type": "customer", "status": "new", "display_name": "Sam Rivera", "tags": ["storage"]},
        )
        self.assertEqual([i["summary"] for i in body["interactions"]],
                         ["contact number 7", "contact number 6", "contact number 5"])
        self.assertEqual(body["interactions"][-1]["occurred_at"], "2026-10-09T15:20:00-04:00")
        self.assertEqual(body["interactions"][-1]["occurred_text"], "Fri Oct 9 3:20 PM ET")
        self.assertEqual(body["open_followups"], ["Call back about storage", "Send details"])
        self.assertEqual(body["followups"][1]["due_at"], "2026-10-12")
        self.assertNotIn("PRIVATE FULL MESSAGE", json.dumps(body))
        self.assertNotIn("sam@example.com", json.dumps(body))
        self.assertEqual(len(self.get(PN, self.grok)[1]["interactions"]), 5)
        self.assertEqual(len(self.get(PN, self.grok, "&limit=999")[1]["interactions"]), 8)

    def test_ordering_respects_timezone_and_dst(self):
        pid = self.party()
        self.interaction(pid, purpose="Earlier", occurred_at="2026-10-09T10:00:00-04:00")
        self.interaction(pid, purpose="Later", occurred_at="2026-10-09T15:00:00Z")
        body = self.get(PN, self.grok)[1]
        self.assertEqual([i["purpose"] for i in body["interactions"]], ["Later", "Earlier"])
        self.assertEqual(to_et("2026-11-02T15:00:00Z")[0], "2026-11-02T10:00:00-05:00")
        self.assertEqual(to_et("2026-07-02T15:00:00+00:00")[0], "2026-07-02T11:00:00-04:00")
        self.assertEqual(to_et("garbage"), ("", ""))

    def test_merged_contact_lookup(self):
        survivor = self.party()
        loser = self.party(OTHER, "Samuel Rivera")
        self.interaction(loser, purpose="Confirm pickup")
        self.db.merge_parties(self.grok_actor, survivor, loser)
        status, body = self.get()
        self.assertEqual(status, 200)
        self.assertEqual(body["interactions"][0]["purpose"], "Confirm pickup")


class AccessTests(Base):
    def test_caller_context_is_read_only(self):
        pid = self.party()
        iid = self.interaction(pid)
        task = self.db.add_task(self.grok_actor, {"party_id": pid, "title": "Follow up"})
        before = list(self.db.conn.iterdump())
        routes = [
            ("GET", f"/v1/parties/{pid}"),
            ("GET", f"/v1/parties/{pid}/timeline"),
            ("GET", "/v1/parties/by-identity?phone=" + quote(PN)),
            ("GET", "/v1/search?q=Sam"),
            ("GET", "/v1/tasks"),
            ("GET", "/v1/notes?party_id=" + pid),
            ("GET", "/v1/audit"),
            ("POST", "/v1/parties"),
            ("POST", "/v1/parties/merge"),
            ("POST", "/v1/interactions"),
            ("POST", "/v1/notes"),
            ("POST", "/v1/tasks"),
            ("POST", "/v1/contacts/by-phone"),
            ("PUT", "/v1/contacts/by-phone"),
            ("PATCH", "/v1/contacts/by-phone"),
            ("PATCH", f"/v1/parties/{pid}"),
            ("PATCH", f"/v1/tasks/{task['id']}"),
            ("DELETE", f"/v1/parties/{pid}"),
        ]
        headers = {**hdr(self.cc), "X-CRM-Scope": "read:*"}
        for method, path in routes:
            with self.subTest(method=method, path=path):
                status, _ = dispatch(self.db, method, path, headers, b"{}")
                self.assertEqual(status, 403)
        self.assertEqual(self.get(PN, self.cc, "&limit=20")[0], 200)
        self.assertEqual(list(self.db.conn.iterdump()), before)
        status, _ = dispatch(
            self.db, "DELETE", "/v1/contacts/by-phone?pn=" + quote(PN), headers, b""
        )
        self.assertEqual(status, 403)
        self.assertIsNotNone(self.db.conn.execute("SELECT 1 FROM interaction WHERE id=?", (iid,)).fetchone())

    def test_authentication_and_other_seats(self):
        self.party()
        self.assertEqual(self.get(PN, "")[0], 401)
        self.assertEqual(self.get(PN, "fixture-invalid")[0], 401)
        for seat in ("relay", "gmail-poller"):
            headers = {**hdr(self.tokens[seat]["token"]), "X-CRM-Scope": "read:caller-context"}
            status, _ = dispatch(self.db, "GET", "/v1/contacts/by-phone?pn=" + quote(PN), headers, b"")
            self.assertEqual(status, 403)
        self.db.revoke_token(self.tokens["caller-context"]["cred_id"])
        self.assertEqual(self.get()[0], 401)

    def test_no_deletion_and_flags_off(self):
        pid = self.party()
        self.interaction(pid, occurred_at="2020-01-01T00:00:00Z")
        self.assertEqual(self.context()["interactions"], [])
        self.assertEqual(self.db.conn.execute("SELECT COUNT(*) FROM interaction").fetchone()[0], 1)
        status, body = dispatch(
            self.db, "DELETE", "/v1/contacts/by-phone?pn=" + quote(PN), hdr(self.grok), b""
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["deleted"], 0)
        self.assertTrue(body.get("dry_run"))
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(privacy_mode("CRM_RETENTION_MODE"), "off")
            self.assertEqual(privacy_mode("CRM_FORGET_MODE"), "off")


class PrivacyTests(Base):
    DIRTY = [
        ("Card 4111 1111 1111 1111 exp soon", "4111"),
        ("SSN 123-45-6789 on file", "123-45-6789"),
        ("Lives at 1420 Ocean View Drive near the beach", "1420 Ocean"),
        ("lockbox code 4417, gate code is 9921", "4417"),
        ("Plate 25EWUH, other plate ABC1234", "25EWUH"),
        ("email sam@example.com or call 239-555-0101", "sam@example.com"),
        ("See https://example.com/private/document", "example.com"),
        ("password is huntertwo", "huntertwo"),
    ]

    def test_scrub(self):
        for text, secret in self.DIRTY:
            with self.subTest(text=text):
                self.assertNotIn(secret, scrub(text))
        self.assertEqual(scrub("Asked about storage lot lease"), "Asked about storage lot lease")
        self.assertIn("2026-10-09", scrub("Pickup on 2026-10-09"))
        self.assertLessEqual(len(scrub("storage " * 100)), 200)

    def test_every_returned_text_field_is_scrubbed(self):
        pid = self.party()
        for text, _ in self.DIRTY:
            self.interaction(pid, purpose=text, summary=text, outcome=text)
            self.db.add_task(self.grok_actor, {"party_id": pid, "title": text})
        for token in (self.cc, self.grok):
            status, body = self.get(PN, token, "&limit=20")
            self.assertEqual(status, 200)
            rendered = json.dumps(body)
            for _, secret in self.DIRTY:
                self.assertNotIn(secret, rendered)

    def test_caller_context_only_contains_allowed_fields(self):
        pid = self.party(
            email="sam@example.com",
            location="77 Private Location",
            tags=["renter", "internal-sensitive-tag"],
        )
        self.interaction(pid, body="FULL PRIVATE BODY", transcript_ref="private-transcript")
        self.db.add_note(self.grok_actor, {"party_id": pid, "body": "PRIVATE NOTE"})
        self.db.add_task(self.grok_actor, {"party_id": pid, "title": "Call back tomorrow"})
        status, body = self.get()
        self.assertEqual(status, 200)
        self.assertEqual(
            set(body), {"type", "caller_type", "turo_booking", "open_followups", "interactions", "tz"}
        )
        self.assertEqual(
            set(body["interactions"][0]),
            {"channel", "direction", "outcome", "purpose", "occurred_at"},
        )
        rendered = json.dumps(body)
        for secret in (pid, PN, "Sam Rivera", "sam@example.com", "77 Private Location",
                       "internal-sensitive-tag", "FULL PRIVATE BODY", "private-transcript", "PRIVATE NOTE"):
            self.assertNotIn(secret, rendered)

    def test_bodies_are_never_used_as_fallback(self):
        pid = self.party()
        self.interaction(pid, purpose="", summary="", body="Entire private conversation")
        self.interaction(pid, purpose="Copied body content", summary="Copied body content",
                         body="Copied body content")
        for token in (self.cc, self.grok):
            rendered = json.dumps(self.get(PN, token, "&limit=20")[1])
            self.assertNotIn("Entire private conversation", rendered)
            self.assertNotIn("Copied body content", rendered)

    def test_other_peoples_records_and_mentions_are_excluded(self):
        pid = self.party()
        other = self.party(OTHER, "Morgan Ellis", email="morgan@example.org", location="Fort Myers Beach")
        mine = self.interaction(
            pid,
            purpose="Discussed pickup with Morgan Ellis; Morgan lives in Fort Myers Beach",
            summary="Ask morgan",
            outcome="Ellis confirmed",
        )
        theirs = self.interaction(other, purpose="Other person's private rental")
        self.interaction(pid, direction="in", **{"from": OTHER}, purpose="Misfiled inbound message")
        self.interaction(pid, direction="out", to=OTHER, purpose="Misfiled outbound message")
        self.db.conn.execute(
            "INSERT INTO vehicle(id, party_id, vin, plate) VALUES (?, ?, ?, ?)",
            (ulid(), other, "1hgcm82633a004352", "plainplate"),
        )
        self.db.add_task(self.grok_actor, {"party_id": pid, "title": "Return plainplate to Ellis", "interaction_id": mine})
        self.db.add_task(self.grok_actor, {"party_id": other, "title": "Unrelated task"})
        self.db.add_task(self.grok_actor, {"title": "Unassigned task"})
        linked = self.db.add_task(self.grok_actor, {"party_id": pid, "title": "Cross linked task"})
        self.db.conn.execute("UPDATE task SET interaction_id=? WHERE id=?", (theirs, linked["id"]))

        for token in (self.cc, self.grok):
            status, body = self.get(PN, token, "&limit=20")
            self.assertEqual(status, 200)
            self.assertEqual(len(body["interactions"]), 1)
            self.assertEqual(len(body["open_followups"]), 1)
            rendered = json.dumps(body).lower()
            for secret in (
                "morgan", "ellis", "fort myers", "plainplate", "other person's",
                "misfiled", "unrelated task", "unassigned task", "cross linked task",
                other.lower(),
            ):
                self.assertNotIn(secret, rendered)


class RelayTests(Base):
    def relay(self):
        folder = str(ROOT / "deploy" / "bland-relay")
        import importlib.util

        spec = importlib.util.spec_from_file_location("crm_test_caller_context", Path(folder) / "caller_context.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_oct_9_callback_replay(self):
        relay = self.relay()
        pid = self.party()
        self.db.conn.execute("UPDATE party SET type='lead' WHERE id=?", (pid,))
        self.interaction(pid, purpose="Lease outdoor vehicle storage", outcome="voicemail",
                         occurred_at="2026-10-09T16:40:00Z")
        self.interaction(pid, channel="email", provider="gmail", purpose="Email subject details",
                         occurred_at="2026-10-09T16:45:00Z")
        now = datetime(2026, 10, 9, 16, 53, tzinfo=timezone.utc)
        doc = self.context(now=now)
        rendered = relay.render(relay.view_from_crm(doc), now, "crm")
        self.assertTrue(rendered["known"])
        self.assertEqual(rendered["caller_type"], "owner_prospect")
        self.assertIn("we called you", rendered["caller_context"])
        self.assertIn("purpose: Lease outdoor vehicle storage", rendered["caller_context"])
        self.assertNotIn("Email subject details", rendered["caller_context"])

    def test_turo_and_summary_fallback(self):
        relay = self.relay()
        pid = self.party(identities=[{"kind": "turo_guest_id", "value": "guest-fixture"}])
        self.interaction(pid, purpose="", summary="Confirm vehicle return")
        body = self.get()[1]
        self.assertTrue(body["turo_booking"])
        self.assertNotIn("guest-fixture", json.dumps(body))
        view = relay.view_from_crm(body)
        self.assertTrue(view["turo_booking"])
        self.assertEqual(view["interactions"][0]["purpose"], "Confirm vehicle return")


class PerformanceTests(Base):
    def test_p95_under_100ms_with_10k_interactions(self):
        parties = []
        phones = []
        self.db.conn.execute("BEGIN")
        now = datetime.now(timezone.utc)
        created = stamp(now)
        try:
            for i in range(200):
                pid = ulid()
                phone = f"+1239555{i:04d}"
                parties.append(pid)
                phones.append(phone)
                self.db.conn.execute(
                    "INSERT INTO party(id,type,display_name,created_at,updated_at) VALUES (?,?,?,?,?)",
                    (pid, "customer", f"Fixtureperson{i} Testsurname{i}", created, created),
                )
                self.db.conn.execute(
                    "INSERT INTO identity(id,party_id,kind,value_norm) VALUES (?,?,?,?)",
                    (ulid(), pid, "phone", phone),
                )
            rows = [
                (ulid(), parties[n % 200], "call", "out", "Discuss storage availability",
                 "Callback requested", stamp(now - timedelta(minutes=n)))
                for n in range(10_000)
            ]
            self.db.conn.executemany(
                """INSERT INTO interaction(id,party_id,channel,direction,purpose,summary,occurred_at)
                   VALUES (?,?,?,?,?,?,?)""",
                rows,
            )
            self.db.conn.execute("COMMIT")
        except Exception:
            self.db.conn.execute("ROLLBACK")
            raise
        self.assertEqual(self.db.conn.execute("SELECT COUNT(*) FROM interaction").fetchone()[0], 10_000)

        def measure(label, numbers):
            times = []
            for i in range(200):
                start = time.perf_counter()
                status, body = self.get(numbers[i % len(numbers)])
                times.append((time.perf_counter() - start) * 1000)
                self.assertEqual(status, 200)
                self.assertEqual(len(body["interactions"]), 5)
            times.sort()
            p95 = times[math.ceil(len(times) * 0.95) - 1]
            print(f"\n{label}: p50={times[len(times)//2]:.2f}ms p95={p95:.2f}ms", file=sys.stderr)
            self.assertLess(p95, 100.0)

        measure("by-phone 10k interactions / 200 parties", phones)
        # Worst-case concentration: all 10k interactions belong to one contact.
        self.db.conn.execute("UPDATE interaction SET party_id=?", (parties[0],))
        measure("by-phone 10k interactions / 1 party", phones[:1])


if __name__ == "__main__":
    unittest.main()
