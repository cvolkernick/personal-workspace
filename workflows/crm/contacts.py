"""Read-only GET /v1/contacts/by-phone with PII filtering (#1097)."""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from zoneinfo import ZoneInfo

from workflows.crm.auth import RESTRICTED_SEATS, Actor, CrmError, require
from workflows.crm.normalize import lookup_phone_e164
from workflows.crm.pii import scrub

ET = ZoneInfo("America/New_York")
DEFAULT_LIMIT = 5
MAX_LIMIT = 20
CALLER_WINDOW_DAYS = 180
TURO_TAGS = frozenset({"turo-guest", "turo"})
_WORD = re.compile(r"[\w]+(?:['’-][\w]+)*", re.UNICODE)


def _allowed(actor: Actor, scope: str) -> bool:
    try:
        require(actor, scope)
        return True
    except CrmError:
        return False


def _limit(raw: object) -> int:
    try:
        value = int(str(raw).strip()) if str(raw or "").strip() else DEFAULT_LIMIT
    except ValueError as exc:
        raise CrmError(400, "invalid limit") from exc
    return max(1, min(MAX_LIMIT, value))


def _parse(stamp: object) -> Optional[datetime]:
    text = str(stamp or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None


def to_et(stamp: str) -> tuple[str, str]:
    parsed = _parse(stamp)
    if parsed is None:
        return "", ""
    local = parsed.astimezone(ET)
    hour = local.strftime("%I").lstrip("0") or "12"
    text = f"{local.strftime('%a %b')} {local.day} {hour}:{local.strftime('%M %p')} ET"
    return local.isoformat(timespec="seconds"), text


def _caller_type(raw: str, tags: list[str]) -> str:
    tag_set = {tag.lower() for tag in tags}
    party = raw.lower()
    if "vendor" in tag_set or party in ("vendor", "supplier"):
        return "vendor"
    if "renter" in tag_set or "turo" in tag_set or party == "customer":
        return "renter"
    if "owner" in tag_set or "storage" in tag_set or party == "lead":
        return "owner_prospect"
    return "unknown"


def _find_party(conn: Any, phone: str) -> Any:
    query = """
        SELECT p.* FROM identity i JOIN party p ON p.id = i.party_id
        WHERE i.kind = 'phone' AND i.value_norm = ? AND p.archived = 0
    """
    row = conn.execute(query, (phone,)).fetchone()
    if row is not None:
        return row
    # Older imports may have stored a formatted number. Never rewrite it here.
    legacy = conn.execute(
        """
        SELECT p.id, i.value_norm FROM identity i JOIN party p ON p.id = i.party_id
        WHERE i.kind = 'phone' AND p.archived = 0
          AND NOT (length(i.value_norm) = 12 AND substr(i.value_norm, 1, 2) = '+1'
                   AND substr(i.value_norm, 2) NOT GLOB '*[^0-9]*')
        """
    ).fetchall()
    matches = {r["id"] for r in legacy if lookup_phone_e164(r["value_norm"]) == phone}
    if len(matches) > 1:
        raise CrmError(409, "ambiguous phone")
    if not matches:
        return None
    return conn.execute("SELECT * FROM party WHERE id = ?", (matches.pop(),)).fetchone()


def _address_key(value: object) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if "@" in text:
        return "email:" + text.lower()
    phone = lookup_phone_e164(text)
    return "phone:" + phone if phone else ""


def _other_address_parties(conn: Any, party_id: str, address: object) -> bool:
    """True when a recorded address belongs to a different contact."""
    key = _address_key(address)
    if not key:
        return False
    kind, value = key.split(":", 1)
    row = conn.execute(
        "SELECT party_id FROM identity WHERE kind = ? AND value_norm = ?",
        (kind, value),
    ).fetchone()
    return row is not None and row["party_id"] != party_id


def _mismatched(conn: Any, party_id: str, item: Any) -> bool:
    direction = str(item["direction"] or "").lower()
    if direction in ("in", "inbound"):
        return _other_address_parties(conn, party_id, item["from_addr"])
    if direction in ("out", "outbound"):
        return _other_address_parties(conn, party_id, item["to_addr"])
    return (
        _other_address_parties(conn, party_id, item["from_addr"])
        or _other_address_parties(conn, party_id, item["to_addr"])
    )


class _TextFilter:
    """Remove known details from free text, including other contacts' names."""

    def __init__(self, conn: Any, party: Any, texts: list[str]) -> None:
        self.terms: dict[str, str] = {}
        joined = "\n".join(texts).casefold()
        words = [m.group(0).casefold() for m in _WORD.finditer(joined)]
        phrases: set[str] = set()
        for start in range(len(words)):
            phrase = ""
            for end in range(start, min(len(words), start + 8)):
                phrase = words[end] if end == start else phrase + " " + words[end]
                phrases.add(phrase)

        own = self._normalize(party["display_name"])
        own_words = set(own.split())
        own_org = self._normalize(party["org_name"])

        def add(value: object, replacement: str) -> None:
            text = " ".join(str(value or "").split())
            if len(text) >= 3 and text.casefold() in joined:
                self.terms[text] = replacement

        if joined.strip():
            for other in conn.execute(
                "SELECT id, display_name, org_name, location FROM party WHERE id != ?",
                (party["id"],),
            ):
                name = self._normalize(other["display_name"])
                if name and name in phrases and name != own:
                    add(other["display_name"], "[other contact]")
                org = self._normalize(other["org_name"])
                if org and org in phrases and org != own_org:
                    add(other["org_name"], "[other contact]")
                for token in name.split():
                    if len(token) >= 3 and token in phrases and token not in own_words:
                        self.terms.setdefault(token, "[other contact]")
                add(other["location"], "[address]")
            for ident in conn.execute(
                "SELECT kind, value_norm, value_raw FROM identity WHERE party_id != ?",
                (party["id"],),
            ):
                add(ident["value_norm"], "[private]")
                add(ident["value_raw"], "[private]")
            for vehicle in conn.execute("SELECT vin, plate FROM vehicle"):
                add(vehicle["vin"], "[id]")
                add(vehicle["plate"], "[id]")
            add(party["location"], "[address]")

        # Preserve replacement markers while applying one combined substitution.
        self.pattern = None
        if self.terms:
            ordered = sorted(self.terms, key=lambda t: (-len(t), t))
            self.lookup = {term.casefold(): self.terms[term] for term in ordered}
            alternatives = "|".join(
                r"\s+".join(re.escape(part) for part in term.split()) for term in ordered
            )
            self.pattern = re.compile(r"(?<!\w)(?:" + alternatives + r")(?!\w)", re.I)

    @staticmethod
    def _normalize(value: object) -> str:
        return " ".join(m.group(0).casefold() for m in _WORD.finditer(str(value or "")))

    def clean(self, value: object, limit: int = 200) -> str:
        text = " ".join(str(value or "").split())[:4000]
        if not text:
            return ""
        if self.pattern is not None:
            text = self.pattern.sub(
                lambda m: self.lookup.get(" ".join(m.group(0).split()).casefold(), "[private]"),
                text,
            )
        return scrub(text, limit)


def contact_by_phone(
    db: Any,
    actor: Optional[Actor],
    pn: str,
    limit: object = "",
    now: Optional[datetime] = None,
) -> Optional[dict[str, Any]]:
    if actor is None:
        raise CrmError(401, "unauthorized")
    narrow = actor.seat == "caller-context"
    if narrow:
        require(actor, "read:caller-context")
    elif actor.seat in RESTRICTED_SEATS or not (
        _allowed(actor, "read:phone") or _allowed(actor, "read:party")
    ):
        raise CrmError(403, "forbidden")

    phone = lookup_phone_e164(pn)
    if not phone:
        raise CrmError(400, "invalid phone")
    count = _limit(limit)
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)

    with db._lock:
        return _read(db.conn, phone, count, narrow, current)


