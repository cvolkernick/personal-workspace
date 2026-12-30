"""CRM P2 PR 6: outbound purpose enforcement and follow-ups. Records only."""

from __future__ import annotations

import json
import os
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

from workflows.crm.auth import RESTRICTED_SEATS, CrmError, require
from workflows.crm.normalize import lookup_phone_e164, phone_key
from workflows.crm.pii import scrub

FLAG = "CRM_P2_FOLLOWUPS"
# Fixed vocabulary approved for CRM P2.
PURPOSES = (
    "first_contact",
    "sales_outreach",
    "follow_up",
    "reply",
    "rental",
    "storage",
    "vendor",
    "appointment",
    "support",
    "owner_management",  # Owner prospects and managed-car owners
    "billing",  # Tolls, invoices, deposits, payouts
    "other",
)
ASSIGNEES = ("chris", "grok", "alexandra", "buzz", "roadside-pipeline")
INBOUND = frozenset({"in", "inbound", "received"})
OUTBOUND = frozenset({"out", "outbound", "sent"})
BLOCKED_LABELS = frozenset({
    "opt-out", "opt_out", "optout", "opted-out", "opted_out", "do-not-contact",
    "do_not_contact", "dnc", "suppressed", "unsubscribed", "stop",
})


def enabled(environ=None) -> bool:
    env = os.environ if environ is None else environ
    return str(env.get(FLAG, "")).strip().lower() in {"1", "on", "true"}


def outbound(direction: Any) -> bool:
    return str(direction or "out").strip().lower() in OUTBOUND


def purpose_flag(value: Any) -> str:
    if value is None or (isinstance(value, str) and value.strip().lower() in ("", "not recorded")):
        return "missing_purpose"
    if not isinstance(value, str) or value.strip() not in PURPOSES:
        return "invalid_purpose"
    return ""


def resolve_purpose(payload: dict, automatic: bool = False) -> tuple[str, str]:
    direction = str(payload.get("direction") or "out").strip().lower()
    if direction not in INBOUND and direction not in OUTBOUND:
        raise CrmError(400, "invalid direction")
    meta = payload.get("metadata")
    if meta is not None and not isinstance(meta, dict):
        raise CrmError(400, "metadata must be an object")
    value = payload.get("purpose")
    nested = (meta or {}).get("purpose")
    if value not in (None, "") and nested not in (None, "") and value != nested:
        raise CrmError(400, "conflicting purpose values")
    if value in (None, ""):
        value = nested
    if direction in INBOUND:
        return (scrub(value) if isinstance(value, str) else ""), ""
    flag = purpose_flag(value)
    if not flag:
        return value.strip(), ""
    if not automatic:
        raise CrmError(
            400,
            ("purpose required" if flag == "missing_purpose" else "invalid purpose")
            + "; allowed purposes: " + ", ".join(PURPOSES),
        )
    # Preserve already-scrubbed descriptions of past automated contacts for
    # caller context, while still reporting descriptions outside the fixed list.
    if flag == "invalid_purpose" and isinstance(value, str):
        return scrub(value) or "not recorded", flag
    return "not recorded", flag


def enrichment(db: Any, row: dict, environ=None) -> dict:
    stored = db.conn.execute(
        "SELECT purpose, placed_by FROM interaction WHERE id=?", (row["id"],)
    ).fetchone()
    purpose = stored["purpose"] if stored else ""
    flags = []
    result = dict(row)
    result["purpose"] = purpose
    result["placed_by"] = stored["placed_by"] if stored else ""
    if outbound(row.get("direction")):
        flag = purpose_flag(purpose)
        if flag:
            flags.append(flag)
        addresses = [str(row.get("to") or "")]
        state = eligibility(db, row["party_id"], addresses, environ)
        result["outreach_eligible"] = state["outreach_eligible"]
        if state["blocked"]:
            flags.append("contact_suppressed")
    result["purpose_flags"] = flags
    return result


