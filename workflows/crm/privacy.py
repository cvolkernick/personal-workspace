"""Privacy audit and non-destructive retention/forget previews (#1097 PR 7)."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from workflows.crm.auth import SEAT_SCOPES
from workflows.crm.schema import utc_now

RUN_RE = re.compile(r"run-[0-9a-f]{32}")
ULID_RE = re.compile(r"[0-7][0-9A-HJKMNP-TV-Z]{25}")
DERIVED_RE = re.compile(r"(?:legacy|row)-[0-9a-f]{24}")
TABLES = (
    "party", "party_tag", "identity", "identity_tag", "vehicle", "interaction",
    "task", "note", "suppression", "audit", "intake_folder", "outbox", "alert",
    "sms_day", "tombstone", "credential", "privacy_audit", "schema_meta", "party_fts",
)
OPERATIONS = frozenset({"backup", "dry_run", "restore", "restore_full", "verify", "forget", "retention"})
OUTCOMES = frozenset({"started", "success", "failed", "denied", "preview", "skipped"})


class PrivacyError(Exception):
    """An error message that contains no customer data."""


def opaque_id(table: str, value: Any) -> str:
    text = str(value)
    if ULID_RE.fullmatch(text):
        return text
    return "legacy-" + hashlib.sha256(f"{table}:{text}".encode()).hexdigest()[:24]


def _safe_id(value: Any, allow_empty: bool = False) -> bool:
    if value == "" and allow_empty:
        return True
    return isinstance(value, str) and bool(
        RUN_RE.fullmatch(value) or ULID_RE.fullmatch(value) or DERIVED_RE.fullmatch(value)
    )


def ensure_audit_triggers(conn: sqlite3.Connection) -> None:
    found = {
        r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='privacy_audit'"
        )
    }
    if not {"privacy_audit_no_update", "privacy_audit_no_delete"} <= found:
        raise PrivacyError("privacy audit is not append-only")


def write_audit(
    conn: sqlite3.Connection,
    *,
    run_id: str,
    operation: str,
    outcome: str,
    seat: str = "retention",
    credential_id: str = "",
    mode: str = "off",
    cutoff: str = "",
    counts: Optional[dict] = None,
    ids: Optional[dict] = None,
    backup_id: str = "",
    confirmation_ref: str = "",
) -> None:
    ensure_audit_triggers(conn)
    if not isinstance(run_id, str) or not RUN_RE.fullmatch(run_id):
        raise PrivacyError("invalid audit run id")
    if operation not in OPERATIONS or outcome not in OUTCOMES:
        raise PrivacyError("invalid audit operation or outcome")
    if seat not in SEAT_SCOPES:
        raise PrivacyError("invalid audit seat")
    if not _safe_id(credential_id, allow_empty=True):
        raise PrivacyError("invalid audit credential id")
    if mode not in ("off", "dry_run", "enforce"):
        raise PrivacyError("invalid audit mode")
    if backup_id and not RUN_RE.fullmatch(backup_id):
        raise PrivacyError("invalid audit backup id")
    if cutoff:
        try:
            parsed = datetime.strptime(cutoff, "%Y-%m-%dT%H:%M:%SZ")
        except (ValueError, TypeError):
            raise PrivacyError("invalid audit cutoff") from None
        if parsed.strftime("%Y-%m-%dT%H:%M:%SZ") != cutoff:
            raise PrivacyError("invalid audit cutoff")
    counts = counts or {}
    ids = ids or {}
    clean_counts: dict[str, int] = {}
    for name, count in counts.items():
        if type(count) is not int or count < 0:
            raise PrivacyError("invalid audit count")
        if name not in TABLES and name not in (
            "files", "held_contacts", "skipped", "unparseable", "inserted", "tombstones", "caller_index", "crm_outbox"
        ):
            raise PrivacyError("invalid audit count name")
        clean_counts[name] = count
    clean_ids: dict[str, list[str]] = {}
    for name, values in ids.items():
        if name not in TABLES or not isinstance(values, (list, tuple)):
            raise PrivacyError("invalid audit ids")
        if not all(_safe_id(v) for v in values):
            raise PrivacyError("audit ids must be opaque")
        clean_ids[name] = list(values)
    if confirmation_ref and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,79}", confirmation_ref):
        raise PrivacyError("invalid confirmation reference")
    cols = {r[1] for r in conn.execute("PRAGMA table_info(privacy_audit)")}
    if "confirmation_ref" in cols:
        conn.execute(
            """INSERT INTO privacy_audit(
                 at,run_id,seat,credential_id,operation,mode,cutoff,counts_json,
                 opaque_ids_json,backup_id,outcome,confirmation_ref)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                utc_now(), run_id, seat, credential_id, operation, mode, cutoff,
                json.dumps(clean_counts, sort_keys=True),
                json.dumps(clean_ids, sort_keys=True), backup_id, outcome, confirmation_ref,
            ),
        )
    else:
        conn.execute(
            """INSERT INTO privacy_audit(
                 at,run_id,seat,credential_id,operation,mode,cutoff,counts_json,
                 opaque_ids_json,backup_id,outcome)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (
                utc_now(), run_id, seat, credential_id, operation, mode, cutoff,
                json.dumps(clean_counts, sort_keys=True),
                json.dumps(clean_ids, sort_keys=True), backup_id, outcome,
            ),
        )


def parse_time(value: Any) -> Optional[datetime]:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    try:
        result = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if result.tzinfo is None:
        result = result.replace(tzinfo=timezone.utc)
    return result.astimezone(timezone.utc)


def iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def _json(value: Any, fallback: Any) -> Any:
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return fallback


def merge_links(conn: sqlite3.Connection) -> dict[str, set[str]]:
    """Connected contacts from merge audit entries."""
    graph: dict[str, set[str]] = {}
    rows = conn.execute(
        "SELECT id, entity_id, before_json, after_json FROM audit WHERE entity='party' AND op='merge' ORDER BY id"
    ).fetchall()
    # Merge writes survivor and loser consecutively in one transaction.
    pending = None
    for row in rows:
        before = _json(row[2], {})
        after = _json(row[3], {})
        if not isinstance(before, dict) or not isinstance(after, dict):
            continue
        pid = row[1]
        if after.get("status") == "merged" and pending is not None:
            graph.setdefault(pending, set()).add(pid)
            graph.setdefault(pid, set()).add(pending)
            pending = None
        elif after.get("status") != "merged":
            pending = pid
        else:
            pending = None
    return graph


def connected(graph: dict[str, set[str]], pid: str) -> set[str]:
    seen = {pid}
    todo = [pid]
    while todo:
        for other in graph.get(todo.pop(), ()):
            if other not in seen:
                seen.add(other)
                todo.append(other)
    return seen


_ACTIVE = frozenset({
    "active", "upcoming", "confirmed", "reserved", "booked", "in_progress",
    "in-progress", "ongoing", "current", "rented", "active_rental", "active-rental",
    "upcoming_rental", "upcoming-rental", "rental_active", "rental-active",
    "rental_upcoming", "rental-upcoming", "on_trip", "on-trip",
})
_RENTAL_LABELS = frozenset({
    "rented", "active_rental", "active-rental", "upcoming_rental", "upcoming-rental",
    "rental_active", "rental-active", "rental_upcoming", "rental-upcoming", "on_trip", "on-trip",
})
_ENDED = frozenset({
    "completed", "complete", "returned", "cancelled", "canceled", "ended", "past", "closed",
})


def _rental_reason(value: Any, now: datetime) -> str:
    if value in (None, False, "", [], {}):
        return ""
    if isinstance(value, list):
        reasons = [_rental_reason(v, now) for v in value]
        return next((r for r in reasons if r), "")
    if not isinstance(value, dict):
        # A booking marker without dates may still describe an active rental.
        return "rental_status_unknown"
    status = str(value.get("status") or value.get("state") or "").strip().lower()
    if status in _ENDED:
        return ""
    start = next((value[k] for k in ("start_at", "start", "start_date", "start_time", "pickup_at") if value.get(k)), None)
    end = next((value[k] for k in ("end_at", "end", "end_date", "end_time", "return_at") if value.get(k)), None)
    if status in ("upcoming", "reserved", "booked"):
        return "upcoming_rental"
    end_time = parse_time(end) if end else None
    start_time = parse_time(start) if start else None
    if isinstance(end, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", end) and end_time:
        end_time += timedelta(days=1)
    if end_time is not None:
        if end_time <= now:
            return ""
        if start_time is not None and start_time > now:
            return "upcoming_rental"
        return "active_rental"
    if end:
        return "rental_status_unknown"
    if start_time is not None and start_time > now:
        return "upcoming_rental"
    if status in _ACTIVE:
        return "active_rental"
    return "rental_status_unknown"


def contact_holds(conn: sqlite3.Connection, now: datetime) -> dict[str, list[str]]:
    holds: dict[str, set[str]] = {}

    def add(pid: Any, reason: str) -> None:
        if pid:
            holds.setdefault(str(pid), set()).add(reason)

    for row in conn.execute(
        "SELECT party_id, status FROM task WHERE party_id IS NOT NULL"
    ):
        if str(row[1] or "").lower() not in ("done", "completed", "cancelled", "canceled"):
            add(row[0], "open_followup")

    tags: dict[str, set[str]] = {}
    for pid, tag in conn.execute("SELECT party_id, tag FROM party_tag"):
        tags.setdefault(pid, set()).add(str(tag).strip().lower())

    for pid, status, raw in conn.execute("SELECT id, status, ext_json FROM party"):
        labels = set(tags.get(pid, set()))
        labels.add(str(status or "").strip().lower())
        for label in labels & _RENTAL_LABELS:
            add(pid, "upcoming_rental" if "upcoming" in label else "active_rental")
        ext = _json(raw, None)
        if not isinstance(ext, dict):
            add(pid, "rental_status_unknown")
            continue
        for doc in (ext, ext.get("roadside_lead")):
            if not isinstance(doc, dict):
                continue
            for key in ("rental", "rentals", "booking", "bookings", "turo_booking", "turo_bookings", "trip", "trips"):
                if key in doc:
                    reason = _rental_reason(doc[key], now)
                    if reason:
                        add(pid, reason)

    graph = merge_links(conn)
    result: dict[str, list[str]] = {}
    for (pid,) in conn.execute("SELECT id FROM party"):
        combined: set[str] = set()
        for other in connected(graph, pid):
            combined.update(holds.get(other, ()))
        if combined:
            result[pid] = sorted(combined)
    return result


def select(
    conn: sqlite3.Connection,
    kind: str = "retention",
    contact_id: str = "",
    now: Optional[datetime] = None,
) -> dict:
    """Return actual row keys for internal use. Use public_report() to emit it."""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise PrivacyError("clock must include a timezone")
    holds = contact_holds(conn, now)
    selected: dict[str, list] = {}
    held: dict[str, list[str]] = {}
    skipped = 0
    unparseable: list[str] = []
    cutoff = ""

    def add(table: str, key: Any) -> None:
        selected.setdefault(table, [])
        if key not in selected[table]:
            selected[table].append(key)

    if kind == "retention":
        cutoff_dt = now - timedelta(days=180)
        cutoff = iso(cutoff_dt)
        for iid, pid, at in conn.execute("SELECT id, party_id, occurred_at FROM interaction ORDER BY id"):
            stamp = parse_time(at)
            if stamp is None:
                unparseable.append(iid)
                continue
            if stamp >= cutoff_dt:
                continue
            if pid in holds:
                held[pid] = holds[pid]
                skipped += 1
                continue
            add("interaction", iid)
    elif kind == "forget":
        if not contact_id or conn.execute("SELECT 1 FROM party WHERE id=?", (contact_id,)).fetchone() is None:
            raise PrivacyError("contact not found")
        parties = sorted(connected(merge_links(conn), contact_id))
        blocked = sorted({r for pid in parties for r in holds.get(pid, [])})
        if blocked:
            for pid in parties:
                held[pid] = blocked
                skipped += 1
        else:
            for pid in parties:
                if conn.execute("SELECT 1 FROM party WHERE id=?", (pid,)).fetchone() is None:
                    continue
                add("party", pid)
                for table in ("interaction", "task", "note"):
                    for (rid,) in conn.execute(f"SELECT id FROM {table} WHERE party_id=? ORDER BY id", (pid,)):
                        add(table, rid)
                for (iid,) in conn.execute("SELECT id FROM identity WHERE party_id=? ORDER BY id", (pid,)):
                    add("identity", iid)
                    for (tag,) in conn.execute("SELECT tag FROM identity_tag WHERE identity_id=? ORDER BY tag", (iid,)):
                        add("identity_tag", [iid, tag])
                for (tag,) in conn.execute("SELECT tag FROM party_tag WHERE party_id=? ORDER BY tag", (pid,)):
                    add("party_tag", [pid, tag])
                # Vehicles are fleet data and are never selected for removal.
    elif kind == "snapshot":
        pass
    else:
        raise PrivacyError("unknown report kind")

    return {
        "kind": kind,
        "cutoff": cutoff,
        "selected": selected,
        "held": held,
        "skipped": skipped,
        "unparseable": unparseable,
    }


def public_report(selection: dict) -> dict:
    selected = selection["selected"]
    ids: dict[str, list[str]] = {}
    for table, keys in selected.items():
        values = []
        for key in keys:
            if isinstance(key, list):
                # Report the owning contact or identity, never the tag text.
                value = opaque_id("party" if table == "party_tag" else "identity", key[0])
            else:
                value = opaque_id(table, key)
            if value not in values:
                values.append(value)
        ids[table] = values
    return {
        "dry_run": True,
        "kind": selection["kind"],
        "cutoff": selection["cutoff"],
        "counts": {table: len(keys) for table, keys in selected.items()},
        "ids": ids,
        "held": [
            {"contact_id": opaque_id("party", pid), "flag": "hold", "reasons": reasons}
            for pid, reasons in sorted(selection["held"].items())
        ],
        "skipped": selection["skipped"],
        "unparseable": [opaque_id("interaction", i) for i in selection["unparseable"]],
        "tombstones_permanent": True,
        "deleted": 0,
    }
