"""Shared helpers for the Agent Mail home-Mac daemons (stdlib only).

Secrets (the Agent Mail bearer, the Grok webhook key/secret) are read from
files under ``~/.agent-mail`` and are never logged. Every log line passes
through :class:`RedactingFormatter`, which replaces registered secret values.
"""

from __future__ import annotations

import json
import logging
import os
import stat
import sys
import tempfile
import time
from pathlib import Path
from typing import Optional

DEFAULT_HOME = "~/.agent-mail"
BEARER_FILE = "bearer"

_SECRETS: set[str] = set()


def agent_mail_home(override: Optional[str] = None) -> Path:
    raw = override or os.environ.get("AGENT_MAIL_HOME") or DEFAULT_HOME
    return Path(raw).expanduser()


def register_secret(value: Optional[str]) -> None:
    if value and len(value) >= 6:
        _SECRETS.add(value)


def redact(text: str) -> str:
    for secret in sorted(_SECRETS, key=len, reverse=True):
        if secret in text:
            text = text.replace(secret, "[REDACTED]")
    return text


class RedactingFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


def setup_logging(name: str, level: str = "INFO") -> logging.Logger:
    logger = logging.getLogger(name)
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(
            RedactingFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
        )
        logger.addHandler(handler)
        logger.propagate = False
    return logger


def read_secret_file(path: Path) -> Optional[str]:
    """Return the trimmed contents of *path*, or None if missing/empty."""
    try:
        value = Path(path).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not value:
        return None
    register_secret(value)
    return value


def permissions_warning(path: Path) -> Optional[str]:
    """Warn (without raising) when a secret file is group/world accessible."""
    try:
        mode = Path(path).stat().st_mode
    except OSError:
        return None
    if mode & (stat.S_IRWXG | stat.S_IRWXO):
        return (
            f"{path} is group/world accessible (mode {stat.S_IMODE(mode):04o}); "
            "run: chmod 600 " + str(path)
        )
    return None


class BearerSource:
    """Reads the Agent Mail bearer from a file, reloading it when it changes."""

    def __init__(self, path: Path, logger: Optional[logging.Logger] = None) -> None:
        self.path = Path(path)
        self.logger = logger
        self._token: Optional[str] = None
        self._sig: Optional[tuple] = None
        self._warned_perm = False

    def _signature(self) -> Optional[tuple]:
        try:
            st = self.path.stat()
        except OSError:
            return None
        return (st.st_mtime_ns, st.st_size, st.st_ino)

    def get(self) -> Optional[str]:
        sig = self._signature()
        if sig != self._sig:
            self._token = read_secret_file(self.path)
            self._sig = sig
            self._warned_perm = False
        if self._token and not self._warned_perm and self.logger:
            warn = permissions_warning(self.path)
            if warn:
                self.logger.warning(warn)
            self._warned_perm = True
        return self._token


def atomic_write_json(path: Path, data: object, mode: int = 0o600) -> None:
    """Write JSON atomically: temp file in the same dir, fsync, os.replace."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, sort_keys=True)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def utc_now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def env_str(name: str, default: str) -> str:
    value = os.environ.get(name)
    return value if value not in (None, "") else default


def env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "") or default)
    except ValueError:
        return default


def env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "") or default)
    except ValueError:
        return default


def env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def split_csv(value: str) -> list[str]:
    return [p.strip() for p in value.split(",") if p.strip()]