class Eligibility:
    """Load suppression and tombstone data once for a batch of contacts."""

    def __init__(self, db: Any, environ=None):
        self.db = db
        self.conn = db.conn
        self.banned = {
            str(r["key_norm"]).strip().lower()
            for r in self.conn.execute("SELECT key_norm FROM suppression")
        }
        self.marks = {
            (r["kind"], r["hmac"])
            for r in self.conn.execute(
                "SELECT kind, hmac FROM tombstone WHERE kind IN ('identity','opt_out','do_not_contact')"
            )
        }
        self.key = None
        if self.marks:
            from workflows.crm.ingest import IngestError, load_tombstone_key

            try:
                self.key = load_tombstone_key(db, environ)
            except IngestError:
                raise CrmError(503, "tombstone key is unavailable") from None
            if not self.key:
                raise CrmError(503, "tombstone key is unavailable")

    def address_blocked(self, kind: str, value: str) -> str:
        raw = str(value or "").strip().lower()
        if not raw:
            return ""
        if not kind:
            kind = "email" if "@" in raw else "phone"
        candidates = {raw, kind + ":" + raw}
        canonical = raw
        if kind == "phone":
            key = phone_key(raw)
            if key:
                digits = key.split(":", 1)[1]
                candidates.update({key, digits, "+1" + digits, "1" + digits, "phone:+1" + digits})
            canonical = lookup_phone_e164(raw) or raw
        if candidates & self.banned:
            return "suppressed"
        if self.marks and kind in ("phone", "email"):
            from workflows.crm.ingest import tombstone_hmac

            digest = tombstone_hmac(self.key, "identity", canonical)
            for mark, reason in (
                ("opt_out", "opted_out"),
                ("do_not_contact", "do_not_contact"),
                ("identity", "tombstoned"),
            ):
                if (mark, digest) in self.marks:
                    return reason
        return ""

    def check(self, party_id: str, addresses=()) -> dict:
        conn = self.conn
        party = conn.execute("SELECT * FROM party WHERE id=?", (party_id,)).fetchone()
        if party is None:
            return {"outreach_eligible": False, "blocked": True, "reasons": ["contact_unavailable"]}
        reasons: set[str] = set()
        labels = {str(party["status"] or "").strip().lower()}
        labels.update(
            str(r["tag"]).strip().lower()
            for r in conn.execute("SELECT tag FROM party_tag WHERE party_id=?", (party_id,))
        )
        labels.update(
            str(r["tag"]).strip().lower()
            for r in conn.execute(
                """SELECT t.tag FROM identity_tag t JOIN identity i ON i.id=t.identity_id
                   WHERE i.party_id=?""",
                (party_id,),
            )
        )
        try:
            ext = json.loads(party["ext_json"] or "{}")
        except ValueError:
            ext = {}
        if isinstance(ext, dict):
            for doc in (ext, ext.get("roadside_lead")):
                if isinstance(doc, dict):
                    if any(doc.get(k) is True for k in ("opt_out", "opted_out", "do_not_contact", "suppressed")):
                        reasons.add("opted_out")
                    labels.add(str(doc.get("state") or "").strip().lower())
        if labels & BLOCKED_LABELS:
            reasons.add("opted_out")
        if party_id.lower() in self.banned or ("party:" + party_id.lower()) in self.banned:
            reasons.add("suppressed")
        for ident in conn.execute(
            "SELECT kind, value_norm, value_raw FROM identity WHERE party_id=?", (party_id,)
        ):
            for value in {ident["value_norm"], ident["value_raw"]}:
                if value:
                    reason = self.address_blocked(ident["kind"], value)
                    if reason:
                        reasons.add(reason)
        for address in addresses:
            reason = self.address_blocked("", address)
            if reason:
                reasons.add(reason)
        blocked = bool(reasons)
        if party["archived"]:
            reasons.add("archived")
            blocked = True
        in_view = conn.execute(
            "SELECT 1 FROM outreach_eligible WHERE id=?", (party_id,)
        ).fetchone() is not None
        if not in_view and not blocked:
            reasons.add("not_in_outreach_eligible")
        return {
            "outreach_eligible": bool(in_view and not blocked),
            "blocked": blocked,
            "reasons": sorted(reasons),
        }


def eligibility(db: Any, party_id: str, addresses=(), environ=None) -> dict:
    return Eligibility(db, environ).check(party_id, addresses)


def require_contactable(db: Any, party_id: str) -> None:
    if not party_id:
        return
    if eligibility(db, party_id)["blocked"]:
        raise CrmError(409, "contact is opted out, suppressed, or unavailable")


def _text(payload: dict, name: str) -> str:
    value = payload.get(name)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise CrmError(400, name + " must be a string")
    return value.strip()


def _assignee(value: str) -> str:
    if value not in ASSIGNEES:
        raise CrmError(400, "invalid assignee_seat")
    return value


def _due(value: str) -> str:
    if not value:
        return ""
    today = datetime.now(timezone.utc).date()
    if value == "today":
        return today.isoformat()
    if value == "tomorrow":
        return (today + timedelta(days=1)).isoformat()
    try:
        if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            return date.fromisoformat(value).isoformat()
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError
        return parsed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        raise CrmError(400, "due_at must be a date or a timestamp with a timezone") from None


