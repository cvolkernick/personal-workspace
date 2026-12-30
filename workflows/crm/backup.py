"""Encrypted CRM backups and restore (#1097 PR 7). No deletion path."""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import sqlite3
import stat
import subprocess
import tarfile
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator, Optional

from workflows.crm import privacy
from workflows.crm.privacy import PrivacyError, RUN_RE
from workflows.crm.schema import default_db_path, privacy_mode, utc_now

FLAG = "CRM_P2_BACKUP"
RETENTION_DAYS = 30
BUNDLE = "bundle.tar.gpg"
MANIFEST = "manifest.json"
COMPLETE = "complete.json"
MAX_BUNDLE = 512 * 1024 * 1024

RELAY_FILES = (
    "crm_outbox.jsonl", "caller_index.sqlite", "first_contact_audit.jsonl",
    "sms_send_state.json", "meeting_attempts", "meeting_attempts.json",
    "meeting_attempts.jsonl", "turo_inbox.jsonl",
)
LEGACY_FILES = ("store.json", "vendors.json", "outreach_log.jsonl", "marketplace-outreach.json")


def enabled(env=None) -> bool:
    env = os.environ if env is None else env
    return str(env.get(FLAG, "")).strip().lower() in {"1", "on", "true"}


def _path(value: Any) -> Path:
    return Path(value).expanduser().absolute()


def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _json_bytes(value: Any) -> bytes:
    return (json.dumps(value, sort_keys=True, indent=2) + "\n").encode()