def _read(conn: Any, phone: str, count: int, narrow: bool, now: datetime) -> Optional[dict[str, Any]]:
    party = _find_party(conn, phone)
    if party is None:
        return None
    party_id = party["id"]
    tags = [
        r["tag"]
        for r in conn.execute("SELECT tag FROM party_tag WHERE party_id = ? ORDER BY tag", (party_id,))
    ]
    try:
        ext = json.loads(party["ext_json"] or "{}")
    except (ValueError, TypeError):
        ext = {}
    turo = (isinstance(ext, dict) and bool(ext.get("turo_booking"))) or bool(
        TURO_TAGS.intersection(t.lower() for t in tags)
    )
    if not turo:
        turo = conn.execute(
            "SELECT 1 FROM identity WHERE party_id = ? AND kind = 'turo_guest_id' LIMIT 1",
            (party_id,),
        ).fetchone() is not None

    # Bodies and transcripts are never returned. A "summary" or purpose that is
    # an exact copy of the full body is suppressed as well.
    cursor = conn.execute(
        """
        SELECT i.id, i.channel, i.direction, i.outcome, i.occurred_at,
               i.from_addr, i.to_addr,
               CASE WHEN i.body <> '' AND trim(i.summary) = trim(i.body)
                    THEN '' ELSE substr(i.summary, 1, 4000) END AS summary,
               CASE WHEN i.body <> '' AND trim(i.purpose) = trim(i.body)
                    THEN '' ELSE substr(i.purpose, 1, 4000) END AS purpose
        FROM interaction i
        WHERE i.party_id = ?
        ORDER BY julianday(i.occurred_at) DESC, i.id DESC
        """,
        (party_id,),
    )
    selected = []
    cutoff = now - timedelta(days=CALLER_WINDOW_DAYS)
    try:
        for item in cursor:
            if _mismatched(conn, party_id, item):
                continue
            if narrow:
                at = _parse(item["occurred_at"])
                if at is None or at < cutoff:
                    continue
                # The relay describes non-SMS channels as calls. Keep email out
                # of the voice context rather than misreporting it as a call.
                channel = str(item["channel"] or "").lower()
                if not (
                    channel == "call"
                    or channel in ("voice", "phone")
                    or any(part in channel for part in ("sms", "text", "rcs"))
                ):
                    continue
            selected.append(item)
            if len(selected) >= count:
                break
    finally:
        cursor.close()

    tasks = []
    task_limit = 5 if narrow else MAX_LIMIT
    for task in conn.execute(
        """
        SELECT t.id, t.title, t.due_at, t.assignee_seat, t.interaction_id
        FROM task t
        LEFT JOIN interaction i ON i.id = t.interaction_id
        WHERE t.party_id = ? AND t.status = 'open'
          AND (t.interaction_id IS NULL OR t.interaction_id = ''
               OR i.party_id = t.party_id)
        ORDER BY CASE WHEN t.due_at = '' THEN 1 ELSE 0 END, t.due_at, t.created_at
        """,
        (party_id,),
    ).fetchall():
        if task["interaction_id"]:
            linked = conn.execute(
                "SELECT direction, from_addr, to_addr FROM interaction WHERE id = ?",
                (task["interaction_id"],),
            ).fetchone()
            if linked is None or _mismatched(conn, party_id, linked):
                continue
        tasks.append(task)
        if len(tasks) >= task_limit:
            break

    texts: list[str] = []
    for item in selected:
        texts.extend([str(item["summary"] or ""), str(item["purpose"] or ""), str(item["outcome"] or "")])
    texts.extend(str(task["title"] or "") for task in tasks)
    if not narrow:
        # The selected contact's own name is intentional for internal CRM seats.
        texts.extend(tags)
    cleaner = _TextFilter(conn, party, texts)

    interactions = []
    for item in selected:
        at_iso, at_text = to_et(item["occurred_at"])
        purpose = cleaner.clean(item["purpose"])
        summary = cleaner.clean(item["summary"])
        if narrow:
            # Relay renders purpose. Older interactions may only have a summary.
            if not purpose or purpose.lower() == "not recorded":
                purpose = summary or "not recorded"
            direction = str(item["direction"] or "").lower()
            interactions.append(
                {
                    "channel": cleaner.clean(item["channel"], 32),
                    "direction": "in" if direction in ("in", "inbound") else "out",
                    "outcome": cleaner.clean(item["outcome"], 64),
                    "purpose": purpose,
                    "occurred_at": at_iso,
                }
            )
        else:
            interactions.append(
                {
                    "id": item["id"],
                    "channel": cleaner.clean(item["channel"], 32),
                    "direction": cleaner.clean(item["direction"], 32),
                    "outcome": cleaner.clean(item["outcome"], 64),
                    "purpose": purpose,
                    "summary": summary,
                    "occurred_at": at_iso,
                    "occurred_text": at_text,
                }
            )

    followups = []
    for task in tasks:
        due_iso, due_text = to_et(task["due_at"])
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(task["due_at"] or "")) and due_iso:
            # A date-only due date has no time zone; don't shift it to the previous evening.
            due_iso = str(task["due_at"])
            due = datetime.fromisoformat(due_iso)
            due_text = f"{due.strftime('%a %b')} {due.day}"
        followups.append(
            {
                "id": task["id"],
                "title": cleaner.clean(task["title"]),
                "due_at": due_iso,
                "due_text": due_text,
                "assignee_seat": task["assignee_seat"],
            }
        )

    if narrow:
        return {
            "type": party["type"],
            "caller_type": _caller_type(party["type"], tags),
            "turo_booking": bool(turo),
            "open_followups": [f["title"] for f in followups if f["title"]],
            "interactions": interactions,
            "tz": "America/New_York",
        }

    clean_tags = [cleaner.clean(tag, 80) for tag in tags]
    return {
        "party": {
            "id": party_id,
            "type": party["type"],
            "status": scrub(party["status"], 64),
            "display_name": scrub(party["display_name"], 80),
            "tags": clean_tags,
        },
        "type": party["type"],
        "tags": clean_tags,
        "turo_booking": bool(turo),
        "open_followups": [f["title"] for f in followups if f["title"]],
        "followups": followups,
        "interactions": interactions,
        "tz": "America/New_York",
    }