def _allow(actor: Any, scope: str) -> None:
    require(actor, scope)
    if actor.seat in RESTRICTED_SEATS:
        raise CrmError(403, "forbidden")


def _recheck(db: Any, actor: Any, scope: str) -> None:
    _allow(actor, scope)
    if actor.cred_id == "in-process":
        return
    row = db.conn.execute(
        "SELECT seat, scopes, revoked FROM credential WHERE id=?", (actor.cred_id,)
    ).fetchone()
    if row is None or row["revoked"] or row["seat"] != actor.seat:
        raise CrmError(401, "unauthorized")
    from workflows.crm.auth import Actor

    try:
        scopes = json.loads(row["scopes"])
    except ValueError:
        scopes = []
    if not isinstance(scopes, list):
        raise CrmError(403, "forbidden")
    _allow(Actor(actor.seat, actor.cred_id, frozenset(str(s) for s in scopes)), scope)


def _doc(db: Any, task_id: str, checker: Optional[Eligibility] = None) -> dict:
    row = db.conn.execute("SELECT * FROM task WHERE id=?", (task_id,)).fetchone()
    if row is None:
        raise CrmError(404, "not found")
    doc = db._task_doc(task_id)
    doc["title"] = scrub(doc["title"])
    doc["interaction_id"] = row["interaction_id"] or ""
    state = (checker or Eligibility(db)).check(row["party_id"] or "")
    doc["outreach_eligible"] = state["outreach_eligible"]
    doc["outreach_blocked"] = state["blocked"]
    doc["outreach_reasons"] = state["reasons"]
    return doc


def _contact(db: Any, party_id: str) -> Any:
    party = db._party_row(party_id) if party_id else None
    if party is None:
        raise CrmError(404, "not found")
    return party


def create(db: Any, actor: Any, payload: dict, contact_id: str = "") -> dict:
    _allow(actor, "write:task")
    unknown = set(payload) - {"party_id", "interaction_id", "title", "due_at", "assignee_seat"}
    if unknown:
        raise CrmError(400, "unsupported follow-up fields")
    party_id = _text(payload, "party_id")
    interaction_id = _text(payload, "interaction_id")
    if contact_id:
        if party_id and party_id != contact_id:
            raise CrmError(400, "conflicting contact ids")
        party_id = contact_id
    title = scrub(_text(payload, "title"))
    if not title:
        raise CrmError(400, "task title required")
    default_assignee = actor.seat if actor.seat in ASSIGNEES else "grok"
    assignee = _assignee(
        _text(payload, "assignee_seat") if "assignee_seat" in payload else default_assignee
    )
    due = _due(_text(payload, "due_at"))
    with db._tx():
        _recheck(db, actor, "write:task")
        if interaction_id:
            linked = db.conn.execute(
                "SELECT party_id FROM interaction WHERE id=?", (interaction_id,)
            ).fetchone()
            if linked is None:
                raise CrmError(404, "interaction not found")
            if party_id and party_id != linked["party_id"]:
                raise CrmError(400, "interaction belongs to another party")
            party_id = linked["party_id"]
        if not party_id:
            raise CrmError(400, "party_id or interaction_id required")
        _contact(db, party_id)
        require_contactable(db, party_id)
        task = db.add_task(actor, {
            "party_id": party_id,
            "interaction_id": interaction_id,
            "title": title,
            "due_at": due,
            "assignee_seat": assignee,
        })
        return _doc(db, task["id"])


def list_followups(db: Any, actor: Any, query: dict, contact_id: str = "") -> list[dict]:
    _allow(actor, "read:party")
    party_id = query.get("party_id") or ""
    if contact_id:
        _contact(db, contact_id)
        if party_id and party_id != contact_id:
            raise CrmError(400, "conflicting contact ids")
        party_id = contact_id
    status = query.get("status") or "open"
    if status not in ("open", "done", "all"):
        raise CrmError(400, "invalid status")
    assignee = query.get("assignee") or query.get("assignee_seat") or ""
    if assignee:
        _assignee(assignee)
    sql = "SELECT id FROM task WHERE 1=1"
    params: list[Any] = []
    for column, value in (
        ("party_id", party_id),
        ("status", "" if status == "all" else status),
        ("assignee_seat", assignee),
    ):
        if value:
            sql += " AND " + column + "=?"
            params.append(value)
    sql += " ORDER BY CASE WHEN due_at='' THEN 1 ELSE 0 END, due_at, created_at, id"
    checker = Eligibility(db)
    return [_doc(db, row["id"], checker) for row in db.conn.execute(sql, params).fetchall()]


