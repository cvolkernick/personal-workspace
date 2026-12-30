"""Nightly 180-day CRM retention (#1097 PR 8).

CRM_RETENTION_MODE is off, dry_run, or enforce, and defaults to off.
The first seven completed nightly runs are dry runs even when enforce is set.
Every deletion requires a completed PR 7 encrypted backup first.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from workflows.crm import backup as bk
from workflows.crm import privacy
from workflows.crm.ingest import IngestError, load_tombstone_key, tombstone_hmac
from workflows.crm.normalize import lookup_phone_e164
from workflows.crm.schema import default_db_path, privacy_mode

MODE = "CRM_RETENTION_MODE"
COUNTER = "retention_nightly_runs"
PREVIOUS = "retention_previous_candidates"
DRY_RUNS_REQUIRED = 7
MAX_CANDIDATES = 500


def mode(env=None) -> str:
    return privacy_mode(MODE, env)


def _meta(conn: sqlite3.Connection, key: str) -> str:
    row = conn.execute("SELECT value FROM schema_meta WHERE key=?", (key,)).fetchone()
    return str(row[0]) if row else ""


def _meta_set(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        """INSERT INTO schema_meta(key, value) VALUES (?, ?)
           ON CONFLICT(key) DO UPDATE SET value=excluded.value""",
        (key, value),
    )


def _int(value: str) -> Optional[int]:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return None
    return n if n >= 0 else None


def message_aliases(provider: str, channel: str, mid: str) -> list[str]:
    mid = str(mid or "").strip()
    if not mid:
        return []
    provider = str(provider or "").lower()
    channel = str(channel or "").lower()
    aliases = {mid}
    if provider == "bland" and channel == "call":
        base = mid[5:] if mid.startswith("call:") else mid
        aliases.update({base, "call:" + base})
    elif provider == "smsgate":
        base = mid[len("smsgate:"):] if mid.startswith("smsgate:") else mid
        if not mid.startswith("relay:"):
            aliases.update({base, "smsgate:" + base})
    elif provider == "bland" and channel == "sms":
        base = mid
        for prefix in ("bland-sms:", "sms:"):
            if base.startswith(prefix):
                base = base[len(prefix):]
        aliases.update({base, "bland-sms:" + base, "sms:" + base})
    elif provider == "gmail" or mid.startswith("gmail:"):
        base = mid[6:] if mid.startswith("gmail:") else mid
        aliases.update({base, "gmail:" + base})
    return sorted(aliases)


def message_tombstoned(conn: sqlite3.Connection, ids: list[str], env=None) -> bool:
    ids = [i for i in ids if i]
    if not ids:
        return False
    rows = conn.execute("SELECT hmac FROM tombstone WHERE kind='message'").fetchall()
    if not rows:
        return False
    try:
        key = load_tombstone_key(_Db(conn), env)
    except IngestError:
        raise privacy.PrivacyError("tombstone key is unavailable") from None
    if not key:
        raise privacy.PrivacyError("tombstone key is unavailable")
    marks = {r[0] for r in rows}
    return any(tombstone_hmac(key, "message", mid) in marks for mid in ids)


class _Db:
    def __init__(self, conn):
        self.conn = conn


def _held_phones(conn: sqlite3.Connection, held: set[str]) -> set[str]:
    phones: set[str] = set()
    if not held:
        return phones
    marks = ",".join("?" for _ in held)
    for (value,) in conn.execute(
        f"SELECT value_norm FROM identity WHERE kind='phone' AND party_id IN ({marks})",
        tuple(held),
    ):
        phone = lookup_phone_e164(value) or str(value)
        if phone:
            phones.add(phone)
    return phones


def _party_for_phone(conn: sqlite3.Connection, phone: str) -> str:
    phone = lookup_phone_e164(phone) or phone
    row = conn.execute(
        "SELECT party_id FROM identity WHERE kind='phone' AND value_norm=?", (phone,)
    ).fetchone()
    return str(row[0]) if row else ""


def _index_path(env) -> Path:
    if env.get("CALLER_INDEX_PATH"):
        return Path(env["CALLER_INDEX_PATH"]).expanduser()
    state = env.get("BLAND_RELAY_STATE_DIR")
    base = Path(state).expanduser() if state else Path.home() / ".local/state/bland-relay"
    return base / "caller_index.sqlite"


def _outbox_path(env) -> Path:
    if env.get("CRM_OUTBOX_PATH"):
        return Path(env["CRM_OUTBOX_PATH"]).expanduser()
    state = env.get("BLAND_RELAY_STATE_DIR")
    base = Path(state).expanduser() if state else Path.home() / ".local/state/bland-relay"
    return base / "crm_outbox.jsonl"


def plan(db: Path, env=None, now: Optional[datetime] = None) -> dict:
    env = os.environ if env is None else env
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise privacy.PrivacyError("clock must include a timezone")
    cutoff = now - timedelta(days=180)
    with bk._db(db) as conn:
        selection = privacy.select(conn, "retention", now=now)
        held_ids = set(selection["held"])
        held_phones = _held_phones(conn, held_ids)
        crm_rows = []
        for iid in selection["selected"].get("interaction", []):
            row = conn.execute(
                "SELECT id, provider, channel, provider_msg_id FROM interaction WHERE id=?",
                (iid,),
            ).fetchone()
            if row:
                crm_rows.append(dict(row))

    index_rows = []
    index_held = []
    index_bad = 0
    index = _index_path(env)
    if index.is_file():
        src = sqlite3.connect(index.as_uri() + "?mode=ro", uri=True)
        src.row_factory = sqlite3.Row
        try:
            for row in src.execute(
                "SELECT provider, provider_msg_id, phone, channel, occurred_at FROM interaction"
            ):
                stamp = privacy.parse_time(row["occurred_at"])
                if stamp is None:
                    index_bad += 1
                    continue
                if stamp >= cutoff:
                    continue
                phone = lookup_phone_e164(row["phone"]) or str(row["phone"] or "")
                item = {
                    "provider": row["provider"],
                    "provider_msg_id": row["provider_msg_id"],
                    "channel": row["channel"],
                    "phone": phone,
                }
                if phone and phone in held_phones:
                    index_held.append(item)
                    continue
                index_rows.append(item)
        finally:
            src.close()

    outbox_keep = []
    outbox_drop = []
    outbox_held = 0
    outbox_bad = 0
    outbox = _outbox_path(env)
    if outbox.is_file():
        raw = outbox.read_bytes()
        for line in raw.splitlines(keepends=True):
            if not line.strip():
                outbox_keep.append(line)
                continue
            try:
                record = json.loads(line)
            except (ValueError, UnicodeDecodeError):
                outbox_bad += 1
                outbox_keep.append(line)
                continue
            if not isinstance(record, dict):
                outbox_bad += 1
                outbox_keep.append(line)
                continue
            stamp = privacy.parse_time(record.get("occurred_at") or record.get("at"))
            if stamp is None:
                outbox_bad += 1
                outbox_keep.append(line)
                continue
            if stamp >= cutoff:
                outbox_keep.append(line)
                continue
            phone = lookup_phone_e164(
                record.get("to_addr") if str(record.get("direction") or "").lower() in ("out", "outbound", "sent")
                else record.get("from_addr")
            )
            if phone and phone in held_phones:
                outbox_held += 1
                outbox_keep.append(line)
                continue
            outbox_drop.append(record)

    candidates = len(crm_rows) + len(index_rows) + len(outbox_drop)
    return {
        "now": now,
        "cutoff": privacy.iso(cutoff),
        "selection": selection,
        "crm": crm_rows,
        "index": index_rows,
        "index_held": len(index_held),
        "outbox_drop": outbox_drop,
        "outbox_keep": outbox_keep,
        "outbox_held": outbox_held,
        "index_bad": index_bad,
        "outbox_bad": outbox_bad,
        "candidates": candidates,
    }


def _public(planned: dict, *, dry_run: bool, deleted: dict, outcome: str, backup_id: str = "") -> dict:
    report = privacy.public_report(planned["selection"])
    report["dry_run"] = dry_run
    report["outcome"] = outcome
    report["cutoff"] = planned["cutoff"]
    report["candidates"] = planned["candidates"]
    report["fallback"] = {
        "caller_index": len(planned["index"]),
        "crm_outbox": len(planned["outbox_drop"]),
        "held_caller_index": planned["index_held"],
        "held_crm_outbox": planned["outbox_held"],
        "unparseable_caller_index": planned["index_bad"],
        "unparseable_crm_outbox": planned["outbox_bad"],
    }
    report["deleted"] = deleted
    report["backup_id"] = backup_id
    return report


def _audit(db: Path, run_id: str, outcome: str, planned: Optional[dict], effective: str, backup_id: str = "", deleted: int = 0) -> None:
    counts = {}
    ids = {}
    cutoff = ""
    if planned:
        report = privacy.public_report(planned["selection"])
        counts = dict(report["counts"])
        counts["held_contacts"] = len(planned["selection"]["held"])
        counts["skipped"] = planned["selection"]["skipped"]
        counts["unparseable"] = len(planned["selection"]["unparseable"])
        ids = report["ids"]
        cutoff = planned["cutoff"]
        if deleted:
            counts["interaction"] = deleted
    with bk._db(db, writable=True) as conn:
        privacy.write_audit(
            conn,
            run_id=run_id,
            operation="retention",
            outcome=outcome,
            mode=effective if effective in ("off", "dry_run", "enforce") else "off",
            cutoff=cutoff,
            counts=counts,
            ids=ids,
            backup_id=backup_id,
        )


def _tombstone_messages(conn: sqlite3.Connection, key: bytes, items: list[tuple[str, str, str]]) -> int:
    written = 0
    now = privacy.iso(datetime.now(timezone.utc))
    for provider, channel, mid in items:
        for alias in message_aliases(provider, channel, mid):
            cur = conn.execute(
                """INSERT OR IGNORE INTO tombstone(kind, hmac, created_at, reason)
                   VALUES ('message', ?, ?, 'retention')""",
                (tombstone_hmac(key, "message", alias), now),
            )
            written += cur.rowcount
    return written


def _rewrite_outbox(path: Path, kept: list[bytes]) -> None:
    tmp = path.with_name(path.name + ".retention-tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            for line in kept:
                f.write(line if line.endswith(b"\n") else line + b"\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        os.chmod(path, 0o600)
    except Exception:
        if tmp.exists():
            tmp.unlink()
        raise



def _redact_retention_copies(conn: sqlite3.Connection, rows: list[dict], cutoff: datetime) -> dict:
    """Remove duplicate copies of purged interactions from audit and party.ext_json."""
    ids = {row["id"] for row in rows}
    mids = {row.get("provider_msg_id") or "" for row in rows}
    mids.discard("")
    audit_n = 0
    for row in conn.execute("SELECT id, entity, entity_id, before_json, after_json FROM audit").fetchall():
        blob = (row["before_json"] or "") + (row["after_json"] or "")
        hit = (row["entity"] == "interaction" and row["entity_id"] in ids) or any(i in blob for i in ids) or any(m in blob for m in mids)
        if not hit:
            continue
        conn.execute(
            "UPDATE audit SET before_json=?, after_json=? WHERE id=?",
            ('{"redacted":true}', '{"redacted":true}' if row["after_json"] is not None else None, row["id"]),
        )
        audit_n += 1
    ext_n = 0
    for pid, raw in conn.execute("SELECT id, ext_json FROM party").fetchall():
        try:
            ext = json.loads(raw or "{}")
        except ValueError:
            continue
        if not isinstance(ext, dict):
            continue
        changed = False
        docs = [ext]
        if isinstance(ext.get("roadside_lead"), dict):
            docs.append(ext["roadside_lead"])
        for doc in docs:
            for key in ("events", "notes", "interactions", "history"):
                items = doc.get(key)
                if not isinstance(items, list):
                    continue
                kept = []
                for item in items:
                    drop = False
                    if isinstance(item, dict):
                        stamp = privacy.parse_time(item.get("at") or item.get("occurred_at") or item.get("created_at"))
                        mid = str(item.get("provider_msg_id") or item.get("id") or "")
                        if mid and (mid in ids or mid in mids):
                            drop = True
                        elif stamp is not None and stamp < cutoff:
                            drop = True
                    if drop:
                        changed = True
                    else:
                        kept.append(item)
                if len(kept) != len(items):
                    doc[key] = kept
        if changed:
            conn.execute("UPDATE party SET ext_json=? WHERE id=?", (json.dumps(ext, sort_keys=True), pid))
            ext_n += 1
    return {"audit": audit_n, "party_ext": ext_n}


def run(db: Path, *, env=None, now: Optional[datetime] = None, drive=None) -> dict:
    env = dict(os.environ if env is None else env)
    db = Path(db).expanduser()
    requested = mode(env)
    if requested == "off":
        return {"mode": "off", "outcome": "disabled", "deleted": 0}

    run_id = bk._new_run()
    planned = plan(db, env, now)
    with bk._db(db) as conn:
        completed = _int(_meta(conn, COUNTER)) or 0
        previous = _int(_meta(conn, PREVIOUS))

    effective = requested
    forced = False
    if requested == "enforce" and completed < DRY_RUNS_REQUIRED:
        effective = "dry_run"
        forced = True

    candidates = planned["candidates"]
    over = candidates > MAX_CANDIDATES or (
        previous is not None and candidates > (2 * previous + 50)
    )
    if over:
        _audit(db, run_id, "failed", planned, effective)
        report = _public(planned, dry_run=True, deleted=0, outcome="aborted_threshold")
        report["mode"] = requested
        report["effective_mode"] = effective
        report["forced_dry_run"] = forced
        report["completed_nightly_runs"] = completed
        return report

    if effective == "dry_run" or candidates == 0:
        with bk._db(db, writable=True) as conn:
            _meta_set(conn, COUNTER, str(completed + 1))
            _meta_set(conn, PREVIOUS, str(candidates))
        outcome = "preview" if effective == "dry_run" else "skipped"
        _audit(db, run_id, outcome, planned, effective)
        report = _public(planned, dry_run=True, deleted=0, outcome=outcome)
        report["mode"] = requested
        report["effective_mode"] = effective
        report["forced_dry_run"] = forced
        report["completed_nightly_runs"] = completed + 1
        return report

    # enforce
    backup_env = dict(env)
    kind = "retention" if planned["crm"] else "snapshot"
    try:
        backed = bk.create_backup(db, env=backup_env, kind=kind, drive=drive, now=planned["now"])
    except Exception as exc:
        _audit(db, run_id, "failed", planned, "enforce")
        report = _public(planned, dry_run=False, deleted=0, outcome="backup_failed")
        report["mode"] = requested
        report["error"] = str(exc) if isinstance(exc, privacy.PrivacyError) else type(exc).__name__
        return report
    if not backed.get("complete"):
        _audit(db, run_id, "failed", planned, "enforce", backup_id=str(backed.get("run_id") or ""))
        report = _public(planned, dry_run=False, deleted=0, outcome="backup_failed")
        report["mode"] = requested
        return report
    backup_id = backed["run_id"]

    try:
        key = load_tombstone_key(_DbConn(db), env)
    except IngestError:
        key = None
    if not key:
        _audit(db, run_id, "failed", planned, "enforce", backup_id=backup_id)
        report = _public(planned, dry_run=False, deleted=0, outcome="tombstone_key_missing", backup_id=backup_id)
        report["mode"] = requested
        return report

    deleted = {"interaction": 0, "caller_index": 0, "crm_outbox": 0, "tombstones": 0}
    messages: list[tuple[str, str, str]] = []
    with bk._db(db, writable=True) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            for row in planned["crm"]:
                messages.append((row["provider"], row["channel"], row["provider_msg_id"] or ""))
                cur = conn.execute("DELETE FROM interaction WHERE id=?", (row["id"],))
                deleted["interaction"] += cur.rowcount
            for row in planned["index"]:
                messages.append((row["provider"], row["channel"], row["provider_msg_id"] or ""))
            for record in planned["outbox_drop"]:
                messages.append((
                    str(record.get("provider") or ""),
                    str(record.get("channel") or ""),
                    str(record.get("provider_msg_id") or ""),
                ))
            deleted["tombstones"] = _tombstone_messages(conn, key, messages)
            copies = _redact_retention_copies(conn, planned["crm"], planned["now"] - timedelta(days=180))
            deleted["audit_redacted"] = copies["audit"]
            deleted["party_ext_redacted"] = copies["party_ext"]
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            _audit(db, run_id, "failed", planned, "enforce", backup_id=backup_id)
            raise

    index = _index_path(env)
    if planned["index"] and index.is_file():
        src = sqlite3.connect(str(index), timeout=10)
        try:
            for row in planned["index"]:
                cur = src.execute(
                    "DELETE FROM interaction WHERE provider=? AND provider_msg_id=?",
                    (row["provider"], row["provider_msg_id"]),
                )
                deleted["caller_index"] += cur.rowcount
            src.commit()
        finally:
            src.close()

    outbox = _outbox_path(env)
    if planned["outbox_drop"] and outbox.is_file():
        _rewrite_outbox(outbox, planned["outbox_keep"])
        deleted["crm_outbox"] = len(planned["outbox_drop"])

    with bk._db(db, writable=True) as conn:
        _meta_set(conn, COUNTER, str(completed + 1))
        _meta_set(conn, PREVIOUS, str(candidates))
    _audit(db, run_id, "success", planned, "enforce", backup_id=backup_id, deleted=deleted["interaction"])
    report = _public(planned, dry_run=False, deleted=deleted, outcome="success", backup_id=backup_id)
    report["mode"] = requested
    report["effective_mode"] = "enforce"
    report["forced_dry_run"] = False
    report["completed_nightly_runs"] = completed + 1
    return report


class _DbConn:
    def __init__(self, path: Path):
        self.path = path
        self.conn = sqlite3.connect(str(path))
        self.conn.row_factory = sqlite3.Row

    def __del__(self):
        try:
            self.conn.close()
        except Exception:
            pass


def main(argv=None, env=None) -> int:
    env = os.environ if env is None else env
    parser = argparse.ArgumentParser(description="Nightly CRM retention. Default mode is off.")
    parser.add_argument("--db", default=str(default_db_path()))
    args = parser.parse_args(argv)
    try:
        result = run(Path(args.db), env=env)
    except privacy.PrivacyError as exc:
        print(json.dumps({"error": str(exc)}))
        return 1
    print(json.dumps(result, sort_keys=True, default=str))
    return 0 if result.get("outcome") not in ("backup_failed", "aborted_threshold", "tombstone_key_missing") else 1


if __name__ == "__main__":
    raise SystemExit(main())
