"""Local credential administration. Secrets go only to files or come from stdin."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from typing import Any, Optional

from workflows.crm.auth import CrmError

MAX_INPUT = 4096


def _outside_git(path: Path) -> Path:
    expanded = path.expanduser()
    if expanded.is_symlink():
        raise CrmError(400, "token file must not be a symlink")
    resolved = expanded.resolve()
    for parent in (resolved.parent, *resolved.parent.parents):
        if (parent / ".git").exists():
            raise CrmError(400, "token file must be outside a git repository")
    return resolved


def read_secret(stream) -> str:
    raw = stream.read(MAX_INPUT + 1)
    if len(raw) > MAX_INPUT:
        raise CrmError(400, "token input too large")
    value = raw.strip()
    if value.startswith("CRM_TOKEN="):
        value = value[len("CRM_TOKEN="):]
    if not value or any(c.isspace() for c in value):
        raise CrmError(400, "expected one token")
    return value


def read_token_file(path: Path) -> str:
    resolved = _outside_git(Path(path))
    fd = os.open(str(resolved), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "r", encoding="utf-8") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise CrmError(400, "token file must be a regular file")
        if stat.S_IMODE(info.st_mode) & 0o077:
            raise CrmError(400, "token file must be mode 600")
        return read_secret(handle)


def issue(
    db: Any,
    seat: str,
    *,
    out: Optional[Path] = None,
    supplied_token: Optional[str] = None,
    replaces: Optional[str] = None,
    refresh_scopes: bool = False,
) -> dict[str, Any]:
    """Issue or rotate a credential without returning or printing the secret."""
    if (out is None) == (supplied_token is None):
        raise CrmError(400, "use exactly one of --out or --from-stdin")
    scopes = None
    if replaces is not None:
        rows = [r for r in db.list_credentials() if r["cred_id"] == replaces]
        if not rows:
            raise CrmError(404, "credential not found")
        old = rows[0]
        if old["revoked"]:
            raise CrmError(409, "credential is revoked")
        seat = old["seat"]
        if not refresh_scopes:
            scopes = old["scopes"]

    dest = None
    fd = None
    created = False
    try:
        if out is not None:
            dest = _outside_git(Path(out))
            dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with db._tx(export=False):
            if dest is not None:
                try:
                    fd = os.open(
                        str(dest),
                        os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                        0o600,
                    )
                except FileExistsError:
                    raise CrmError(409, "token file already exists") from None
                created = True
                os.fchmod(fd, 0o600)
            issued = db.issue_token(
                seat, scopes, supplied_token=supplied_token, replaces=replaces
            )
            if fd is not None:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    fd = None
                    handle.write(issued["token"] + "\n")
                    handle.flush()
                    os.fsync(handle.fileno())
    except BaseException:
        if fd is not None:
            os.close(fd)
        if created and dest is not None:
            try:
                dest.unlink()
            except FileNotFoundError:
                pass
        raise
    result = {
        "cred_id": issued["cred_id"],
        "seat": issued["seat"],
        "scopes": issued["scopes"],
    }
    if dest is not None:
        result["file"] = str(dest)
    if replaces is not None:
        result["replaces"] = replaces
        result["overlap"] = True
    return result


def encode(value: Any) -> str:
    return json.dumps(value, sort_keys=True)
