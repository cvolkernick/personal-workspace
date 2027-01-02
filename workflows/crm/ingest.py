"""Default-off ingestion of Bland calls and SMS into the CRM (#1097 PR 4).

The local runner reads the relay outbox and polls providers with GET requests.
It has no sending capability and never changes or removes the outbox.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import math
import os
import stat
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

from workflows.crm.auth import Actor, CrmError
from workflows.crm.ids import ulid
from workflows.crm.normalize import is_stop_text, lookup_phone_e164, phone_key
from workflows.crm.pii import scrub
from workflows.crm.schema import default_db_path, utc_now

FLAG = "CRM_P2_INGEST"
BACKFILL_START = datetime(2026, 10, 9, tzinfo=ZoneInfo("America/New_York")).astimezone(timezone.utc)
OUR_LINES = frozenset({"+19062406221", "+19043343975"})
LINE_904 = "+19043343975"
PARTY_TYPES = frozenset({"lead", "vendor", "supplier", "customer", "partner", "other"})
ACTOR = Actor(seat="relay", cred_id="in-process", scopes=frozenset())
PAGE_SIZE = 100
MAX_PAGES = 100
POLL_SECONDS = 60


class IngestError(ValueError):
    """An error whose message contains no customer data."""


class Skip(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def enabled(environ=None) -> bool:
    env = os.environ if environ is None else environ
    return str(env.get(FLAG, "")).strip().lower() in {"1", "on", "true"}


def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list, tuple, bool)):
        raise IngestError("invalid text field")
    return str(value).strip()


def _time(value: Any) -> datetime:
    try:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            number = float(value)
            if number > 1e11:
                number /= 1000
            parsed = datetime.fromtimestamp(number, timezone.utc)
        else:
            parsed = datetime.fromisoformat(_text(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except (ValueError, OverflowError, OSError):
        raise IngestError("invalid timestamp") from None


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _phone(value: Any) -> str:
    if value in (None, ""):
        return ""
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        return ""
    number = lookup_phone_e164(str(value))
    return "" if number in OUR_LINES else number


def _is_short_code(value: Any) -> bool:
    """True for a 3–6 digit service/carrier short code, never a CRM party."""
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        return False
    text = str(value).strip()
    if text.startswith("+"):
        text = text[1:].strip()
    return text.isdigit() and 3 <= len(text) <= 6


def _address(value: Any) -> str:
    return lookup_phone_e164(str(value)) if isinstance(value, str) and value else ""


def _direction(value: Any) -> str:
    text = _text(value).lower()
    if text in ("in", "inbound", "received"):
        return "in"
    if text in ("out", "outbound", "sent"):
        return "out"
    raise IngestError("invalid direction")


def tombstone_key_material(kind: str, value: str) -> str:
    """Canonical input for future tombstone writers and for ingestion checks."""
    return f"crm-p2:{kind}:{value}"


def tombstone_hmac(key: bytes, kind: str, value: str) -> str:
    if not key:
        raise IngestError("tombstone key is missing")
    category = "message" if kind == "message" else "identity"
    if category == "identity":
        if "@" in value:
            value = value.strip().lower()
        else:
            value = lookup_phone_e164(value) or value.strip()
        value = ("email:" if "@" in value else "phone:") + value
    return hmac.new(
        key, tombstone_key_material(category, value).encode("utf-8"), hashlib.sha256
    ).hexdigest()


def load_tombstone_key(db: Any, environ=None) -> Optional[bytes]:
    env = os.environ if environ is None else environ
    path = str(env.get("CRM_TOMBSTONE_KEY_FILE", "")).strip()
    has_rows = db.conn.execute("SELECT 1 FROM tombstone LIMIT 1").fetchone() is not None
    if not path:
        if has_rows:
            raise IngestError("tombstone key is missing")
        return None
    try:
        p = Path(path).expanduser()
        mode = p.stat().st_mode
        if not stat.S_ISREG(mode) or mode & 0o077:
            raise IngestError("tombstone key file must be private")
        key = p.read_bytes().strip()
    except OSError:
        raise IngestError("tombstone key file is unreadable") from None
    if len(key) < 32:
        raise IngestError("tombstone key must contain at least 32 bytes")
    return key


def _aliases(provider: str, channel: str, mid: str) -> list[str]:
    if provider == "bland" and channel == "call":
        base = mid[5:] if mid.startswith("call:") else mid
        return [base, "call:" + base]
    if provider == "smsgate":
        base = mid[len("smsgate:"):] if mid.startswith("smsgate:") else mid
        if mid.startswith("relay:"):
            return [mid]
        return ["smsgate:" + base]
    if provider == "bland" and channel == "sms":
        base = mid[len("bland-sms:"):] if mid.startswith("bland-sms:") else mid
        return ["bland-sms:" + base]
    raise IngestError("unsupported provider")


def normalize_outbox(record: Any) -> dict:
    if not isinstance(record, dict):
        raise IngestError("invalid record")
    if record.get("schema") not in (None, "", "panamerica.crm.interaction.v1"):
        raise IngestError("unsupported schema")
    provider = _text(record.get("provider")).lower()
    channel = _text(record.get("channel")).lower()
    if channel in ("text", "rcs"):
        channel = "sms"
    if (provider, channel) not in {("bland", "call"), ("bland", "sms"), ("smsgate", "sms")}:
        raise IngestError("unsupported provider or channel")
    meta = _dict(record.get("metadata"))
    if meta.get("qa") is True:
        raise Skip("qa")
    mid = _text(record.get("provider_msg_id"))
    if not mid or len(mid) > 256:
        raise IngestError("missing or invalid message id")
    aliases = _aliases(provider, channel, mid)
    direction = _direction(record.get("direction"))
    at = _time(record.get("occurred_at"))
    if at < BACKFILL_START:
        raise Skip("before_backfill")
    hint = _dict(record.get("party_hint"))
    party_address = record.get("from_addr") if direction == "in" else record.get("to_addr")
    if _is_short_code(party_address):
        raise Skip("short_code")
    phone = _phone(party_address)
    hinted = _phone(hint.get("phone"))
    if phone and hinted and phone != hinted:
        raise IngestError("conflicting contact numbers")
    if not phone:
        if isinstance(party_address, (list, dict)) or (
            isinstance(party_address, str) and ("," in party_address or ";" in party_address)
        ):
            raise IngestError("multiple recipients")
        phone = hinted
    if not phone and channel != "call":
        raise IngestError("missing contact number")

    purpose = scrub(meta.get("purpose") or record.get("purpose") or "")
    if not purpose and direction == "out":
        purpose = "not recorded"
    duration = record.get("duration_s", meta.get("duration_s"))
    if duration is not None and duration != "":
        try:
            number = float(duration)
            if not math.isfinite(number) or number < 0:
                raise ValueError
            duration = int(round(number))
        except (TypeError, ValueError):
            raise IngestError("invalid duration") from None
    else:
        duration = None

    followup = _dict(record.get("followup"))
    follow = None
    if followup and _text(followup.get("title")):
        due = _text(followup.get("due_at"))
        if due:
            due = _iso(_time(due))
        follow = {
            "title": scrub(followup["title"]),
            "due_at": due,
            "assignee_seat": _text(followup.get("assignee_seat")) or "grok",
        }

    ptype = _text(hint.get("type"))
    tags = hint.get("tags") if isinstance(hint.get("tags"), list) else []
    return {
        "provider": provider,
        "channel": channel,
        "direction": direction,
        "id": aliases[0],
        "aliases": aliases,
        "phone": phone,
        "from_addr": phone if direction == "in" else (_address(record.get("from_addr")) or (
            LINE_904 if provider == "smsgate" else ""
        )),
        "to_addr": phone if direction == "out" else (_address(record.get("to_addr")) or (
            LINE_904 if provider == "smsgate" else ""
        )),
        "summary": scrub(record.get("summary") or ""),
        "purpose": purpose,
        "placed_by": scrub(meta.get("placed_by") or record.get("placed_by") or "", 64),
        "duration_s": duration,
        "outcome": scrub(record.get("outcome") or "", 64),
        "error_code": scrub(record.get("error_code") or "", 64),
        "occurred_at": _iso(at),
        "name": scrub(hint.get("display_name") or "", 80),
        "type": ptype if ptype in PARTY_TYPES else "other",
        "tags": [scrub(t, 80) for t in tags if isinstance(t, str) and t.strip()][:10],
        "thread_id": _text(record.get("thread_id"))[:256],
        "followup": follow,
        "stop": direction == "in" and (
            meta.get("stop") is True or is_stop_text(record.get("summary") or "")
        ),
    }


def _first_exchange(payload: dict) -> str:
    transcripts = payload.get("transcripts")
    if not isinstance(transcripts, list):
        return ""
    for turn in transcripts:
        if isinstance(turn, dict) and turn.get("user") == "user" and turn.get("text"):
            return scrub(turn["text"])
    return ""


def bland_call(payload: Any) -> dict:
    if not isinstance(payload, dict):
        raise IngestError("invalid call")
    cid = _text(payload.get("call_id") or payload.get("c_id") or payload.get("id"))
    inbound = payload.get("inbound")
    if inbound is True or str(inbound).lower() == "true":
        direction = "in"
    elif inbound is False or str(inbound).lower() == "false":
        direction = "out"
    elif payload.get("direction"):
        direction = _direction(payload.get("direction"))
    else:
        direction = "in" if _address(payload.get("to")) in OUR_LINES and _phone(payload.get("from")) else "out"

    frm = _address(payload.get("from"))
    to = _address(payload.get("to"))
    # Bland accounts can contain calls on unrelated numbers. Match the relay,
    # which records only Panamerica's two lines.
    if frm not in OUR_LINES and to not in OUR_LINES:
        raise Skip("other_line")

    status = _text(payload.get("status")).lower()
    queue = _text(payload.get("queue_status")).lower()
    error = _text(payload.get("error_message"))
    combined = " ".join((status, queue, error)).lower()
    answered = _text(payload.get("answered_by")).lower()
    if "concurren" in combined or "busy" in combined:
        outcome = "concurrency-rejected"
    elif "voicemail" in answered or "voice_mail" in answered or status == "voicemail":
        outcome = "voicemail"
    elif status in ("queued", "ringing", "in-progress", "in_progress", "started", "pending"):
        raise Skip("pending")
    elif payload.get("completed") is False and not error and status not in (
        "failed", "error", "no-answer", "no_answer", "canceled", "cancelled", "completed"
    ):
        raise Skip("pending")
    elif error:
        outcome = "agent-error"
    elif status in ("no-answer", "no_answer", "failed", "error", "canceled", "cancelled"):
        outcome = "no-answer" if "answer" in status else status.replace("_", "-")
    elif payload.get("completed") is True or status == "completed" or queue == "complete":
        outcome = "completed"
    else:
        outcome = status or "unknown"

    duration = None
    if payload.get("call_length") is not None:
        try:
            duration = float(payload["call_length"]) * 60
        except (TypeError, ValueError):
            raise IngestError("invalid duration") from None
    meta = _dict(payload.get("metadata"))
    return {
        "channel": "call",
        "provider": "bland",
        "provider_msg_id": cid,
        "direction": direction,
        "from_addr": frm or _text(payload.get("from")),
        "to_addr": to or _text(payload.get("to")),
        "summary": scrub(payload.get("summary") or _first_exchange(payload)),
        "outcome": outcome,
        "error_code": "provider_error" if error else "",
        "occurred_at": payload.get("created_at") or payload.get("start_time") or payload.get("occurred_at"),
        "duration_s": duration,
        "metadata": meta,
        "party_hint": {"phone": phone_for_call(payload, direction)},
    }


def phone_for_call(payload: dict, direction: str) -> Optional[str]:
    keys = ("from", "phone", "phone_number") if direction == "in" else ("to", "phone_number", "phone")
    for key in keys:
        number = _phone(payload.get(key))
        if number:
            return number
    return None


def bland_sms(payload: Any, conversation: Optional[dict] = None) -> dict:
    if not isinstance(payload, dict):
        raise IngestError("invalid SMS")
    convo = _dict(conversation)
    sender = _text(payload.get("sender")).upper()
    if sender == "USER":
        direction = "in"
    elif sender in ("AGENT", "HUMAN", "ASSISTANT"):
        direction = "out"
    elif payload.get("inbound") is True:
        direction = "in"
    elif payload.get("inbound") is False:
        direction = "out"
    elif payload.get("direction"):
        direction = _direction(payload["direction"])
    elif _address(payload.get("from")) == _address(convo.get("user_number")) and convo.get("user_number"):
        direction = "in"
    elif _address(payload.get("from")) in OUR_LINES:
        direction = "out"
    else:
        raise IngestError("invalid direction")

    user = convo.get("user_number") or payload.get("user_number")
    agent = convo.get("agent_number") or payload.get("agent_number")
    frm = user if direction == "in" and user else (agent if direction == "out" and agent else payload.get("from"))
    to = agent if direction == "in" and agent else (user if direction == "out" and user else payload.get("to"))
    own = to if direction == "in" else frm
    if _address(own) not in OUR_LINES:
        raise Skip("other_line")
    text = payload.get("message") or payload.get("content") or payload.get("summary") or ""
    meta = dict(_dict(payload.get("metadata")))
    meta["stop"] = direction == "in" and is_stop_text(_text(text))
    return {
        "provider": "bland",
        "channel": "sms",
        "provider_msg_id": _text(payload.get("id") or payload.get("message_id")),
        "direction": direction,
        "from_addr": frm,
        "to_addr": to,
        "summary": scrub(text),
        "outcome": _text(payload.get("status")).lower() or ("received" if direction == "in" else "sent"),
        "occurred_at": payload.get("created_at") or payload.get("occurred_at") or payload.get("timestamp"),
        "thread_id": _text(convo.get("id") or payload.get("conversation_id")),
        "metadata": meta,
    }


def smsgate(payload: Any) -> dict:
    """Normalize an SMSGate webhook, local inbox entry, or cloud message."""
    if not isinstance(payload, dict):
        raise IngestError("invalid SMSGate message")
    event = _text(payload.get("event"))
    p = _dict(payload.get("payload")) if event else payload
    if event:
        if event == "sms:received":
            direction = "in"
        elif event in ("sms:sent", "sms:delivered", "sms:failed"):
            direction = "out"
        else:
            raise Skip("unsupported")
        mid = _text(p.get("messageId") or payload.get("id"))
        occurred = p.get("receivedAt") or p.get("sentAt") or p.get("deliveredAt") or p.get("failedAt") or payload.get("webhookReceivedAt")
        outcome = {"sms:received": "received", "sms:sent": "sent", "sms:delivered": "delivered", "sms:failed": "failed"}[event]
    elif "sender" in p:
        direction = "in"
        mid = _text(p.get("id"))
        occurred = p.get("createdAt")
        outcome = "received"
    else:
        direction = "out"
        mid = _text(p.get("id"))
        states = _dict(p.get("states"))
        occurred = states.get("Pending") or states.get("Sent") or p.get("createdAt") or states.get("Delivered") or states.get("Failed")
        state = _text(p.get("state")).lower()
        outcome = state if state in ("sent", "delivered", "failed") else "sent"

    if direction == "in":
        frm = p.get("sender") or p.get("phoneNumber")
        to = p.get("recipient") or LINE_904
        # SMSGate may report a recipient in local form; a different full number
        # identifies another line.
        if _address(to) and _address(to) != LINE_904:
            raise Skip("other_line")
        to = LINE_904
    else:
        frm = LINE_904
        recipients = p.get("recipients")
        if isinstance(recipients, list):
            phones = [r.get("phoneNumber") for r in recipients if isinstance(r, dict)]
            if len(phones) != 1:
                raise IngestError("unsupported recipient count")
            to = phones[0]
        else:
            to = p.get("recipient") or p.get("phoneNumber")

    text = p.get("message") or p.get("contentPreview") or _dict(p.get("textMessage")).get("text") or ""
    return {
        "provider": "smsgate",
        "channel": "sms",
        "provider_msg_id": ("smsgate:" + mid) if mid else "",
        "direction": direction,
        "from_addr": frm,
        "to_addr": to,
        "summary": scrub(text),
        "outcome": outcome,
        "error_code": scrub(p.get("reason") or "", 64) if outcome == "failed" else "",
        "occurred_at": occurred,
        "metadata": {"stop": direction == "in" and is_stop_text(_text(text))},
    }


class Ingestor:
    def __init__(self, db: Any, key: Optional[bytes] = None, environ=None):
        self.db = db
        self.key = key
        self.environ = environ

    def _blocked(self, item: dict, existing: Any) -> bool:
        conn = self.db.conn
        rows = conn.execute("SELECT kind, hmac FROM tombstone").fetchall()
        if not rows:
            return False
        if not self.key:
            raise IngestError("tombstone key is missing")
        marks = {(r["kind"], r["hmac"]) for r in rows}
        if any(("message", tombstone_hmac(self.key, "message", mid)) in marks for mid in item["aliases"]):
            return True
        identities = set()
        if item["phone"]:
            identities.add(item["phone"])
        if existing is not None:
            for r in conn.execute(
                "SELECT value_norm FROM identity WHERE party_id=? AND kind IN ('phone','email')",
                (existing["party_id"],),
            ):
                identities.add(r["value_norm"])
        for identity in identities:
            digest = tombstone_hmac(self.key, "identity", identity)
            if any((kind, digest) in marks for kind in ("identity", "opt_out", "do_not_contact")):
                return True
        return False

    def _find_party(self, phone: str) -> Any:
        conn = self.db.conn
        row = conn.execute(
            """SELECT p.* FROM identity i JOIN party p ON p.id=i.party_id
               WHERE i.kind='phone' AND i.value_norm=?""",
            (phone,),
        ).fetchone()
        if row is not None:
            return row
        matches = []
        for r in conn.execute(
            """SELECT p.*, i.value_norm AS legacy_phone FROM identity i
               JOIN party p ON p.id=i.party_id WHERE i.kind='phone'"""
        ):
            if lookup_phone_e164(r["legacy_phone"]) == phone:
                matches.append(r)
        if len({r["id"] for r in matches}) > 1:
            raise IngestError("ambiguous contact")
        return matches[0] if matches else None

    def ingest(self, record: Any) -> str:
        if not enabled(self.environ):
            return "disabled"
        item = normalize_outbox(record)
        db = self.db
        conn = db.conn
        with db._tx(export=False):
            placeholders = ",".join("?" for _ in item["aliases"])
            found = conn.execute(
                f"SELECT * FROM interaction WHERE provider_msg_id IN ({placeholders})",
                item["aliases"],
            ).fetchall()
            if len(found) > 1:
                raise IngestError("conflicting message id")
            existing = found[0] if found else None
            if self._blocked(item, existing):
                return "blocked"
            from workflows.crm import followups

            enforce_purpose = followups.enabled(self.environ)
            if enforce_purpose and item["direction"] == "out":
                item["purpose"], _ = followups.resolve_purpose(
                    {"direction": "out", "purpose": item["purpose"]}, automatic=True
                )
            party = self._find_party(item["phone"]) if item["phone"] else None

            if existing is not None:
                if existing["provider"] != item["provider"] or existing["channel"] != item["channel"]:
                    raise IngestError("conflicting message id")
                if existing["direction"] not in (
                    ("in", "inbound") if item["direction"] == "in" else ("out", "outbound")
                ):
                    raise IngestError("conflicting message id")
                if item["phone"] and (party is None or party["id"] != existing["party_id"]):
                    raise IngestError("conflicting message id")
                changes = self._changes(existing, item)
                if not changes:
                    return "duplicate"
                assignments = ",".join(f"{name}=?" for name in changes)
                conn.execute(
                    f"UPDATE interaction SET {assignments} WHERE id=?",
                    (*changes.values(), existing["id"]),
                )
                db._audit(ACTOR, "interaction", existing["id"], "update", None,
                          {"fields": sorted(changes)}, "")
                return "updated"

            now = utc_now()
            if party is not None and party["archived"]:
                return "archived"
            if party is None:
                pid = ulid()
                conn.execute(
                    """INSERT INTO party(id,type,display_name,status,source,created_at,created_by,updated_at,updated_by)
                       VALUES (?,?,?,?,?,?,?,?,?)""",
                    (pid, item["type"], item["name"], "new", item["channel"], now, "crm-ingest", now, "crm-ingest"),
                )
                if item["phone"]:
                    db._insert_identity(pid, {
                        "kind": "phone", "value_norm": item["phone"], "value_raw": item["phone"]
                    })
                for tag in item["tags"]:
                    conn.execute("INSERT OR IGNORE INTO party_tag(party_id,tag) VALUES (?,?)", (pid, tag))
                db._reindex(pid)
                db._audit(ACTOR, "party", pid, "create", None, {"source": "crm-ingest"}, "")
            else:
                pid = party["id"]

            iid = ulid()
            conn.execute(
                """INSERT INTO interaction(
                     id,party_id,channel,direction,provider,provider_msg_id,from_addr,to_addr,
                     body,summary,transcript_ref,outcome,error_code,occurred_at,logged_by,
                     purpose,placed_by,duration_s,thread_id
                   ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    iid, pid, item["channel"], item["direction"], item["provider"], item["id"],
                    item["from_addr"], item["to_addr"], "", item["summary"], "",
                    item["outcome"], item["error_code"], item["occurred_at"], "crm-ingest",
                    item["purpose"], item["placed_by"], item["duration_s"], item["thread_id"],
                ),
            )
            db._audit(ACTOR, "interaction", iid, "create", None, {"source": "crm-ingest"}, "")
            follow = item["followup"]
            if follow and enforce_purpose and followups.eligibility(
                db, pid, [item["phone"]] if item["phone"] else [], self.environ
            )["blocked"]:
                follow = None
            if follow:
                tid = ulid()
                conn.execute(
                    """INSERT INTO task(id,party_id,title,due_at,status,assignee_seat,created_by,created_at,interaction_id)
                       VALUES (?,?,?,?, 'open', ?, 'crm-ingest', ?, ?)""",
                    (tid, pid, follow["title"], follow["due_at"], follow["assignee_seat"], now, iid),
                )
                db._audit(ACTOR, "task", tid, "create", None, {"source": "crm-ingest"}, "")
            if item["stop"] and item["phone"]:
                key = phone_key(item["phone"]) or item["phone"]
                conn.execute(
                    "INSERT OR IGNORE INTO suppression(key_norm,reason,at,by_seat) VALUES (?,'opt-out',?,'crm-ingest')",
                    (key, now),
                )
            return "created"

    @staticmethod
    def _changes(existing: Any, item: dict) -> dict:
        changes: dict[str, Any] = {}
        old = existing["outcome"] or ""
        new = item["outcome"]
        if item["channel"] == "sms" and item["direction"] == "out":
            if old != "delivered":
                if new == "delivered" or (new == "failed" and old != "failed") or not old:
                    if new != old:
                        changes["outcome"] = new
                        changes["error_code"] = item["error_code"]
        elif new and (not old or old in ("unknown", "queued", "pending", "in-progress")):
            if new != old:
                changes["outcome"] = new
        for field in ("summary", "placed_by", "thread_id"):
            if not existing[field] and item[field]:
                changes[field] = item[field]
        if (existing["purpose"] or "") in ("", "not recorded") and item["purpose"] not in ("", "not recorded"):
            changes["purpose"] = item["purpose"]
        if existing["duration_s"] is None and item["duration_s"] is not None:
            changes["duration_s"] = item["duration_s"]
        return changes

    def apply(self, counts: Counter, errors: list, record: Any, convert=None, location: str = "") -> None:
        try:
            normalized = convert(record) if convert else record
            counts[self.ingest(normalized)] += 1
        except Skip as exc:
            counts[exc.reason] += 1
        except IngestError as exc:
            if "tombstone key" in str(exc):
                raise
            counts["invalid"] += 1
            if len(errors) < 100:
                errors.append({"location": location, "error": str(exc)})

    def drain(self, path: Path) -> dict:
        if not enabled(self.environ):
            return {"disabled": True}
        counts: Counter = Counter()
        errors: list = []
        path = Path(path).expanduser()
        with path.open("rb") as stream:
            for number, line in enumerate(stream, 1):
                if not enabled(self.environ):
                    return {"disabled": True, "counts": dict(counts), "errors": errors}
                if not line.strip():
                    counts["blank"] += 1
                    continue
                try:
                    record = json.loads(line.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    if not line.endswith(b"\n"):
                        counts["partial"] += 1
                    else:
                        counts["invalid"] += 1
                        if len(errors) < 100:
                            errors.append({"location": f"line {number}", "error": "invalid json"})
                    continue
                counts["records"] += 1
                self.apply(counts, errors, record, location=f"line {number}")
        return {"counts": dict(counts), "errors": errors}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class ReadClient:
    """GET-only provider client. Redirects are refused to protect credentials."""

    def __init__(self, base: str, authorization: str, opener=None, sleep=time.sleep, interval: float = 1.0):
        parsed = urllib.parse.urlparse(base)
        local = parsed.hostname in ("127.0.0.1", "localhost", "::1")
        if parsed.scheme != "https" and not (parsed.scheme == "http" and local):
            raise IngestError("provider URL must use HTTPS or loopback HTTP")
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise IngestError("invalid provider URL")
        self.base = base.rstrip("/")
        self.authorization = authorization
        self.opener = opener or urllib.request.build_opener(
            urllib.request.ProxyHandler({}), _NoRedirect()
        )
        self.sleep = sleep
        self.interval = interval
        self.requests = 0

    def get(self, path: str, params=None):
        if not path.startswith("/") or path.startswith("//") or ".." in path.split("/"):
            raise IngestError("invalid provider path")
        if self.requests and self.interval:
            self.sleep(self.interval)
        self.requests += 1
        query = urllib.parse.urlencode({k: v for k, v in (params or {}).items() if v is not None})
        req = urllib.request.Request(
            self.base + path + ("?" + query if query else ""),
            headers={"Authorization": self.authorization, "Accept": "application/json"},
            method="GET",
        )
        try:
            with self.opener.open(req, timeout=10) as response:
                raw = response.read(10 * 1024 * 1024 + 1)
                status = response.status
        except urllib.error.HTTPError as exc:
            return exc.code, {}
        if len(raw) > 10 * 1024 * 1024:
            raise IngestError("provider response too large")
        return status, json.loads(raw.decode("utf-8")) if raw else {}


class _PollStop(Exception):
    pass


class _SourceError(Exception):
    pass


def _list(body: Any, key: str) -> list:
    if isinstance(body, list):
        return body
    if isinstance(body, dict):
        if isinstance(body.get(key), list):
            return body[key]
        if isinstance(body.get("data"), list):
            return body["data"]
    raise _SourceError("unexpected response")


class Poller:
    def __init__(self, ingestor: Ingestor, bland=None, smsgate_cloud=None, smsgate_inbox=None):
        self.ingestor = ingestor
        self.bland = bland
        self.smsgate_cloud = smsgate_cloud
        self.smsgate_inbox = smsgate_inbox

    def run(self, now: Optional[datetime] = None) -> dict:
        ing = self.ingestor
        if not enabled(ing.environ):
            return {"disabled": True}
        now = now or datetime.now(timezone.utc)
        db = ing.db
        retry = db._meta("crm_p2_poll_retry_after")
        if retry and _time(retry) > now:
            return {"counts": {}, "errors": [], "rate_limited": True}

        counts: Counter = Counter()
        errors: list = []

        def get(client, path, params=None):
            if not enabled(ing.environ):
                raise _PollStop("disabled")
            try:
                status, body = client.get(path, params)
            except Exception as exc:
                raise _SourceError(type(exc).__name__) from None
            if status == 429:
                until = _iso(now + timedelta(minutes=5))
                with db._tx(export=False):
                    db._meta_set("crm_p2_poll_retry_after", until)
                raise _PollStop("rate_limited")
            if status != 200:
                raise _SourceError(f"HTTP {int(status)}")
            return body

        def source(name, client, initial, fn):
            if client is None:
                return
            previous = db._meta("crm_p2_poll_" + name)
            start = BACKFILL_START
            if previous:
                # Overlap catches calls that finish after they were first listed.
                start = max(BACKFILL_START, _time(previous) - timedelta(days=2))
            invalid_before = counts["invalid"]
            pending_before = counts["pending"]
            try:
                fn(start)
            except _SourceError as exc:
                errors.append({"source": name, "error": str(exc)})
                return
            if counts["invalid"] == invalid_before and counts["pending"] == pending_before:
                with db._tx(export=False):
                    db._meta_set("crm_p2_poll_" + name, _iso(now))

        def pages(client, path, key, params, start_name="from", end_name=None):
            seen_pages = set()
            for page in range(MAX_PAGES):
                offset = page * PAGE_SIZE
                query = dict(params)
                query[start_name] = offset
                query["limit"] = PAGE_SIZE
                if end_name:
                    query[end_name] = offset + PAGE_SIZE
                body = get(client, path, query)
                items = _list(body, key)
                if items:
                    fingerprint = hashlib.sha256(
                        json.dumps(items, sort_keys=True, default=str).encode("utf-8")
                    ).hexdigest()
                    if fingerprint in seen_pages:
                        raise _SourceError("pagination did not advance")
                    seen_pages.add(fingerprint)
                yield from items
                if len(items) < PAGE_SIZE:
                    return
            raise _SourceError("page limit reached")

        def calls(start):
            for n, call in enumerate(pages(
                self.bland, "/v1/calls", "calls",
                {"start_date": start.isoformat(), "ascending": "true"},
                start_name="from", end_name="to",
            )):
                ing.apply(counts, errors, call, bland_call, f"bland calls {n + 1}")

        def conversations(start):
            # The conversation list may include older conversations with new
            # messages; filter individual messages by timestamp during ingest.
            for n, convo in enumerate(pages(self.bland, "/v1/sms/conversations", "conversations", {})):
                if not isinstance(convo, dict):
                    counts["invalid"] += 1
                    continue
                messages = convo.get("messages")
                if not isinstance(messages, list):
                    cid = str(convo.get("id") or "")
                    if not cid:
                        counts["invalid"] += 1
                        continue
                    detail = get(
                        self.bland,
                        "/v1/sms/conversations/" + urllib.parse.quote(cid, safe=""),
                    )
                    data = _dict(_dict(detail).get("data")) or _dict(detail)
                    messages = data.get("messages")
                    if not isinstance(messages, list):
                        raise _SourceError("unexpected conversation response")
                    convo = {**convo, **{k: v for k, v in data.items() if k != "messages"}}
                for m, message in enumerate(messages):
                    ing.apply(
                        counts, errors, message,
                        lambda value, c=convo: bland_sms(value, c),
                        f"bland conversation {n + 1} message {m + 1}",
                    )

        def gateway(client, path, params):
            def run(start):
                query = dict(params)
                for n, message in enumerate(pages(client, path, "messages", query, start_name="offset")):
                    ing.apply(counts, errors, message, smsgate, f"smsgate {path} {n + 1}")
            return run

        limited = False
        try:
            source("bland_calls", self.bland, BACKFILL_START, calls)
            source("bland_sms", self.bland, BACKFILL_START, conversations)
            source("smsgate_out", self.smsgate_cloud, BACKFILL_START,
                   gateway(self.smsgate_cloud, "/messages", {}))
            source("smsgate_in", self.smsgate_inbox, BACKFILL_START,
                   gateway(self.smsgate_inbox, "/inbox",
                           {"type": "SMS", "from": BACKFILL_START.isoformat()}))
        except _PollStop as exc:
            if str(exc) == "disabled":
                return {"disabled": True, "counts": dict(counts), "errors": errors}
            limited = True
        return {"counts": dict(counts), "errors": errors, "rate_limited": limited}


def _clients(env) -> tuple:
    bland = cloud = inbox = None
    if env.get("CRM_BLAND_API_KEY"):
        bland = ReadClient(env.get("CRM_BLAND_API_BASE") or "https://api.bland.ai",
                           env["CRM_BLAND_API_KEY"])
    user, password = env.get("CRM_SMSGATE_USER"), env.get("CRM_SMSGATE_PASS")
    if user and password:
        auth = "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()
        cloud = ReadClient(
            env.get("CRM_SMSGATE_URL") or "https://api.sms-gate.app/3rdparty/v1", auth
        )
        inbox = cloud
        if env.get("CRM_SMSGATE_INBOX_URL"):
            inbox = ReadClient(env["CRM_SMSGATE_INBOX_URL"], auth)
    return bland, cloud, inbox


def main(argv=None, environ=None) -> int:
    parser = argparse.ArgumentParser(description="Read-only provider polling and outbox ingestion for CRM")
    parser.add_argument("--db", default=str(default_db_path()))
    parser.add_argument("--outbox", default=str(Path.home() / ".local/state/bland-relay/crm_outbox.jsonl"))
    parser.add_argument("--loop", action="store_true", help="repeat every 60 seconds until disabled")
    parser.add_argument("--outbox-only", action="store_true")
    args = parser.parse_args(argv)
    env = os.environ if environ is None else environ
    if not enabled(env):
        print(json.dumps({"disabled": True}))
        return 0

    from workflows.crm.core import CrmDB

    path = Path(args.db).expanduser()
    if not path.is_file():
        print(json.dumps({"error": "CRM database does not exist"}))
        return 1
    db = None
    import fcntl
    lock = None
    try:
        lock_path = Path(str(path) + ".ingest.lock")
        lock = os.fdopen(os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600), "w")
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(json.dumps({"error": "another ingestion run is active"}))
            return 1
        db = CrmDB(path)
        result_code = 0
        while enabled(env):
            key = load_tombstone_key(db, env)
            ing = Ingestor(db, key=key, environ=env)
            result: dict[str, Any] = {"outbox": ing.drain(Path(args.outbox))}
            if not args.outbox_only and enabled(env):
                result["poll"] = Poller(ing, *_clients(env)).run()
            print(json.dumps(result, sort_keys=True), flush=True)
            failed = any(
                section.get("errors") or section.get("rate_limited")
                for section in result.values() if isinstance(section, dict)
            )
            result_code = 1 if failed else 0
            if not args.loop:
                break
            time.sleep(POLL_SECONDS)
        return result_code
    except (IngestError, CrmError, OSError) as exc:
        message = str(exc) if isinstance(exc, IngestError) else type(exc).__name__
        print(json.dumps({"error": message}))
        return 1
    finally:
        if db is not None:
            db.close()
        if lock is not None:
            lock.close()


if __name__ == "__main__":
    raise SystemExit(main())
