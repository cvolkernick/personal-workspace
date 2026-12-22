"""Durable Google Drive auth for the roadside CRM (refresh-token flow).

A static `GOOGLE_DRIVE_ACCESS_TOKEN` expires about an hour after it is minted,
so the daily routine fails with `GOOGLE_DRIVE_ACCESS_TOKEN is not set` once it
is gone. When an OAuth refresh token is configured, this module mints a fresh
short-lived access token on every live run instead.

Sources, in order (first complete one wins):
  1. `PANAMERICA_ROADSIDE_DRIVE_TOKEN_FILE` (default
     `~/.config/panamerica-roadside-crm/drive-token.json`): an authorized-user
     JSON with `client_id`, `client_secret` and `refresh_token`.
  2. Env: `GOOGLE_DRIVE_REFRESH_TOKEN` + `GOOGLE_DRIVE_CLIENT_ID` +
     `GOOGLE_DRIVE_CLIENT_SECRET`.

Nothing here logs or returns secret values in error messages.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Optional

TOKEN_URI = "https://oauth2.googleapis.com/token"
DRIVE_SCOPE = "https://www.googleapis.com/auth/drive"
DEFAULT_TOKEN_FILE = Path.home() / ".config" / "panamerica-roadside-crm" / "drive-token.json"


class DriveAuthError(RuntimeError):
    pass


def token_file_path(env: Optional[dict[str, str]] = None) -> Path:
    env = os.environ if env is None else env
    raw = (env.get("PANAMERICA_ROADSIDE_DRIVE_TOKEN_FILE") or "").strip()
    return Path(raw).expanduser() if raw else DEFAULT_TOKEN_FILE


def load_refresh_credentials(env: Optional[dict[str, str]] = None) -> Optional[dict[str, str]]:
    """Return {client_id, client_secret, refresh_token, token_uri} or None."""
    env = os.environ if env is None else env
    path = token_file_path(env)
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise DriveAuthError(f"Drive token file unreadable: {path.name}") from exc
        if isinstance(data, dict):
            creds = {
                "client_id": str(data.get("client_id") or "").strip(),
                "client_secret": str(data.get("client_secret") or "").strip(),
                "refresh_token": str(data.get("refresh_token") or "").strip(),
                "token_uri": str(data.get("token_uri") or TOKEN_URI).strip() or TOKEN_URI,
            }
            if all(creds[k] for k in ("client_id", "client_secret", "refresh_token")):
                return creds
    creds = {
        "client_id": (env.get("GOOGLE_DRIVE_CLIENT_ID") or "").strip(),
        "client_secret": (env.get("GOOGLE_DRIVE_CLIENT_SECRET") or "").strip(),
        "refresh_token": (env.get("GOOGLE_DRIVE_REFRESH_TOKEN") or "").strip(),
        "token_uri": (env.get("GOOGLE_DRIVE_TOKEN_URI") or TOKEN_URI).strip() or TOKEN_URI,
    }
    if all(creds[k] for k in ("client_id", "client_secret", "refresh_token")):
        return creds
    return None


def refresh_configured(env: Optional[dict[str, str]] = None) -> bool:
    try:
        return load_refresh_credentials(env) is not None
    except DriveAuthError:
        return False


def _post_form(url: str, form: dict[str, str], timeout: int = 30) -> tuple[int, dict[str, Any]]:
    req = urllib.request.Request(url, data=urllib.parse.urlencode(form).encode("utf-8"), method="POST")
    req.add_header("Content-Type", "application/x-www-form-urlencoded")
    req.add_header("Accept", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read() or b"{}"
            status = resp.status
    except urllib.error.HTTPError as exc:
        raw = exc.read() or b"{}"
        status = exc.code
    except urllib.error.URLError as exc:
        raise DriveAuthError("Drive token refresh failed: network error") from exc
    try:
        data = json.loads(raw.decode("utf-8") or "{}")
    except ValueError:
        data = {}
    return status, data if isinstance(data, dict) else {}


def mint_access_token(
    env: Optional[dict[str, str]] = None,
    poster: Optional[Callable[[str, dict[str, str]], tuple[int, dict[str, Any]]]] = None,
) -> str:
    """Exchange the refresh token for a fresh access token. '' if not configured."""
    creds = load_refresh_credentials(env)
    if creds is None:
        return ""
    post = poster or _post_form
    status, data = post(
        creds["token_uri"],
        {
            "client_id": creds["client_id"],
            "client_secret": creds["client_secret"],
            "refresh_token": creds["refresh_token"],
            "grant_type": "refresh_token",
        },
    )
    token = str(data.get("access_token") or "")
    if status != 200 or not token:
        err = str(data.get("error") or f"HTTP {status}")
        # Only echo Google's short error code (e.g. invalid_grant), never values.
        if not err.replace("_", "").isalnum():
            err = f"HTTP {status}"
        raise DriveAuthError(f"Drive token refresh failed: {err}")
    return token


def resolve_drive_token(static_token: str, env: Optional[dict[str, str]] = None) -> str:
    """Prefer a configured refresh token (always fresh); fall back to the static token."""
    minted = mint_access_token(env)
    if minted:
        return minted
    return (static_token or "").strip()
