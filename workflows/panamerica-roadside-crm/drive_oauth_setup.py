#!/usr/bin/env python3
"""One-time Google Drive OAuth consent for the roadside CRM (stdlib only).

Mints a durable refresh token with Drive scope and stores it (mode 600) in
~/.config/panamerica-roadside-crm/drive-token.json, which drive_auth.py reads
to mint a fresh access token on every live run.

  # 1. Print the consent URL. Sign in as the Google account that owns
  #    "Panamerica - Roadside Leads" (cvolkern@gmail.com) and approve Drive.
  python3 drive_oauth_setup.py url --client-secret ~/.config/google-tasks-mcp/client_secret.json

  # 2. The browser lands on http://localhost/?code=... (page will not load; copy
  #    the full address bar URL). Exchange it:
  python3 drive_oauth_setup.py exchange --redirect-url 'http://localhost/?code=...'

Never prints token or secret values.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
import urllib.parse
from pathlib import Path

PKG = Path(__file__).resolve().parent
sys.path.insert(0, str(PKG))

from drive_auth import DEFAULT_TOKEN_FILE, DRIVE_SCOPE, TOKEN_URI, _post_form  # noqa: E402

AUTH_URI = "https://accounts.google.com/o/oauth2/v2/auth"
PENDING = DEFAULT_TOKEN_FILE.parent / "drive-oauth-pending.json"


def _client(path: str) -> dict[str, str]:
    data = json.loads(Path(path).expanduser().read_text(encoding="utf-8"))
    c = data.get("installed") or data.get("web") or data
    return {
        "client_id": c["client_id"],
        "client_secret": c["client_secret"],
        "redirect_uri": (c.get("redirect_uris") or ["http://localhost"])[0],
    }


def _write_private(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
    os.chmod(path, 0o600)


def cmd_url(args: argparse.Namespace) -> int:
    c = _client(args.client_secret)
    state = secrets.token_urlsafe(16)
    _write_private(PENDING, {**c, "state": state, "client_secret_path": str(args.client_secret)})
    q = {
        "client_id": c["client_id"],
        "redirect_uri": c["redirect_uri"],
        "response_type": "code",
        "scope": DRIVE_SCOPE,
        "access_type": "offline",
        "prompt": "consent",
        "state": state,
        "login_hint": args.login_hint,
    }
    print(AUTH_URI + "?" + urllib.parse.urlencode(q))
    return 0


def cmd_exchange(args: argparse.Namespace) -> int:
    pending = json.loads(PENDING.read_text(encoding="utf-8"))
    raw = args.redirect_url.strip()
    params = urllib.parse.parse_qs(urllib.parse.urlparse(raw).query) if "?" in raw else {"code": [raw]}
    code = (params.get("code") or [""])[0]
    state = (params.get("state") or [""])[0]
    if not code:
        print(json.dumps({"ok": False, "error": "no code in redirect URL"}))
        return 1
    if state and state != pending.get("state"):
        print(json.dumps({"ok": False, "error": "state mismatch"}))
        return 1
    status, data = _post_form(
        TOKEN_URI,
        {
            "code": code,
            "client_id": pending["client_id"],
            "client_secret": pending["client_secret"],
            "redirect_uri": pending["redirect_uri"],
            "grant_type": "authorization_code",
        },
    )
    if status != 200 or not data.get("refresh_token"):
        print(json.dumps({"ok": False, "status": status, "error": data.get("error"), "has_refresh_token": bool(data.get("refresh_token"))}))
        return 1
    out = Path(args.out).expanduser() if args.out else DEFAULT_TOKEN_FILE
    _write_private(
        out,
        {
            "type": "authorized_user",
            "client_id": pending["client_id"],
            "client_secret": pending["client_secret"],
            "refresh_token": data["refresh_token"],
            "token_uri": TOKEN_URI,
            "scopes": str(data.get("scope") or DRIVE_SCOPE).split(),
        },
    )
    PENDING.unlink(missing_ok=True)
    print(json.dumps({"ok": True, "saved": str(out), "scopes": str(data.get("scope") or "").split()}))
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    u = sub.add_parser("url")
    u.add_argument("--client-secret", default=str(Path.home() / ".config/google-tasks-mcp/client_secret.json"))
    u.add_argument("--login-hint", default="cvolkern@gmail.com")
    u.set_defaults(func=cmd_url)
    e = sub.add_parser("exchange")
    e.add_argument("--redirect-url", required=True)
    e.add_argument("--out", default="")
    e.set_defaults(func=cmd_exchange)
    a = p.parse_args()
    return int(a.func(a))


if __name__ == "__main__":
    raise SystemExit(main())