def complete(db: Any, actor: Any, task_id: str, payload: dict) -> dict:
    _allow(actor, "write:task")
    if payload:
        raise CrmError(400, "completion takes an empty object")
    with db._tx():
        _recheck(db, actor, "write:task")
        row = db.conn.execute("SELECT status FROM task WHERE id=?", (task_id,)).fetchone()
        if row is None:
            raise CrmError(404, "not found")
        # Closing a task never contacts the person, so it remains possible after an opt-out.
        if row["status"] != "done":
            db.update_task(actor, task_id, {"status": "done"})
        return _doc(db, task_id)


def assign(db: Any, actor: Any, task_id: str, payload: dict) -> dict:
    _allow(actor, "write:task")
    if set(payload) != {"assignee_seat"}:
        raise CrmError(400, "assignee_seat required")
    assignee = _assignee(_text(payload, "assignee_seat"))
    with db._tx():
        _recheck(db, actor, "write:task")
        row = db.conn.execute("SELECT * FROM task WHERE id=?", (task_id,)).fetchone()
        if row is None:
            raise CrmError(404, "not found")
        require_contactable(db, row["party_id"] or "")
        if row["status"] != "open":
            raise CrmError(409, "only open follow-ups can be reassigned")
        if row["assignee_seat"] != assignee:
            db.update_task(actor, task_id, {"assignee_seat": assignee})
        return _doc(db, task_id)


def flagged(db: Any, actor: Any, query: dict) -> dict:
    _allow(actor, "read:party")
    try:
        limit = int(query.get("limit") or "100")
        offset = int(query.get("offset") or "0")
    except ValueError:
        raise CrmError(400, "invalid pagination") from None
    if not 1 <= limit <= 500 or offset < 0:
        raise CrmError(400, "invalid pagination")
    rows = db.conn.execute(
        """SELECT id, party_id, channel, direction, to_addr, purpose, occurred_at
           FROM interaction
           WHERE lower(trim(direction)) IN ('out','outbound','sent')
           ORDER BY occurred_at DESC, id"""
    )
    checker = Eligibility(db)
    cache: dict[str, dict] = {}
    results = []
    counts: dict[str, int] = {}
    total = 0
    for row in rows:
        flags = []
        flag = purpose_flag(row["purpose"])
        if flag:
            flags.append(flag)
        pid = row["party_id"]
        if pid not in cache:
            cache[pid] = checker.check(pid)
        suppressed = cache[pid]["blocked"] or bool(
            row["to_addr"] and checker.address_blocked("", row["to_addr"])
        )
        if suppressed:
            flags.append("contact_suppressed")
        if not flags:
            continue
        for f in flags:
            counts[f] = counts.get(f, 0) + 1
        if total >= offset and len(results) < limit:
            results.append({
                "id": row["id"],
                "party_id": pid,
                "channel": row["channel"],
                "occurred_at": row["occurred_at"],
                "purpose": scrub(row["purpose"]),
                "flags": flags,
            })
        total += 1
    return {"results": results, "total": total, "counts": counts}


def is_route(route: str) -> bool:
    return (
        route in ("/v1/followups", "/v1/interactions/purpose-flags")
        or route.startswith("/v1/followups/")
        or bool(re.fullmatch(r"/v1/contacts/[^/]+/followups", route))
    )


def route(db: Any, actor: Any, method: str, path: str, query: dict, payload: dict):
    if actor is None:
        raise CrmError(401, "unauthorized")
    if actor.seat in RESTRICTED_SEATS:
        raise CrmError(403, "forbidden")
    if not enabled():
        raise CrmError(404, "not found")
    if method == "DELETE":
        raise CrmError(405, "method not allowed")
    if path == "/v1/interactions/purpose-flags" and method == "GET":
        return 200, flagged(db, actor, query)
    if path == "/v1/followups":
        if method == "POST":
            return 201, create(db, actor, payload)
        if method == "GET":
            return 200, {"results": list_followups(db, actor, query)}
    contact = re.fullmatch(r"/v1/contacts/([^/]+)/followups", path)
    if contact:
        if method == "POST":
            return 201, create(db, actor, payload, contact.group(1))
        if method == "GET":
            return 200, {"results": list_followups(db, actor, query, contact.group(1))}
    action = re.fullmatch(r"/v1/followups/([^/]+)/(complete|assignee)", path)
    if action:
        if action.group(2) == "complete" and method == "POST":
            return 200, complete(db, actor, action.group(1), payload)
        if action.group(2) == "assignee" and method == "PATCH":
            return 200, assign(db, actor, action.group(1), payload)
    return 404, {"error": "not found"}