def _write_new(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.chmod(path, 0o600)


def _reserve(path: Path) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    os.close(fd)


def _regular(path: Path, private: bool = False) -> None:
    try:
        mode = path.lstat().st_mode
    except OSError:
        raise PrivacyError("required file is unavailable") from None
    if not stat.S_ISREG(mode):
        raise PrivacyError("required file is not a regular file")
    if private and mode & 0o077:
        raise PrivacyError("private file permissions are too broad")


def _private_dir(path: Path, create: bool = True) -> None:
    if create and not path.exists() and not path.is_symlink():
        path.mkdir(parents=True, mode=0o700)
    try:
        mode = path.lstat().st_mode
    except OSError:
        raise PrivacyError("private directory is unavailable") from None
    if not stat.S_ISDIR(mode) or mode & 0o077:
        raise PrivacyError("backup directory must be a private directory with mode 700")


@contextmanager
def _db(path: Path, writable: bool = False) -> Iterator[sqlite3.Connection]:
    _regular(path)
    uri = path.as_uri() + ("?mode=rw" if writable else "?mode=ro")
    conn = sqlite3.connect(uri, uri=True, isolation_level=None, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        yield conn
    finally:
        conn.close()


def _integrity(conn: sqlite3.Connection, crm: bool = True) -> None:
    try:
        rows = [r[0] for r in conn.execute("PRAGMA integrity_check")]
        if rows != ["ok"]:
            raise PrivacyError("database integrity check failed")
        if crm:
            if conn.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise PrivacyError("database foreign key check failed")
            if not privacy.table_exists(conn, "party"):
                raise PrivacyError("file is not a CRM database")
            privacy.ensure_audit_triggers(conn)
    except sqlite3.Error:
        raise PrivacyError("database integrity check failed") from None


def _snapshot(source: Path, dest: Path, crm: bool = True) -> None:
    _reserve(dest)
    with _db(source) as src:
        dst = sqlite3.connect(dest, isolation_level=None)
        try:
            src.backup(dst)
            dst.execute("PRAGMA journal_mode=DELETE")
            _integrity(dst, crm=crm)
        finally:
            dst.close()
    os.chmod(dest, 0o600)


def backup_root(env=None) -> Path:
    env = os.environ if env is None else env
    return _path(env.get("CRM_BACKUP_DIR") or Path.home() / ".local/share/panamerica-crm-backups")


def _stable_read(path: Path) -> bytes:
    _regular(path)
    with open(path, "rb") as f:
        before = os.fstat(f.fileno())
        data = f.read()
        after = os.fstat(f.fileno())
    current = path.stat()
    def sig(s):
        return (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns)
    if sig(before) != sig(after) or sig(after) != sig(current) or len(data) != after.st_size:
        raise PrivacyError("source file changed during backup; retry later")
    return data


def _tombstone_key(conn: sqlite3.Connection, env, required: bool = False) -> Optional[bytes]:
    from workflows.crm.ingest import IngestError, load_tombstone_key

    try:
        key = load_tombstone_key(SimpleNamespace(conn=conn), env)
    except IngestError:
        raise PrivacyError("tombstone key is unavailable") from None
    if required and not key:
        raise PrivacyError("tombstone key is required")
    return key


def minimize_first_contact(data: bytes, key: Optional[bytes]) -> bytes:
    """Return a new hash-and-timestamp-only audit copy. Never change the source."""
    out = []
    for line in data.splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except (ValueError, UnicodeDecodeError):
            raise PrivacyError("first-contact audit contains an unreadable row") from None
        if not isinstance(row, dict):
            raise PrivacyError("first-contact audit contains an unreadable row")
        at = row.get("at")
        parsed = privacy.parse_time(at)
        if parsed is None:
            raise PrivacyError("first-contact audit contains an unreadable timestamp")
        if (
            set(row) == {"hash", "at"}
            and isinstance(row["hash"], str)
            and re.fullmatch(r"[0-9a-f]{64}", row["hash"])
        ):
            digest = row["hash"]
        else:
            if not key:
                raise PrivacyError("tombstone key is required to minimize first-contact audit")
            subject = row.get("to") or row.get("phone") or row.get("num")
            if subject:
                from workflows.crm.ingest import tombstone_hmac

                digest = tombstone_hmac(key, "identity", str(subject))
            else:
                canonical = json.dumps(row, sort_keys=True, ensure_ascii=False).encode()
                digest = hmac.new(key, b"crm-p2:first-contact:" + canonical, hashlib.sha256).hexdigest()
        out.append(json.dumps({"hash": digest, "at": privacy.iso(parsed)}, sort_keys=True))
    return (("\n".join(out) + "\n") if out else "").encode()


def auxiliary_files(env=None, extra: Optional[list[Path]] = None) -> dict[str, Path]:
    env = os.environ if env is None else env
    relay = _path(env.get("BLAND_RELAY_STATE_DIR") or Path.home() / ".local/state/bland-relay")
    legacy = _path(env.get("CRM_BACKUP_LEGACY_DIR") or Path.home() / ".local/share/panamerica-roadside-crm")
    candidates: dict[str, Path] = {}
    for name in RELAY_FILES:
        candidates["relay/" + name] = relay / name
    for name in LEGACY_FILES:
        candidates["legacy/" + name] = legacy / name
    if env.get("CRM_OUTBOX_PATH"):
        candidates["relay/crm_outbox.jsonl"] = _path(env["CRM_OUTBOX_PATH"])
    if env.get("CALLER_INDEX_PATH"):
        candidates["relay/caller_index.sqlite"] = _path(env["CALLER_INDEX_PATH"])
    if env.get("FC_AUDIT_PATH"):
        candidates["relay/first_contact_audit.jsonl"] = _path(env["FC_AUDIT_PATH"])
    result = {name: p for name, p in candidates.items() if p.exists() or p.is_symlink()}
    protected = {
        _path(env[k]).resolve()
        for k in ("CRM_TOMBSTONE_KEY_FILE", "CRM_BACKUP_DRIVE_TOKEN_FILE")
        if env.get(k)
    }
    for index, raw in enumerate(extra or []):
        p = _path(raw)
        _regular(p)
        if p.resolve() in protected:
            raise PrivacyError("keys and credentials cannot be included in a backup")
        if p not in result.values():
            result[f"extra/{index}-{p.name}"] = p
    for p in result.values():
        _regular(p)
        if p.resolve() in protected:
            raise PrivacyError("keys and credentials cannot be included in a backup")
    return result


def _gpg(args: list[str], env=None) -> subprocess.CompletedProcess:
    gpg = shutil.which("gpg")
    if not gpg:
        raise PrivacyError("gpg is unavailable")
    process_env = dict(os.environ)
    home = (env or {}).get("CRM_BACKUP_GPG_HOME")
    command = [gpg, "--batch", "--no-tty"]
    if args and args[0] == "--homedir":
        command += args
    else:
        if home:
            command += ["--homedir", str(_path(home))]
        command += args
    try:
        result = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, env=process_env, timeout=120, check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise PrivacyError("gpg operation failed") from None
    if result.returncode != 0:
        raise PrivacyError("gpg operation failed")
    return result


def encrypt(source: Path, dest: Path, env) -> None:
    public = str(env.get("CRM_BACKUP_GPG_PUBLIC_KEY") or "").strip()
    if not public:
        raise PrivacyError("CRM_BACKUP_GPG_PUBLIC_KEY is required")
    public_path = _path(public)
    _regular(public_path)
    with tempfile.TemporaryDirectory(prefix="crm-gpg-") as home:
        os.chmod(home, 0o700)
        _gpg(["--homedir", home, "--import", str(public_path)])
        secret = _gpg(["--homedir", home, "--list-secret-keys", "--with-colons"]).stdout
        if b"sec:" in secret or b"ssb:" in secret:
            raise PrivacyError("backup encryption requires a public key only")
        listing = _gpg(["--homedir", home, "--with-colons", "--fingerprint", "--list-keys"]).stdout.decode()
        fingerprints = [line.split(":")[9] for line in listing.splitlines() if line.startswith("fpr:")]
        primary = sum(1 for line in listing.splitlines() if line.startswith("pub:"))
        if primary != 1 or not fingerprints:
            raise PrivacyError("backup encryption requires exactly one public key")
        _reserve(dest)
        # GPG writes the ciphertext; the reserved file guarantees exclusive creation.
        result = _gpg([
            "--homedir", home, "--trust-model", "always", "--recipient", fingerprints[0],
            "--encrypt", "--output", "-", str(source),
        ])
        ciphertext = result.stdout
        if not ciphertext:
            raise PrivacyError("gpg produced no ciphertext")
        with open(dest, "wb") as f:
            f.write(ciphertext)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(dest, 0o600)


def decrypt(source: Path, dest: Path, env) -> None:
    _reserve(dest)
    args = ["--pinentry-mode", "loopback", "--passphrase-file", "/dev/null",
            "--output", dest, "--decrypt", str(source)]
    # Use an existing output path; reserve already created it.
    args.insert(-2, "--yes")
    _gpg(args, env)
    os.chmod(dest, 0o600)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class DriveStore:
    """Create-only Google Drive storage in an existing private folder."""

    API = "https://www.googleapis.com/drive/v3"

    def __init__(self, env=None, opener=None):
        self.env = os.environ if env is None else env
        self.folder = str(self.env.get("CRM_BACKUP_DRIVE_FOLDER_ID") or "").strip()
        self.allowed = {
            x.strip().lower()
            for x in str(self.env.get("CRM_BACKUP_DRIVE_ALLOWED_PRINCIPALS") or "").split(",")
            if x.strip()
        }
        self.token_file = str(self.env.get("CRM_BACKUP_DRIVE_TOKEN_FILE") or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{10,200}", self.folder):
            raise PrivacyError("CRM_BACKUP_DRIVE_FOLDER_ID is required")
        if not self.allowed or not self.token_file:
            raise PrivacyError("Drive backup credentials and allowed principals are required")
        self.opener = opener or urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
        self.token = ""

    def _request(self, method: str, url: str, data: Optional[bytes] = None,
                 headers: Optional[dict] = None, auth: bool = True):
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme != "https" or parsed.netloc not in ("www.googleapis.com", "oauth2.googleapis.com"):
            raise PrivacyError("unexpected Drive endpoint")
        h = dict(headers or {})
        if auth:
            h["Authorization"] = "Bearer " + self.token
        req = urllib.request.Request(url, data=data, headers=h, method=method)
        try:
            with self.opener.open(req, timeout=60) as response:
                body = response.read(MAX_BUNDLE + 1)
                if len(body) > MAX_BUNDLE:
                    raise PrivacyError("Drive response is too large")
                return body, response.headers
        except (urllib.error.URLError, OSError):
            raise PrivacyError("Drive backup request failed") from None

    def _get(self, url: str) -> dict:
        body, _ = self._request("GET", url)
        try:
            data = json.loads(body)
        except ValueError:
            raise PrivacyError("invalid Drive response") from None
        if not isinstance(data, dict):
            raise PrivacyError("invalid Drive response")
        return data

    def check(self) -> None:
        if not self.token:
            p = _path(self.token_file)
            _regular(p, private=True)
            try:
                creds = json.loads(p.read_text())
                form = urllib.parse.urlencode({
                    "grant_type": "refresh_token",
                    "refresh_token": creds["refresh_token"],
                    "client_id": creds["client_id"],
                    "client_secret": creds["client_secret"],
                }).encode()
            except (ValueError, KeyError, TypeError):
                raise PrivacyError("invalid Drive credential file") from None
            body, _ = self._request("POST", "https://oauth2.googleapis.com/token", form,
                                    {"Content-Type": "application/x-www-form-urlencoded"}, auth=False)
            try:
                self.token = json.loads(body)["access_token"]
            except (ValueError, KeyError, TypeError):
                raise PrivacyError("Drive authorization failed") from None
        query = urllib.parse.urlencode({
            "supportsAllDrives": "true",
            "fields": "id,mimeType,trashed",
        })
        folder = self._get(f"{self.API}/files/{self.folder}?{query}")
        if (
            folder.get("id") != self.folder
            or folder.get("mimeType") != "application/vnd.google-apps.folder"
            or folder.get("trashed")
        ):
            raise PrivacyError("configured Drive backup folder is unavailable")
        self._permissions(self.folder)

    def _permissions(self, file_id: str) -> None:
        permissions = []
        page = ""
        while True:
            params = {
                "supportsAllDrives": "true",
                "fields": "permissions(type,role,emailAddress),nextPageToken",
                "pageSize": "100",
            }
            if page:
                params["pageToken"] = page
            data = self._get(f"{self.API}/files/{file_id}/permissions?{urllib.parse.urlencode(params)}")
            if not isinstance(data.get("permissions"), list):
                raise PrivacyError("Drive permissions could not be verified")
            permissions.extend(data["permissions"])
            page = data.get("nextPageToken") or ""
            if not page:
                break
        if not permissions:
            raise PrivacyError("Drive permissions could not be verified")
        for p in permissions:
            if (
                p.get("type") != "user"
                or str(p.get("emailAddress") or "").lower() not in self.allowed
            ):
                raise PrivacyError("Drive backup folder is not restricted to allowed users")

    def put(self, run_id: str, name: str, path: Path) -> str:
        size = path.stat().st_size
        if size > MAX_BUNDLE:
            raise PrivacyError("backup file is too large")
        metadata = {
            "name": f"{run_id}--{name}",
            "parents": [self.folder],
            "appProperties": {"crm_backup_run": run_id, "sha256": _sha(path)},
        }
        _, headers = self._request(
            "POST",
            "https://www.googleapis.com/upload/drive/v3/files?uploadType=resumable&supportsAllDrives=true&fields=id,parents",
            json.dumps(metadata).encode(),
            {
                "Content-Type": "application/json",
                "X-Upload-Content-Type": "application/octet-stream",
                "X-Upload-Content-Length": str(size),
            },
        )
        location = headers.get("Location") if headers is not None else None
        if not location:
            raise PrivacyError("Drive did not start the upload")
        body, _ = self._request("PUT", location, path.read_bytes(),
                                {"Content-Type": "application/octet-stream"})
        try:
            data = json.loads(body)
            file_id = data["id"]
        except (ValueError, KeyError, TypeError):
            raise PrivacyError("invalid Drive upload response") from None
        if not isinstance(file_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", file_id):
            raise PrivacyError("invalid Drive file id")
        if data.get("parents") != [self.folder]:
            raise PrivacyError("Drive upload is in the wrong folder")
        self._permissions(file_id)
        return file_id

    def digest(self, file_id: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9_-]+", file_id):
            raise PrivacyError("invalid Drive file id")
        body, _ = self._request(
            "GET", f"{self.API}/files/{file_id}?alt=media&supportsAllDrives=true"
        )
        return hashlib.sha256(body).hexdigest()


def _new_run() -> str:
    return "run-" + secrets.token_hex(16)


def _audit_db(db: Path, **kw) -> None:
    with _db(db, writable=True) as conn:
        privacy.write_audit(conn, **kw)


def _count(selection: dict) -> int:
    return sum(len(v) for v in selection["selected"].values())


def create_backup(
    db: Path,
    *,
    env=None,
    kind: str = "snapshot",
    contact_id: str = "",
    drive=None,
    extra: Optional[list[Path]] = None,
    now: Optional[datetime] = None,
) -> dict:
    env = os.environ if env is None else env
    db = _path(db)
    run_id = _new_run()
    if not enabled(env):
        raise PrivacyError("CRM backup is disabled")
    _regular(db)
    _audit_db(db, run_id=run_id, operation="backup", outcome="started")
    root = backup_root(env)
    run_dir = root / run_id
    try:
        _private_dir(root)
        if drive is None:
            drive = DriveStore(env)
        drive.check()
        with tempfile.TemporaryDirectory(prefix=".work-", dir=root) as work_name:
            work = Path(work_name)
            os.chmod(work, 0o700)
            snapshot = work / "crm.db"
            _snapshot(db, snapshot)
            with _db(snapshot) as conn:
                selection = privacy.select(conn, kind, contact_id, now)
                auxiliary = auxiliary_files(env, extra)
                key = _tombstone_key(
                    conn, env, required="relay/first_contact_audit.jsonl" in auxiliary
                )
            if kind in ("retention", "forget") and _count(selection) == 0:
                _audit_db(db, run_id=run_id, operation="backup", outcome="skipped",
                          cutoff=selection["cutoff"])
                return {"run_id": run_id, "skipped": True, "reason": "no candidates"}

            entries: dict[str, Path] = {"crm.db": snapshot}
            file_meta: dict[str, dict] = {}
            for index, (name, source) in enumerate(sorted(auxiliary.items())):
                dest = work / f"aux-{index}"
                if name == "relay/first_contact_audit.jsonl":
                    _write_new(dest, minimize_first_contact(_stable_read(source), key))
                    file_kind = "first_contact"
                elif source.suffix.lower() in (".sqlite", ".sqlite3", ".db"):
                    _snapshot(source, dest, crm=False)
                    file_kind = "sqlite"
                else:
                    data = _stable_read(source)
                    _write_new(dest, data)
                    file_kind = "file"
                entries[name] = dest
                file_meta[name] = {"source": str(source), "kind": file_kind}

            inner = {
                "version": 1,
                "run_id": run_id,
                "created_at": utc_now(),
                "selection": selection,
                "files": {},
            }
            for name, path in entries.items():
                inner["files"][name] = {
                    "sha256": _sha(path),
                    "size": path.stat().st_size,
                    **file_meta.get(name, {"kind": "crm"}),
                }
            inner_path = work / "inner.json"
            _write_new(inner_path, _json_bytes(inner))
            archive = work / "bundle.tar"
            fd = os.open(archive, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as f:
                with tarfile.open(fileobj=f, mode="w") as tar:
                    tar.add(inner_path, arcname="inner.json", recursive=False)
                    for name, path in entries.items():
                        tar.add(path, arcname=name, recursive=False)

            run_dir.mkdir(mode=0o700, exist_ok=False)
            encrypted = run_dir / BUNDLE
            encrypt(archive, encrypted, env)
            created = datetime.now(timezone.utc)
            manifest = {
                "version": 1,
                "run_id": run_id,
                "created_at": privacy.iso(created),
                "retain_until": privacy.iso(created + timedelta(days=RETENTION_DAYS)),
                "retention_days": RETENTION_DAYS,
                "files": {
                    BUNDLE: {"sha256": _sha(encrypted), "size": encrypted.stat().st_size}
                },
            }
            _write_new(run_dir / MANIFEST, _json_bytes(manifest))
            _verify_local(run_dir, require_complete=False)
            remote = {}
            for name in (BUNDLE, MANIFEST):
                path = run_dir / name
                expected = _sha(path)
                remote[name] = drive.put(run_id, name, path)
                if drive.digest(remote[name]) != expected:
                    raise PrivacyError("Drive backup checksum mismatch")
            _verify_local(run_dir, require_complete=False)
            report = privacy.public_report(selection)
            counts = {
                "files": len(entries),
                "held_contacts": len(selection["held"]),
                "skipped": selection["skipped"],
                "unparseable": len(selection["unparseable"]),
            }
            # Audit before marking the bundle complete, so a caller never receives
            # a successful backup whose audit record is missing.
            _audit_db(db, run_id=run_id, operation="backup", outcome="success",
                      cutoff=selection["cutoff"], counts={**counts, **report["counts"]},
                      ids=report["ids"], backup_id=run_id)
            _write_new(run_dir / COMPLETE, _json_bytes({
                "run_id": run_id,
                "manifest_sha256": _sha(run_dir / MANIFEST),
                "drive": remote,
            }))
            return {
                "run_id": run_id,
                "complete": True,
                "local": str(run_dir),
                "sha256": manifest["files"][BUNDLE]["sha256"],
                "files": len(entries),
                "offsite_verified": True,
            }
    except Exception as exc:
        try:
            _audit_db(db, run_id=run_id, operation="backup", outcome="failed")
        except Exception:
            pass
        if isinstance(exc, PrivacyError):
            raise
        raise PrivacyError("backup failed: " + type(exc).__name__) from None


def _read_json(path: Path) -> dict:
    _regular(path, private=True)
    try:
        data = json.loads(path.read_text())
    except ValueError:
        raise PrivacyError("invalid backup manifest") from None
    if not isinstance(data, dict):
        raise PrivacyError("invalid backup manifest")
    return data


def _verify_local(run_dir: Path, require_complete: bool = True) -> dict:
    _private_dir(run_dir, create=False)
    manifest = _read_json(run_dir / MANIFEST)
    if manifest.get("version") != 1 or manifest.get("run_id") != run_dir.name:
        raise PrivacyError("backup manifest does not match its run")
    if not RUN_RE.fullmatch(run_dir.name):
        raise PrivacyError("invalid backup run id")
    encrypted = run_dir / BUNDLE
    _regular(encrypted, private=True)
    expected = (manifest.get("files") or {}).get(BUNDLE) or {}
    if expected.get("sha256") != _sha(encrypted) or expected.get("size") != encrypted.stat().st_size:
        raise PrivacyError("local backup checksum mismatch")
    if require_complete:
        complete = _read_json(run_dir / COMPLETE)
        if (
            complete.get("run_id") != run_dir.name
            or complete.get("manifest_sha256") != _sha(run_dir / MANIFEST)
            or set((complete.get("drive") or {})) != {BUNDLE, MANIFEST}
        ):
            raise PrivacyError("backup completion record is invalid")
    return manifest


@contextmanager
def open_backup(run_dir: Path, env=None, drive=None, verify_remote: bool = False):
    env = os.environ if env is None else env
    run_dir = _path(run_dir)
    _verify_local(run_dir)
    if verify_remote:
        drive = drive or DriveStore(env)
        drive.check()
        complete = _read_json(run_dir / COMPLETE)
        for name in (BUNDLE, MANIFEST):
            if drive.digest(complete["drive"][name]) != _sha(run_dir / name):
                raise PrivacyError("Drive backup checksum mismatch")
    with tempfile.TemporaryDirectory(prefix="crm-restore-") as tmp:
        work = Path(tmp)
        os.chmod(work, 0o700)
        archive = work / "bundle.tar"
        decrypt(run_dir / BUNDLE, archive, env)
        extracted = work / "data"
        extracted.mkdir(mode=0o700)
        paths: dict[str, Path] = {}
        try:
            with tarfile.open(archive, "r:") as tar:
                total = 0
                for index, member in enumerate(tar):
                    name = member.name
                    parts = Path(name).parts
                    if (
                        not member.isfile() or name.startswith("/") or ".." in parts
                        or "\\" in name or name in paths
                    ):
                        raise PrivacyError("unsafe backup archive entry")
                    total += member.size
                    if total > MAX_BUNDLE:
                        raise PrivacyError("backup archive is too large")
                    source = tar.extractfile(member)
                    if source is None:
                        raise PrivacyError("unreadable backup archive")
                    dest = extracted / str(index)
                    fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                    with os.fdopen(fd, "wb") as out:
                        shutil.copyfileobj(source, out)
                    paths[name] = dest
        except (tarfile.TarError, OSError):
            raise PrivacyError("unreadable backup archive") from None
        if "inner.json" not in paths:
            raise PrivacyError("backup has no internal manifest")
        inner = _read_json(paths["inner.json"])
        files = inner.get("files")
        if inner.get("run_id") != run_dir.name or not isinstance(files, dict) or "crm.db" not in files:
            raise PrivacyError("invalid internal backup manifest")
        if set(paths) != set(files) | {"inner.json"}:
            raise PrivacyError("backup archive contents do not match manifest")
        for name, meta in files.items():
            if _sha(paths[name]) != meta.get("sha256") or paths[name].stat().st_size != meta.get("size"):
                raise PrivacyError("decrypted backup checksum mismatch")
            if name == "crm.db" or meta.get("kind") == "sqlite":
                with _db(paths[name]) as conn:
                    _integrity(conn, crm=name == "crm.db")
        yield inner, {name: paths[name] for name in files}, work


ORDER = (
    "party", "party_tag", "identity", "identity_tag", "vehicle", "interaction",
    "task", "note", "suppression", "credential", "audit", "intake_folder",
    "outbox", "alert", "sms_day", "schema_meta", "tombstone", "privacy_audit",
)


def _columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')]


def _primary(conn: sqlite3.Connection, table: str) -> list[str]:
    rows = list(conn.execute(f'PRAGMA table_info("{table}")'))
    return [r[1] for r in sorted(rows, key=lambda r: r[5]) if r[5]]


def _insert(conn: sqlite3.Connection, table: str, row: dict) -> None:
    columns = list(row)
    names = ",".join('"' + c.replace('"', '""') + '"' for c in columns)
    marks = ",".join("?" for _ in columns)
    conn.execute(f'INSERT INTO "{table}" ({names}) VALUES ({marks})', [row[c] for c in columns])


def _get(conn: sqlite3.Connection, table: str, key) -> Optional[dict]:
    pk = _primary(conn, table)
    values = key if isinstance(key, list) else [key]
    if len(pk) != len(values):
        raise PrivacyError("invalid restore selection")
    where = " AND ".join(f'"{c}"=?' for c in pk)
    row = conn.execute(f'SELECT * FROM "{table}" WHERE {where}', values).fetchone()
    return dict(row) if row is not None else None


class _Blocks:
    def __init__(self, connections: list[sqlite3.Connection], env):
        from workflows.crm.ingest import tombstone_hmac

        self.hash = tombstone_hmac
        self.tombstones: dict[tuple, dict] = {}
        for conn in connections:
            for row in conn.execute("SELECT * FROM tombstone"):
                self.tombstones.setdefault((row["kind"], row["hmac"]), dict(row))
        self.marks = set(self.tombstones)
        self.key = None
        if self.tombstones:
            # Prefer the current database's key configuration.
            self.key = _tombstone_key(connections[0], env, required=True)

    def identity(self, value: str) -> bool:
        # Identity tombstones mean the contact was forgotten. Opt-out and
        # do-not-contact tombstones remain in force as contact restrictions.
        return bool(value and self.key and ("identity", self.hash(self.key, "identity", value)) in self.marks)

    def message(self, value: Any) -> bool:
        if not value or not self.key:
            return False
        text = str(value)
        aliases = {text}
        if text.startswith("gmail:"):
            aliases.add("gmail:" + text[6:])
            aliases.add(text[6:])
        return any(("message", self.hash(self.key, "message", a)) in self.marks for a in aliases)

    def parties(self, conn: sqlite3.Connection) -> set[str]:
        blocked = set()
        for row in conn.execute("SELECT party_id, kind, value_norm FROM identity"):
            if row["kind"] in ("phone", "email") and self.identity(row["value_norm"]):
                blocked.add(row["party_id"])
        graph = privacy.merge_links(conn)
        expanded = set(blocked)
        for pid in blocked:
            expanded.update(privacy.connected(graph, pid))
        return expanded


def _merge_tombstones(conn: sqlite3.Connection, blocks: _Blocks) -> None:
    for row in blocks.tombstones.values():
        conn.execute(
            "INSERT OR IGNORE INTO tombstone(kind,hmac,created_at,reason) VALUES (?,?,?,?)",
            (row["kind"], row["hmac"], row["created_at"], row["reason"]),
        )


def _merge_suppressions(conn: sqlite3.Connection, source: sqlite3.Connection) -> None:
    for row in source.execute("SELECT * FROM suppression"):
        conn.execute(
            "INSERT OR IGNORE INTO suppression(key_norm,reason,at,by_seat) VALUES (?,?,?,?)",
            (row["key_norm"], row["reason"], row["at"], row["by_seat"]),
        )


def _merge_privacy_audit(conn: sqlite3.Connection, source: sqlite3.Connection) -> None:
    fields = [c for c in _columns(conn, "privacy_audit") if c != "id"]

    def values(row):
        return tuple(row[f] for f in fields)

    existing = {}
    for row in conn.execute("SELECT * FROM privacy_audit"):
        v = values(row)
        existing[v] = existing.get(v, 0) + 1
    seen: dict[tuple, int] = {}
    for row in source.execute("SELECT * FROM privacy_audit ORDER BY id"):
        v = values(row)
        seen[v] = seen.get(v, 0) + 1
        if seen[v] > existing.get(v, 0):
            _insert(conn, "privacy_audit", dict(zip(fields, v)))


def _rebuild_fts(conn: sqlite3.Connection) -> None:
    # This index exists only in the private recovery file.
    conn.execute("DELETE FROM party_fts")
    for (pid,) in conn.execute("SELECT id FROM party").fetchall():
        row = conn.execute("SELECT * FROM party WHERE id=?", (pid,)).fetchone()
        tags = " ".join(r[0] for r in conn.execute(
            "SELECT tag FROM party_tag WHERE party_id=? ORDER BY tag", (pid,)))
        notes = " ".join(r[0] for r in conn.execute(
            "SELECT body FROM note WHERE party_id=? AND archived=0", (pid,)))
        vehicles = " ".join(
            " ".join(str(r[k] or "") for k in ("year", "make", "model", "vin"))
            for r in conn.execute("SELECT * FROM vehicle WHERE party_id=?", (pid,))
        )
        identities = " ".join(
            v for r in conn.execute("SELECT value_norm,value_raw FROM identity WHERE party_id=?", (pid,))
            for v in (r[0], r[1]) if v
        )
        conn.execute(
            """INSERT INTO party_fts(party_id,display_name,org_name,tags,notes,vehicle,identities)
               VALUES (?,?,?,?,?,?,?)""",
            (pid, row["display_name"], row["org_name"], tags, notes, vehicles, identities),
        )


def _partial(current: Path, backup: Path, output: Path, inner: dict, env) -> dict:
    _snapshot(current, output)
    inserted: dict[str, int] = {}
    skipped = 0
    with _db(output, writable=True) as dst, _db(backup) as src:
        blocks = _Blocks([dst, src], env)
        blocked = blocks.parties(src)
        selection = inner["selection"]
        kind = selection["kind"]
        selected_tables = selection["selected"]
        dst.execute("BEGIN IMMEDIATE")
        try:
            for table in ORDER:
                if kind == "snapshot":
                    if table not in ("party", "party_tag", "identity", "identity_tag", "interaction", "task", "note"):
                        continue
                    rows = [dict(r) for r in src.execute(f'SELECT * FROM "{table}"')]
                else:
                    rows = []
                    for key in selected_tables.get(table, []):
                        row = _get(src, table, key)
                        if row is None:
                            raise PrivacyError("selected row is missing from backup")
                        rows.append(row)
                for row in rows:
                    pk = [row[c] for c in _primary(dst, table)]
                    key = pk[0] if len(pk) == 1 else pk
                    if _get(dst, table, key) is not None:
                        skipped += 1
                        continue
                    pid = row.get("id") if table == "party" else row.get("party_id")
                    if table == "identity_tag":
                        ident = dst.execute("SELECT party_id FROM identity WHERE id=?", (row["identity_id"],)).fetchone()
                        owner = src.execute("SELECT party_id FROM identity WHERE id=?", (row["identity_id"],)).fetchone()
                        pid = (owner or ident or {"party_id": None})["party_id"]
                    deny = pid in blocked if pid else False
                    if table == "interaction":
                        deny = deny or blocks.message(row.get("provider_msg_id"))
                        for field in ("from_addr", "to_addr"):
                            address = row.get(field) or ""
                            if address and blocks.identity(address):
                                deny = True
                    if table == "identity" and row.get("kind") in ("phone", "email"):
                        deny = deny or blocks.identity(row["value_norm"])
                    if deny:
                        skipped += 1
                        continue
                    if pid and table != "party":
                        if dst.execute("SELECT 1 FROM party WHERE id=?", (pid,)).fetchone() is None:
                            skipped += 1
                            continue
                    if table == "identity_tag":
                        if dst.execute("SELECT 1 FROM identity WHERE id=?", (row["identity_id"],)).fetchone() is None:
                            skipped += 1
                            continue
                    if set(row) != set(_columns(dst, table)):
                        raise PrivacyError("backup and current database schemas differ")
                    _insert(dst, table, row)
                    inserted[table] = inserted.get(table, 0) + 1
            _merge_tombstones(dst, blocks)
            _merge_suppressions(dst, src)
            _merge_privacy_audit(dst, src)
            _rebuild_fts(dst)
            dst.execute("COMMIT")
        except Exception:
            dst.execute("ROLLBACK")
            raise
        _integrity(dst)
    return {**inserted, "skipped": skipped, "tombstones": len(blocks.tombstones)}


def _full_copy(current: Path, backup: Path, output: Path, env) -> dict:
    """Build a new recovery database; never delete rows from an existing database."""
    with _db(backup) as src, _db(current) as cur:
        blocks = _Blocks([cur, src], env)
        blocked = blocks.parties(src)
        _reserve(output)
        dst = sqlite3.connect(output, isolation_level=None)
        dst.row_factory = sqlite3.Row
        inserted: dict[str, int] = {}
        skipped = 0
        try:
            dst.execute("PRAGMA foreign_keys=OFF")
            src_tables = {
                r[0] for r in src.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                )
            }
            cur_tables = {
                r[0] for r in cur.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                )
            }
            if src_tables != cur_tables:
                raise PrivacyError("backup and current database schemas differ")
            for table in ORDER:
                if _columns(src, table) != _columns(cur, table):
                    raise PrivacyError("backup and current database schemas differ")
            objects = list(src.execute(
                "SELECT type,name,tbl_name,sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY rowid"
            ))
            shadow = {r["name"] for r in objects if r["name"].startswith("party_fts_")}
            dst.execute("BEGIN IMMEDIATE")
            for obj in objects:
                if obj["type"] == "table" and obj["name"] not in shadow and not obj["name"].startswith("sqlite_"):
                    dst.execute(obj["sql"])
            kept_entities: dict[str, set[str]] = {}
            removed_entities: set[tuple[str, str]] = {("party", p) for p in blocked}
            kept_identities: set[str] = set()
            for table in ORDER:
                # Current credentials preserve revocations and later rotations.
                if table == "credential":
                    rows = [dict(r) for r in cur.execute("SELECT * FROM credential")]
                else:
                    rows = [dict(r) for r in src.execute(f'SELECT * FROM "{table}"')]
                for row in rows:
                    deny = False
                    if table == "party":
                        deny = row["id"] in blocked
                    elif table in ("party_tag", "identity", "interaction", "task", "note"):
                        deny = row["party_id"] in blocked
                    elif table == "identity_tag":
                        deny = row["identity_id"] not in kept_identities
                    elif table == "audit":
                        deny = (row["entity"], row["entity_id"]) in removed_entities
                    if table == "interaction" and not deny:
                        deny = blocks.message(row.get("provider_msg_id"))
                        deny = deny or any(
                            blocks.identity(row.get(f) or "") for f in ("from_addr", "to_addr")
                        )
                    if table == "identity" and row.get("kind") in ("phone", "email"):
                        deny = deny or blocks.identity(row["value_norm"])
                    if deny:
                        skipped += 1
                        if "id" in row:
                            singular = {"interaction": "interaction", "identity": "identity",
                                        "task": "task", "note": "note"}.get(table, table)
                            removed_entities.add((singular, row["id"]))
                        continue
                    _insert(dst, table, row)
                    inserted[table] = inserted.get(table, 0) + 1
                    if table == "identity":
                        kept_identities.add(row["id"])
            _merge_tombstones(dst, blocks)
            _merge_suppressions(dst, cur)
            _merge_privacy_audit(dst, cur)
            _rebuild_fts(dst)
            for obj in objects:
                if obj["type"] != "table" and obj["tbl_name"] not in shadow:
                    dst.execute(obj["sql"])
            dst.execute("COMMIT")
            dst.execute("PRAGMA foreign_keys=ON")
            _integrity(dst)
        finally:
            dst.close()
    return {**inserted, "skipped": skipped, "tombstones": len(blocks.tombstones)}


def _assert_restore_modes(env) -> None:
    # Reject even unknown nonempty values rather than treating them as off.
    for name in ("CRM_RETENTION_MODE", "CRM_FORGET_MODE"):
        value = str(env.get(name, "") or "").strip().lower()
        if value not in ("", "off"):
            raise PrivacyError("retention and forget modes must be off before restore")
        if privacy_mode(name, env) != "off":
            raise PrivacyError("retention and forget modes must be off before restore")


def _copy_new(source: Path, dest: Path) -> None:
    fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as out, open(source, "rb") as src:
        shutil.copyfileobj(src, out)
        out.flush()
        os.fsync(out.fileno())


def restore(
    db: Path,
    run_dir: Path,
    *,
    env=None,
    output: Optional[Path] = None,
    full: bool = False,
    apply: bool = False,
    replace_live: bool = False,
    writers_stopped: bool = False,
    preservation_db: Optional[Path] = None,
    drive=None,
) -> dict:
    env = os.environ if env is None else env
    db = _path(db)
    run_dir = _path(run_dir)
    _assert_restore_modes(env)
    if replace_live and (not full or not writers_stopped):
        raise PrivacyError("live full restore requires confirmation that all writers are stopped")
    if preservation_db is not None and not full:
        raise PrivacyError("a preservation database is only used for full restore")
    if not apply:
        with open_backup(run_dir, env) as (inner, _, _):
            return {
                "dry_run": True,
                "mode": "full" if full else "per-run",
                "backup_id": inner["run_id"],
                "counts": privacy.public_report(inner["selection"])["counts"],
                "files": len(inner["files"]),
            }
    if not enabled(env):
        raise PrivacyError("CRM backup and restore are disabled")
    if replace_live:
        if output is not None:
            raise PrivacyError("choose either a separate output or live replacement")
        target = db
    else:
        if output is None:
            raise PrivacyError("restore requires a separate output file")
        target = _path(output)
        aux_dir = Path(str(target) + ".files")
        export_file = Path(str(target) + ".store.json")
        if any(p.exists() or p.is_symlink() for p in (target, aux_dir, export_file)):
            raise PrivacyError("restore output already exists")
        if target.resolve() == db.resolve():
            raise PrivacyError("restore output must be separate from the current database")
        if run_dir.resolve() in target.resolve().parents:
            raise PrivacyError("restore output cannot be inside a backup")

    audit_db = _path(preservation_db) if preservation_db is not None else db
    run_id = _new_run()
    operation = "restore_full" if full else "restore"
    created: list[Path] = []
    try:
        _audit_db(audit_db, run_id=run_id, operation=operation, outcome="started",
                  backup_id=run_dir.name)
        safety = None
        if replace_live:
            if preservation_db is not None:
                # The original live database is retained locally when replaced.
                safety = create_backup(audit_db, env=env, drive=drive)
            else:
                safety = create_backup(db, env=env, drive=drive)
        with open_backup(run_dir, env) as (inner, paths, work):
            prepared = work / "restored.db"
            if full:
                counts = _full_copy(audit_db, paths["crm.db"], prepared, env)
            else:
                counts = _partial(db, paths["crm.db"], prepared, inner, env)

            with _db(audit_db) as current, _db(prepared, writable=True) as dst:
                dst.execute("BEGIN IMMEDIATE")
                try:
                    _merge_tombstones(dst, _Blocks([current, dst], env))
                    _merge_suppressions(dst, current)
                    _merge_privacy_audit(dst, current)
                    privacy.write_audit(
                        dst, run_id=run_id, operation=operation, outcome="success",
                        counts={k: v for k, v in counts.items() if k in privacy.TABLES or k in ("skipped", "tombstones")},
                        backup_id=inner["run_id"],
                    )
                    dst.execute("COMMIT")
                except Exception:
                    dst.execute("ROLLBACK")
                    raise
                _integrity(dst)

            result = {
                "dry_run": False,
                "mode": "full" if full else "per-run",
                "backup_id": inner["run_id"],
                "counts": counts,
                "output": str(target),
            }
            export_path = ""
            with _db(audit_db) as current:
                row = current.execute("SELECT value FROM schema_meta WHERE key='export_path'").fetchone()
                until = current.execute("SELECT value FROM schema_meta WHERE key='export_until'").fetchone()
                if row and row[0] and until and until[0] and utc_now() <= until[0]:
                    export_path = str(row[0])

            aux_dir = (
                Path(str(db) + f".recovered-{run_id}")
                if replace_live else Path(str(target) + ".files")
            )
            aux_dir.mkdir(mode=0o700, exist_ok=False)
            created.append(aux_dir)
            for name in inner["files"]:
                if name == "crm.db":
                    continue
                dest = aux_dir / name
                dest.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
                if dest.parent != aux_dir:
                    os.chmod(dest.parent, 0o700)
                _copy_new(paths[name], dest)
            result["auxiliary_output"] = str(aux_dir)

            from workflows.crm.export import write_export

            if replace_live:
                if preservation_db is not None:
                    # Preserve a corrupted live database and its WAL files.
                    preserved = Path(str(db) + f".corrupt-{run_id}")
                    preserved.mkdir(mode=0o700, exist_ok=False)
                    for suffix in ("", "-wal", "-shm", "-journal"):
                        source = Path(str(db) + suffix)
                        if source.exists() or source.is_symlink():
                            os.replace(source, preserved / source.name)
                    _copy_new(prepared, db)
                    result["preserved_corrupt_database"] = str(preserved)
                else:
                    with _db(prepared) as src, _db(db, writable=True) as dst:
                        src.backup(dst)
                result["safety_backup_id"] = safety["run_id"]
                export_path = str(env.get("CRM_BACKUP_EXPORT_PATH") or export_path)
                if export_path:
                    with _db(target) as conn:
                        write_export(conn, _path(export_path))
            else:
                _copy_new(prepared, target)
                created.append(target)
                if not full:
                    separate_export = Path(str(target) + ".store.json")
                    with _db(target) as conn:
                        write_export(conn, separate_export)
                    created.append(separate_export)
                    result["export"] = str(separate_export)
                _audit_db(
                    db, run_id=run_id, operation=operation, outcome="success",
                    counts=counts, backup_id=inner["run_id"],
                )
            return result
    except Exception as exc:
        if not replace_live:
            for p in reversed(created):
                if p.is_dir():
                    shutil.rmtree(p, ignore_errors=True)
                elif p.exists():
                    p.unlink()
        try:
            _audit_db(audit_db, run_id=run_id, operation=operation, outcome="failed",
                      backup_id=run_dir.name)
        except Exception:
            pass
        if isinstance(exc, PrivacyError):
            raise
        raise PrivacyError("restore failed: " + type(exc).__name__) from None


def file_report(files: dict[str, Path]) -> dict:
    """Aggregate auxiliary file counts without exposing content or filenames."""
    result: dict[str, dict[str, int]] = {}
    for index, (name, path) in enumerate(sorted(files.items()), 1):
        label = name if not name.startswith("extra/") else f"extra/{index}"
        if path.suffix.lower() in (".sqlite", ".sqlite3", ".db"):
            with _db(path) as conn:
                total = 0
                for (table,) in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                ).fetchall():
                    quoted = table.replace('"', '""')
                    total += conn.execute(f'SELECT count(*) FROM "{quoted}"').fetchone()[0]
                result[label] = {"rows": total, "unparseable": 0}
        elif path.suffix.lower() == ".jsonl":
            rows = bad = 0
            for line in _stable_read(path).splitlines():
                if not line.strip():
                    continue
                try:
                    json.loads(line)
                    rows += 1
                except ValueError:
                    bad += 1
            result[label] = {"rows": rows, "unparseable": bad}
        else:
            try:
                data = json.loads(_stable_read(path))
            except ValueError:
                result[label] = {"rows": 0, "unparseable": 1}
                continue
            if isinstance(data, dict):
                count = sum(len(v) if isinstance(v, (dict, list)) else 1 for v in data.values())
            elif isinstance(data, list):
                count = len(data)
            else:
                count = 1
            result[label] = {"rows": count, "unparseable": 0}
    return result


def dry_run(db: Path, *, env=None, kind: str = "retention", contact_id: str = "",
            now: Optional[datetime] = None, extra: Optional[list[Path]] = None) -> dict:
    env = os.environ if env is None else env
    with _db(_path(db)) as conn:
        conn.execute("BEGIN")
        try:
            report = privacy.public_report(privacy.select(conn, kind, contact_id, now))
        finally:
            conn.execute("ROLLBACK")
    report["files"] = file_report(auxiliary_files(env, extra))
    report["files_scope"] = "total records in each file; not deletion candidates"
    return report


def inventory(env=None, now: Optional[datetime] = None) -> dict:
    env = os.environ if env is None else env
    now = now or datetime.now(timezone.utc)
    root = backup_root(env)
    rows = []
    total = 0
    if root.exists():
        _private_dir(root, create=False)
        for run in sorted(root.iterdir()):
            if not RUN_RE.fullmatch(run.name) or not run.is_dir() or run.is_symlink():
                continue
            size = sum(p.stat().st_size for p in run.iterdir() if p.is_file() and not p.is_symlink())
            total += size
            expired = None
            if (run / MANIFEST).exists():
                manifest = _read_json(run / MANIFEST)
                until = privacy.parse_time(manifest.get("retain_until"))
                expired = bool(until and until <= now)
            rows.append({
                "run_id": run.name,
                "complete": (run / COMPLETE).exists(),
                "older_than_30_days": expired,
                "bytes": size,
            })
    return {"backups": rows, "total_bytes": total, "deleted": 0}


def main(argv=None, env=None) -> int:
    env = os.environ if env is None else env
    parser = argparse.ArgumentParser(description="CRM encrypted backup, restore, and read-only preview")
    parser.add_argument("--db", default=str(default_db_path()))
    sub = parser.add_subparsers(dest="command", required=True)

    preview = sub.add_parser("preview", help="read-only retention or forget report")
    preview.add_argument("--kind", choices=("retention", "forget"), default="retention")
    preview.add_argument("--contact", default="")
    preview.add_argument("--include", action="append", default=[], type=Path)

    back = sub.add_parser("backup", help="create an encrypted local and Drive backup")
    back.add_argument("--kind", choices=("snapshot", "retention", "forget"), default="snapshot")
    back.add_argument("--contact", default="")
    back.add_argument("--include", action="append", default=[], type=Path)
    back.add_argument("--apply", action="store_true")

    verify = sub.add_parser("verify", help="verify local and Drive checksums")
    verify.add_argument("--run", required=True)

    rest = sub.add_parser("restore", help="restore a backup; default is a preview")
    rest.add_argument("--run", required=True)
    rest.add_argument("--output", type=Path)
    rest.add_argument("--full", action="store_true")
    rest.add_argument("--replace-live", action="store_true")
    rest.add_argument("--writers-stopped", action="store_true")
    rest.add_argument("--preservation-db", type=Path)
    rest.add_argument("--apply", action="store_true")

    sub.add_parser("inventory", help="list backups and flag those older than 30 days")
    args = parser.parse_args(argv)
    try:
        db = _path(args.db)
        extra = [Path(p) for p in getattr(args, "include", [])]
        if args.command == "preview":
            result = dry_run(db, env=env, kind=args.kind, contact_id=args.contact, extra=extra)
        elif args.command == "backup":
            if args.apply:
                result = create_backup(db, env=env, kind=args.kind, contact_id=args.contact, extra=extra)
            else:
                if args.kind == "snapshot":
                    with _db(db) as conn:
                        _integrity(conn)
                    result = {"dry_run": True, "kind": "snapshot",
                              "files": file_report(auxiliary_files(env, extra))}
                else:
                    result = dry_run(db, env=env, kind=args.kind, contact_id=args.contact, extra=extra)
        elif args.command == "inventory":
            result = inventory(env)
        else:
            if not RUN_RE.fullmatch(args.run):
                raise PrivacyError("invalid backup run id")
            run_dir = backup_root(env) / args.run
            if args.command == "verify":
                _verify_local(run_dir)
                drive = DriveStore(env)
                drive.check()
                complete = _read_json(run_dir / COMPLETE)
                for name in (BUNDLE, MANIFEST):
                    if drive.digest(complete["drive"][name]) != _sha(run_dir / name):
                        raise PrivacyError("Drive backup checksum mismatch")
                result = {"run_id": args.run, "verified": True}
            else:
                result = restore(
                    db, run_dir, env=env, output=args.output, full=args.full,
                    apply=args.apply, replace_live=args.replace_live,
                    writers_stopped=args.writers_stopped,
                    preservation_db=args.preservation_db,
                )
        print(json.dumps(result, sort_keys=True))
        return 0
    except PrivacyError as exc:
        print(json.dumps({"error": str(exc)}))
        return 1
    except Exception as exc:
        print(json.dumps({"error": "operation failed: " + type(exc).__name__}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
