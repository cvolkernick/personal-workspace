"""Forget-me with confirmation (#1097 PR 9).

CRM_FORGET_MODE is off, dry_run, or enforce, and defaults to off.
Preview is the default. A confirmed delete needs the Grok seat, a single-use
token from the preview, and Chris's confirmation reference recorded through Grok.
Every deletion requires a completed PR 7 encrypted backup first.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from workflows.crm import backup as bk
from workflows.crm import privacy
from workflows.crm.auth import CrmError
from workflows.crm.ingest import IngestError, load_tombstone_key, tombstone_hmac
from workflows.crm.normalize import lookup_phone_e164
from workflows.crm.schema import privacy_mode

MODE = "CRM_FORGET_MODE"
TOKEN_TTL = timedelta(minutes=10)
FLEET_PARTY = "fleet-unlinked"
CONFIRM_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,79}")
TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{20,80}")

SCHEMA = """
CREATE TABLE IF NOT EXISTS forget_token (
  token_hash TEXT PRIMARY KEY,
  party_id TEXT NOT NULL,
  fingerprint TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  used INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS forget_pending (
  id TEXT PRIMARY KEY,
  phones_json TEXT NOT NULL,
  party_ids_json TEXT NOT NULL,
  created_at TEXT NOT NULL,
  attempts INTEGER NOT NULL DEFAULT 0,
  last_error TEXT NOT NULL DEFAULT ''
);
"""


def mode(env=None) -> str:
    return privacy_mode(MODE, env)


def ensure(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(privacy_audit)")}
    if "confirmation_ref" not in cols:
        conn.execute("ALTER TABLE privacy_audit ADD COLUMN confirmation_ref TEXT NOT NULL DEFAULT ''")


def _now(now: Optional[datetime]) -> datetime:
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise CrmError(400, "clock must include a timezone")
    return now.astimezone(timezone.utc)


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _party_for_phone(conn: sqlite3.Connection, phone: str) -> str:
    phone = lookup_phone_e164(phone) or ""
    if not phone:
        raise CrmError(400, "invalid phone")
    row = conn.execute(
        "SELECT party_id FROM identity WHERE kind='phone' AND value_norm=?", (phone,)
    ).fetchone()
    if row:
        return str(row[0])
    for r in conn.execute("SELECT party_id, value_norm FROM identity WHERE kind='phone'"):
        if lookup_phone_e164(r[1]) == phone:
            return str(r[0])
    return ""


def _phones(conn: sqlite3.Connection, parties: list[str]) -> list[str]:
    found: list[str] = []
    for pid in parties:
        for (value,) in conn.execute(
            "SELECT value_norm FROM identity WHERE party_id=? AND kind='phone'", (pid,)
        ):
            phone = lookup_phone_e164(value) or str(value)
            if phone and phone not in found:
                found.append(phone)
    return found


def _identities(conn: sqlite3.Connection, parties: list[str]) -> list[tuple[str, str]]:
    rows = []
    for pid in parties:
        for kind, value in conn.execute(
            "SELECT kind, value_norm FROM identity WHERE party_id=? AND kind IN ('phone','email')",
            (pid,),
        ):
            rows.append((str(kind), str(value)))
    return rows


def fingerprint(conn: sqlite3.Connection, party_id: str) -> str:
    selection = privacy.select(conn, "forget", party_id)
    parts = []
    for table in sorted(selection["selected"]):
        for key in selection["selected"][table]:
            parts.append(table + ":" + json.dumps(key, sort_keys=True))
    parties = selection["selected"].get("party", [])
    for pid in parties:
        row = conn.execute("SELECT updated_at, ext_json FROM party WHERE id=?", (pid,)).fetchone()
        if row:
            parts.append(f"party-stamp:{pid}:{row[0]}:{hashlib.sha256(str(row[1]).encode()).hexdigest()}")
        for table, col in (("interaction", "id"), ("note", "id"), ("task", "id")):
            for r in conn.execute(f"SELECT id FROM {table} WHERE party_id=? ORDER BY id", (pid,)):
                parts.append(f"{table}-row:{r[0]}")
    parts.append("held:" + json.dumps(selection["held"], sort_keys=True))
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()


def _mask(phone: str) -> str:
    digits = re.sub(r"\D", "", phone)
    return "***" + digits[-2:] if len(digits) >= 2 else "***"


def _audit(conn, *, run_id, outcome, mode_name, seat, cred, counts=None, ids=None, backup_id="", confirmation=""):
    ensure(conn)
    privacy.write_audit(
        conn,
        run_id=run_id,
        operation="forget",
        outcome=outcome,
        seat=seat or "grok",
        credential_id=cred if cred and cred != "in-process" else "",
        mode=mode_name if mode_name in ("off", "dry_run", "enforce") else "off",
        counts=counts or {},
        ids=ids or {},
        backup_id=backup_id,
        confirmation_ref=confirmation,
    )


def preview(db_path: Path, phone: str, *, env=None, now=None, seat="grok", cred="") -> dict:
    env = dict(os.environ if env is None else env)
    now = _now(now)
    requested = mode(env)
    with bk._db(Path(db_path), writable=True) as conn:
        ensure(conn)
        party_id = _party_for_phone(conn, phone)
        if not party_id:
            raise CrmError(404, "not found")
        selection = privacy.select(conn, "forget", party_id, now=now)
        report = privacy.public_report(selection)
        report["mode"] = requested
        report["preview"] = True
        report["masked_phone"] = _mask(lookup_phone_e164(phone) or phone)
        report["dry_run"] = True
        report["deleted"] = 0
        if selection["held"]:
            report["outcome"] = "held"
            _audit(conn, run_id=bk._new_run(), outcome="preview", mode_name=requested, seat=seat, cred=cred,
                   counts={"held_contacts": len(selection["held"])})
            conn.commit()
            return report
        token = secrets.token_urlsafe(24)
        fp = fingerprint(conn, party_id)
        conn.execute(
            "INSERT INTO forget_token(token_hash, party_id, fingerprint, expires_at, used, created_at) VALUES (?,?,?,?,0,?)",
            (_hash_token(token), party_id, fp, privacy.iso(now + TOKEN_TTL), privacy.iso(now)),
        )
        _audit(conn, run_id=bk._new_run(), outcome="preview", mode_name=requested, seat=seat, cred=cred,
               counts={k: len(v) for k, v in selection["selected"].items()})
        conn.commit()
    report["confirm_token"] = token
    report["expires_in_seconds"] = int(TOKEN_TTL.total_seconds())
    report["outcome"] = "preview"
    return report


def _load_key(db_path: Path, env) -> bytes:
    class _D:
        def __init__(self, path):
            self.conn = sqlite3.connect(str(path))
            self.conn.row_factory = sqlite3.Row
    holder = _D(db_path)
    try:
        key = load_tombstone_key(holder, env)
    except IngestError:
        key = None
    finally:
        holder.conn.close()
    if not key:
        raise CrmError(503, "tombstone key is unavailable")
    return key


def _redact_audit(conn, entity_ids: set[str], needles: list[str]) -> int:
    changed = 0
    rows = conn.execute("SELECT id, entity_id, before_json, after_json FROM audit").fetchall()
    for row in rows:
        blob = (row["before_json"] or "") + (row["after_json"] or "")
        hit = row["entity_id"] in entity_ids or any(n and n in blob for n in needles)
        if not hit:
            continue
        if row["before_json"] == '{"redacted":true}' and (row["after_json"] in (None, '{"redacted":true}')):
            continue
        conn.execute(
            "UPDATE audit SET before_json=?, after_json=? WHERE id=?",
            ('{"redacted":true}', '{"redacted":true}' if row["after_json"] is not None else None, row["id"]),
        )
        changed += 1
    return changed


def _drop_party_copies(conn, parties: list[str]) -> int:
    # The contact itself is deleted, so its ext_json copy goes with it.
    return 0


def _rewrite_jsonl(path: Path, keep: list[bytes]) -> None:
    tmp = path.with_name(path.name + ".forget-tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as handle:
        for line in keep:
            handle.write(line if line.endswith(b"\n") else line + b"\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)
    os.chmod(path, 0o600)


def _phones_in(record: Any) -> set[str]:
    found = set()
    if not isinstance(record, dict):
        return found
    for key in ("from_addr", "to_addr", "phone", "to", "from", "pn", "number"):
        value = record.get(key)
        if isinstance(value, str):
            phone = lookup_phone_e164(value)
            if phone:
                found.add(phone)
    return found


def _filter_jsonl(path: Path, phones: set[str]) -> int:
    if not path.is_file():
        return 0
    kept = []
    dropped = 0
    for line in path.read_bytes().splitlines(keepends=True):
        if not line.strip():
            kept.append(line)
            continue
        try:
            record = json.loads(line)
        except (ValueError, UnicodeDecodeError):
            kept.append(line)
            continue
        if _phones_in(record) & phones:
            dropped += 1
            continue
        kept.append(line)
    if dropped:
        _rewrite_jsonl(path, kept)
    return dropped


def _minimize_first_contact(path: Path, phones: set[str], key: bytes) -> int:
    if not path.is_file():
        return 0
    changed = 0
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            out.append(line)
            continue
        if not isinstance(row, dict):
            out.append(line)
            continue
        if set(row) == {"hash", "at"}:
            out.append(json.dumps(row, sort_keys=True))
            continue
        subject = row.get("to") or row.get("phone") or row.get("num") or ""
        phone = lookup_phone_e164(str(subject)) if subject else ""
        if phone and phone in phones:
            digest = tombstone_hmac(key, "identity", phone)
            out.append(json.dumps({"hash": digest, "at": row.get("at") or ""}, sort_keys=True))
            changed += 1
        else:
            out.append(line)
    if changed:
        tmp = path.with_name(path.name + ".forget-tmp")
        tmp.write_text("\n".join(out) + "\n", encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    return changed


def _clean_store(path: Path, phones: set[str], party_ids: set[str]) -> int:
    if not path.is_file():
        return 0
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, UnicodeDecodeError):
        return 0
    if not isinstance(doc, dict):
        return 0
    removed = 0
    leads = doc.get("leads")
    if isinstance(leads, dict):
        drop = []
        for lid, lead in leads.items():
            if lid in party_ids or (_phones_in(lead) & phones):
                drop.append(lid)
        for lid in drop:
            del leads[lid]
            removed += 1
    if removed:
        tmp = path.with_name(path.name + ".forget-tmp")
        tmp.write_text(json.dumps(doc, sort_keys=True), encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    return removed


def _clean_index(path: Path, phones: set[str]) -> int:
    if not path.is_file():
        return 0
    conn = sqlite3.connect(str(path), timeout=10)
    try:
        removed = 0
        rows = conn.execute("SELECT rowid, phone FROM interaction").fetchall()
        for rowid, phone in rows:
            norm = lookup_phone_e164(phone) or str(phone or "")
            if norm in phones:
                conn.execute("DELETE FROM interaction WHERE rowid=?", (rowid,))
                removed += 1
        conn.commit()
        return removed
    finally:
        conn.close()


def cleanup_pending(db_path: Path, env=None, key: Optional[bytes] = None, fail_once: bool = False) -> dict:
    env = dict(os.environ if env is None else env)
    relay = Path(env.get("BLAND_RELAY_STATE_DIR") or Path.home() / ".local/state/bland-relay")
    legacy = Path(env.get("CRM_BACKUP_LEGACY_DIR") or Path.home() / ".local/share/panamerica-roadside-crm")
    outbox = Path(env["CRM_OUTBOX_PATH"]) if env.get("CRM_OUTBOX_PATH") else relay / "crm_outbox.jsonl"
    index = Path(env["CALLER_INDEX_PATH"]) if env.get("CALLER_INDEX_PATH") else relay / "caller_index.sqlite"
    fc = Path(env["FC_AUDIT_PATH"]) if env.get("FC_AUDIT_PATH") else relay / "first_contact_audit.jsonl"
    result = {"pending": 0, "cleaned": 0, "failed": 0}
    with bk._db(Path(db_path), writable=True) as conn:
        ensure(conn)
        jobs = conn.execute("SELECT id, phones_json, party_ids_json, attempts FROM forget_pending").fetchall()
        for job in jobs:
            phones = set(json.loads(job["phones_json"]))
            parties = set(json.loads(job["party_ids_json"]))
            try:
                if fail_once:
                    raise OSError("relay unavailable")
                _filter_jsonl(outbox, phones)
                _clean_index(index, phones)
                _clean_store(legacy / "store.json", phones, parties)
                for name in ("outreach_log.jsonl", "marketplace-outreach.json"):
                    _filter_jsonl(legacy / name, phones)
                if key:
                    _minimize_first_contact(fc, phones, key)
                conn.execute("DELETE FROM forget_pending WHERE id=?", (job["id"],))
                result["cleaned"] += 1
            except Exception as exc:
                conn.execute(
                    "UPDATE forget_pending SET attempts=attempts+1, last_error=? WHERE id=?",
                    (type(exc).__name__, job["id"]),
                )
                result["failed"] += 1
        result["pending"] = conn.execute("SELECT COUNT(*) FROM forget_pending").fetchone()[0]
        conn.commit()
    return result


def confirm(
    db_path: Path,
    phone: str,
    *,
    token: str,
    confirmation_ref: str,
    dry_run: bool = True,
    env=None,
    now=None,
    drive=None,
    seat="grok",
    cred="",
    fail_relay: bool = False,
) -> dict:
    env = dict(os.environ if env is None else env)
    now = _now(now)
    requested = mode(env)
    db_path = Path(db_path)
    if requested == "off":
        return {"mode": "off", "outcome": "disabled", "deleted": 0, "dry_run": True}
    if not CONFIRM_RE.fullmatch(confirmation_ref or ""):
        raise CrmError(400, "confirmation reference required")
    if not TOKEN_RE.fullmatch(token or ""):
        raise CrmError(409, "confirmation token is invalid")

    with bk._db(db_path, writable=True) as conn:
        ensure(conn)
        party_id = _party_for_phone(conn, phone)
        if not party_id:
            # Repeat forget is harmless once the contact is gone.
            raise CrmError(404, "not found")
        row = conn.execute(
            "SELECT party_id, fingerprint, expires_at, used FROM forget_token WHERE token_hash=?",
            (_hash_token(token),),
        ).fetchone()
        if row is None or row["party_id"] != party_id:
            raise CrmError(409, "confirmation token is invalid")
        if row["used"]:
            raise CrmError(409, "confirmation token was already used")
        expires = privacy.parse_time(row["expires_at"])
        if expires is None or now > expires:
            raise CrmError(409, "confirmation token expired")
        if fingerprint(conn, party_id) != row["fingerprint"]:
            raise CrmError(409, "contact changed; request a new preview")
        selection = privacy.select(conn, "forget", party_id, now=now)
        if selection["held"]:
            report = privacy.public_report(selection)
            report["outcome"] = "held"
            report["deleted"] = 0
            return report
        parties = list(selection["selected"].get("party", []))
        phones = _phones(conn, parties)
        identities = _identities(conn, parties)

    effective_dry = dry_run or requested == "dry_run"
    if effective_dry:
        with bk._db(db_path, writable=True) as conn:
            ensure(conn)
            conn.execute("UPDATE forget_token SET used=1 WHERE token_hash=?", (_hash_token(token),))
            _audit(conn, run_id=bk._new_run(), outcome="preview", mode_name="dry_run", seat=seat, cred=cred,
                   counts={k: len(v) for k, v in selection["selected"].items()}, confirmation=confirmation_ref)
            conn.commit()
        report = privacy.public_report(selection)
        report["outcome"] = "preview"
        report["dry_run"] = True
        report["deleted"] = 0
        report["confirmation_recorded"] = True
        return report

    try:
        backed = bk.create_backup(db_path, env=env, kind="forget", contact_id=party_id, drive=drive, now=now)
    except Exception:
        with bk._db(db_path, writable=True) as conn:
            _audit(conn, run_id=bk._new_run(), outcome="failed", mode_name="enforce", seat=seat, cred=cred)
            conn.commit()
        return {"outcome": "backup_failed", "deleted": 0, "dry_run": False}
    if not backed.get("complete"):
        with bk._db(db_path, writable=True) as conn:
            _audit(conn, run_id=bk._new_run(), outcome="failed", mode_name="enforce", seat=seat, cred=cred,
                   backup_id=str(backed.get("run_id") or "") if privacy.RUN_RE.fullmatch(str(backed.get("run_id") or "")) else "")
            conn.commit()
        return {"outcome": "backup_failed", "deleted": 0, "dry_run": False}
    backup_id = backed["run_id"]
    key = _load_key(db_path, env)

    deleted = {"party": 0, "interaction": 0, "note": 0, "task": 0, "identity": 0, "vehicle_unlinked": 0, "audit": 0, "tombstones": 0}
    entity_ids = set(parties)
    with bk._db(db_path, writable=True) as conn:
        ensure(conn)
        conn.execute("BEGIN IMMEDIATE")
        try:
            if fingerprint(conn, party_id) != row["fingerprint"]:
                conn.execute("ROLLBACK")
                raise CrmError(409, "contact changed; request a new preview")
            now_s = privacy.iso(now)
            for kind, value in identities:
                norm = lookup_phone_e164(value) or value
                digest = tombstone_hmac(key, "identity", norm)
                conn.execute(
                    "INSERT OR IGNORE INTO tombstone(kind, hmac, created_at, reason) VALUES ('identity', ?, ?, 'forget')",
                    (digest, now_s),
                )
                deleted["tombstones"] += 1
            for phone in phones:
                sup = conn.execute("SELECT reason FROM suppression WHERE key_norm=?", (phone,)).fetchone()
                if sup:
                    reason = str(sup[0] or "").lower()
                    kind = "do_not_contact" if "do_not" in reason or "dnc" in reason else "opt_out"
                    conn.execute(
                        "INSERT OR IGNORE INTO tombstone(kind, hmac, created_at, reason) VALUES (?, ?, ?, 'forget')",
                        (kind, tombstone_hmac(key, "identity", phone), now_s),
                    )
                    conn.execute("DELETE FROM suppression WHERE key_norm=?", (phone,))
            for pid in parties:
                conn.execute(
                    "INSERT OR IGNORE INTO party(id, type, display_name, org_name, status, source, owner_seat, location, ext_json, archived, created_at, created_by, updated_at, updated_by) VALUES (?, 'other', '', '', '', 'fleet', '', '', '{}', 1, ?, 'forget', ?, 'forget')",
                    (FLEET_PARTY, now_s, now_s),
                )
                cur = conn.execute("UPDATE vehicle SET party_id=? WHERE party_id=?", (FLEET_PARTY, pid))
                deleted["vehicle_unlinked"] += cur.rowcount
                for table in ("interaction", "note", "task"):
                    for (rid,) in conn.execute(f"SELECT id FROM {table} WHERE party_id=?", (pid,)):
                        entity_ids.add(rid)
                    cur = conn.execute(f"DELETE FROM {table} WHERE party_id=?", (pid,))
                    deleted[table] += cur.rowcount
                ids = [r[0] for r in conn.execute("SELECT id FROM identity WHERE party_id=?", (pid,))]
                for iid in ids:
                    entity_ids.add(iid)
                    conn.execute("DELETE FROM identity_tag WHERE identity_id=?", (iid,))
                cur = conn.execute("DELETE FROM identity WHERE party_id=?", (pid,))
                deleted["identity"] += cur.rowcount
                conn.execute("DELETE FROM party_tag WHERE party_id=?", (pid,))
                conn.execute("DELETE FROM party_fts WHERE party_id=?", (pid,))
                cur = conn.execute("DELETE FROM party WHERE id=?", (pid,))
                deleted["party"] += cur.rowcount
            needles = list(phones) + list(parties)
            deleted["audit"] = _redact_audit(conn, entity_ids, needles)
            conn.execute(
                "INSERT INTO forget_pending(id, phones_json, party_ids_json, created_at) VALUES (?,?,?,?)",
                (bk._new_run(), json.dumps(phones), json.dumps(parties), now_s),
            )
            conn.execute("UPDATE forget_token SET used=1 WHERE token_hash=?", (_hash_token(token),))
            conn.execute("COMMIT")
        except CrmError:
            raise
        except Exception:
            conn.execute("ROLLBACK")
            raise

    cleanup = cleanup_pending(db_path, env, key=key, fail_once=fail_relay)
    with bk._db(db_path, writable=True) as conn:
        _audit(
            conn,
            run_id=bk._new_run(),
            outcome="success" if cleanup["failed"] == 0 else "failed",
            mode_name="enforce",
            seat=seat,
            cred=cred,
            counts={k: v for k, v in deleted.items() if k in ("party", "interaction", "note", "task", "identity", "audit", "tombstones")},
            backup_id=backup_id,
            confirmation=confirmation_ref,
        )
        conn.commit()
    return {
        "outcome": "success" if cleanup["failed"] == 0 else "pending_relay",
        "deleted": deleted,
        "dry_run": False,
        "backup_id": backup_id,
        "relay_cleanup": cleanup,
        "confirmation_recorded": True,
        "external_copies": ["bland", "gmail", "smsgate", "drive", "phone"],
    }


def identity_blocked(conn: sqlite3.Connection, values: list[str], env=None) -> bool:
    values = [v for v in values if v]
    if not values:
        return False
    rows = conn.execute(
        "SELECT kind, hmac FROM tombstone WHERE kind IN ('identity','opt_out','do_not_contact')"
    ).fetchall()
    if not rows:
        return False
    class _D:
        pass
    holder = _D()
    holder.conn = conn
    try:
        key = load_tombstone_key(holder, env if env is not None else os.environ)
    except IngestError:
        raise privacy.PrivacyError("tombstone key is unavailable") from None
    if not key:
        raise privacy.PrivacyError("tombstone key is unavailable")
    marks = {(r[0], r[1]) for r in rows}
    for value in values:
        norm = value.strip().lower() if "@" in value else (lookup_phone_e164(value) or value)
        digest = tombstone_hmac(key, "identity", norm)
        if any((kind, digest) in marks for kind in ("identity", "opt_out", "do_not_contact")):
            return True
    return False
