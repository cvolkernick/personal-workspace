"""Backup-before-purge for the caller index fallback (#1097 P2 PR 1).

Fixtures only. No network, no Bland API, no live index.
"""
import json
import os
import sqlite3
import stat
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import caller_context

ROOT = Path(caller_context.__file__).resolve().parent
NOW = datetime(2026, 12, 29, 18, 0, tzinfo=timezone.utc)
OLD = NOW - timedelta(days=181)
EDGE_OLD = NOW - timedelta(days=180, seconds=1)
FRESH = NOW - timedelta(days=179)
A = "+12075550100"
B = "+19045550199"


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    for key in (
        "CALLER_INDEX_PATH", "CALLER_INDEX_BACKUP_DIR", "CALLER_INDEX_PURGE_DRY_RUN",
        "CALLER_FORGET_DRY_RUN", "CRM_API_BASE", "CRM_API_TOKEN",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("BLAND_RELAY_STATE_DIR", str(tmp_path))


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def seed(store):
    rows = [
        ("bland", "old-a", A, "call", "inbound", "", "", "", "unknown", 0, iso(OLD)),
        ("bland", "edge-b", B, "call", "inbound", "", "", "", "unknown", 0, iso(EDGE_OLD)),
        ("bland", "fresh-a", A, "sms", "outbound", "", "", "", "unknown", 0, iso(FRESH)),
        ("bland", "fresh-b", B, "call", "inbound", "", "", "", "unknown", 0, iso(NOW)),
    ]
    store.add_many(rows)


def backups():
    directory = caller_context.backup_dir()
    if not directory.exists():
        return []
    return sorted(p for p in directory.iterdir() if p.name.endswith(".sqlite"))


def rows_in(path):
    conn = sqlite3.connect(str(path))
    try:
        return conn.execute("SELECT COUNT(*) FROM interaction").fetchone()[0]
    finally:
        conn.close()


def test_purge_backs_up_first_with_private_modes_and_checksum():
    store = caller_context.CallerIndex()
    seed(store)
    report = store.purge(NOW)
    assert report["candidates"] == 2
    assert report["deleted"] == 2
    assert report["skipped"] == ""
    assert store.count() == 2
    files = backups()
    assert len(files) == 1
    backup = files[0]
    assert report["backup"] == backup.name
    directory = backup.parent
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600
    # The backup holds the rows from before the delete.
    assert rows_in(backup) == 4
    sidecar = Path(str(backup) + ".sha256")
    assert sidecar.read_text().split()[0] == caller_context._sha256_file(backup)
    assert A.lstrip("+") not in backup.name and B.lstrip("+") not in backup.name
    store.close()


def test_purge_with_no_candidates_writes_no_backup():
    store = caller_context.CallerIndex()
    store.add_many([("bland", "fresh-a", A, "sms", "outbound", "", "", "", "unknown", 0, iso(FRESH))])
    report = store.purge(NOW)
    assert report["candidates"] == 0 and report["deleted"] == 0
    assert backups() == []
    store.close()


def test_purge_skipped_when_backup_fails(monkeypatch):
    store = caller_context.CallerIndex()
    seed(store)
    blocker = Path(os.environ["BLAND_RELAY_STATE_DIR"]) / "not-a-dir"
    blocker.write_text("x")
    monkeypatch.setenv("CALLER_INDEX_BACKUP_DIR", str(blocker))
    report = store.purge(NOW)
    assert report["skipped"] == "backup_failed"
    assert report["deleted"] == 0
    assert store.count() == 4
    store.close()


def test_purge_skipped_when_backup_dir_is_not_private(monkeypatch):
    store = caller_context.CallerIndex()
    seed(store)
    directory = Path(os.environ["BLAND_RELAY_STATE_DIR"]) / "open-backups"
    directory.mkdir()
    os.chmod(directory, 0o755)
    monkeypatch.setattr(caller_context.os, "chmod", lambda *a, **k: None)
    monkeypatch.setenv("CALLER_INDEX_BACKUP_DIR", str(directory))
    report = store.purge(NOW)
    assert report["skipped"] == "backup_failed"
    assert store.count() == 4
    store.close()


def test_purge_skipped_when_checksum_cannot_be_written(monkeypatch):
    store = caller_context.CallerIndex()
    seed(store)

    def boom(path):
        raise OSError("disk")

    monkeypatch.setattr(caller_context, "_sha256_file", boom)
    report = store.purge(NOW)
    assert report["skipped"] == "backup_failed"
    assert store.count() == 4
    assert backups() == []
    store.close()


def test_lookup_still_hides_old_rows_when_purge_is_skipped(monkeypatch):
    store = caller_context.CallerIndex()
    store.add_many([("bland", "old-a", A, "call", "inbound", "", "", "", "unknown", 0, iso(OLD))])
    monkeypatch.setattr(caller_context, "backup_index", lambda *a, **k: (_ for _ in ()).throw(caller_context.BackupError("x")))
    view = store.lookup(A, NOW)
    assert view is None
    assert store.count() == 1
    store.close()


def test_purge_dry_run_argument_and_env_delete_nothing(monkeypatch):
    store = caller_context.CallerIndex()
    seed(store)
    report = store.purge(NOW, dry_run=True)
    assert report["dry_run"] is True and report["skipped"] == "dry_run"
    assert report["candidates"] == 2 and report["deleted"] == 0
    monkeypatch.setenv("CALLER_INDEX_PURGE_DRY_RUN", "1")
    report = store.purge(NOW)
    assert report["skipped"] == "dry_run"
    assert store.count() == 4
    assert backups() == []
    store.close()


def test_forget_backs_up_before_delete_and_leaves_other_numbers():
    store = caller_context.CallerIndex()
    seed(store)
    assert store.forget("(207) 555-0100") == 2
    files = backups()
    assert len(files) == 1 and ".forget." in files[0].name
    assert rows_in(files[0]) == 4
    assert store.count() == 2
    conn = store.conn
    assert conn.execute("SELECT COUNT(*) FROM interaction WHERE phone = ?", (B,)).fetchone()[0] == 2
    store.close()


def test_forget_refused_when_backup_fails(monkeypatch):
    store = caller_context.CallerIndex()
    seed(store)
    blocker = Path(os.environ["BLAND_RELAY_STATE_DIR"]) / "not-a-dir"
    blocker.write_text("x")
    monkeypatch.setenv("CALLER_INDEX_BACKUP_DIR", str(blocker))
    with pytest.raises(caller_context.ForgetBackupError):
        store.forget(A)
    assert store.count() == 4
    store.close()


def test_forget_dry_run_reports_count_and_deletes_nothing(monkeypatch):
    store = caller_context.CallerIndex()
    seed(store)
    assert store.forget(A, dry_run=True) == 2
    monkeypatch.setenv("CALLER_FORGET_DRY_RUN", "1")
    assert store.forget(A) == 2
    assert store.count() == 4
    assert backups() == []
    store.close()


def test_forget_unknown_number_writes_no_backup():
    store = caller_context.CallerIndex()
    seed(store)
    assert store.forget("+12395550101") == 0
    assert store.forget("not a number") == 0
    assert backups() == []
    store.close()


def test_backup_includes_rows_still_in_wal():
    store = caller_context.CallerIndex()
    store.conn.execute("PRAGMA journal_mode = WAL")
    seed(store)
    dest, digest = caller_context.backup_index(store.conn, "manual", NOW)
    assert rows_in(dest) == 4
    assert digest == caller_context._sha256_file(dest)
    store.close()


def test_expire_backups_only_removes_own_old_files():
    directory = caller_context.backup_dir()
    directory.mkdir(parents=True)
    old_backup = directory / "caller_index.purge.old.sqlite"
    old_side = directory / "caller_index.purge.old.sqlite.sha256"
    other = directory / "store.json.bak"
    fresh = directory / "caller_index.purge.fresh.sqlite"
    for path in (old_backup, old_side, other, fresh):
        path.write_text("x")
    stale = (NOW - timedelta(days=31)).timestamp()
    for path in (old_backup, old_side, other):
        os.utime(path, (stale, stale))
    os.utime(fresh, (NOW.timestamp(), NOW.timestamp()))
    assert caller_context.expire_backups(directory, NOW) == 2
    assert not old_backup.exists() and not old_side.exists()
    assert other.exists() and fresh.exists()


def test_cli_dry_run_and_backup_only_change_nothing():
    store = caller_context.CallerIndex()
    seed(store)
    store.close()
    env = dict(os.environ)
    run = subprocess.run(
        [sys.executable, str(ROOT / "caller_context.py"), "--purge-dry-run"],
        capture_output=True, text=True, env=env, timeout=30,
    )
    assert run.returncode == 0, run.stderr
    report = json.loads(run.stdout)
    assert report["dry_run"] is True and report["deleted"] == 0
    assert A not in run.stdout and A.lstrip("+") not in run.stdout
    run = subprocess.run(
        [sys.executable, str(ROOT / "caller_context.py"), "--backup-only"],
        capture_output=True, text=True, env=env, timeout=30,
    )
    assert run.returncode == 0, run.stderr
    assert json.loads(run.stdout)["ok"] is True
    store = caller_context.CallerIndex()
    assert store.count() == 4
    store.close()
