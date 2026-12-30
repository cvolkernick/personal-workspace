"""Thin `crm` client. Local DB for tests and the roadside seat; HTTP when CRM_API_URL is set."""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from workflows.crm.core import CrmDB
from workflows.crm.schema import default_db_path


def badge_line(party: dict[str, Any]) -> str:
    kind = str(party.get("type") or "").upper()
    name = party.get("display_name") or party.get("org_name") or party.get("id") or ""
    return f"[{kind}] {name}"


TOKEN_COMMANDS = frozenset({
    "token", "token-rotate", "token-finish-rotation", "token-revoke", "token-list", "token-verify",
})


def _destination(parser: argparse.ArgumentParser) -> None:
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--out", default=None, help="New private file for the generated token (mode 600)")
    group.add_argument("--from-stdin", action="store_true", help="Register a token read from stdin")


def _token_command(args: argparse.Namespace) -> int:
    from workflows.crm import tokens
    from workflows.crm.auth import CrmError

    db = None
    try:
        if args.cmd in ("token", "token-rotate") and not args.out and not args.from_stdin:
            raise CrmError(400, "use --out FILE or --from-stdin; tokens are never printed")
        db_path = Path(args.db).expanduser()
        if not db_path.is_file():
            raise CrmError(404, "CRM database not found")
        db = CrmDB(db_path)
        if args.cmd in ("token", "token-rotate"):
            supplied = tokens.read_secret(sys.stdin) if args.from_stdin else None
            result = tokens.issue(
                db,
                getattr(args, "seat", ""),
                out=Path(args.out) if args.out else None,
                supplied_token=supplied,
                replaces=args.cred_id if args.cmd == "token-rotate" else None,
                refresh_scopes=getattr(args, "refresh_scopes", False),
            )
        elif args.cmd == "token-revoke":
            result = db.revoke_token(args.cred_id)
        elif args.cmd == "token-finish-rotation":
            result = db.finish_rotation(args.cred_id, args.new_id)
        elif args.cmd == "token-list":
            result = db.list_credentials(args.seat)
        else:
            secret = (
                tokens.read_secret(sys.stdin)
                if args.from_stdin
                else tokens.read_token_file(Path(args.file))
            )
            actor = db.authenticate(secret)
            if actor is None:
                raise CrmError(401, "unauthorized")
            result = {"seat": actor.seat, "cred_id": actor.cred_id, "scopes": sorted(actor.scopes)}
        print(tokens.encode(result))
        return 0
    except CrmError as exc:
        print(exc.message, file=sys.stderr)
        return 1
    except (OSError, UnicodeError) as exc:
        print("token operation failed: " + type(exc).__name__, file=sys.stderr)
        return 1
    finally:
        if db is not None:
            db.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="crm", description="Panamerica CRM client")
    parser.add_argument("--db", default=os.environ.get("PANAMERICA_CRM_DB") or str(default_db_path()))
    parser.add_argument("--api", default=os.environ.get("CRM_API_URL") or "")
    parser.add_argument("--token", default=os.environ.get("CRM_TOKEN") or "")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list", help="Print each party with a TYPE badge")
    show = sub.add_parser("get", help="Print one party badge and JSON")
    show.add_argument("party_id")
    search = sub.add_parser("search")
    search.add_argument("--q", default="")
    search.add_argument("--type", default="")
    search.add_argument("--tag", default="")
    search.add_argument("--status", default="")
    token = sub.add_parser("token", help="Issue a seat token to a private file or from stdin")
    token.add_argument("seat")
    _destination(token)

    rotate = sub.add_parser("token-rotate", help="Issue an overlapping replacement credential")
    rotate.add_argument("cred_id")
    rotate.add_argument("--refresh-scopes", action="store_true",
                        help="Use the current default scopes for this seat")
    _destination(rotate)

    finish = sub.add_parser("token-finish-rotation",
                            help="After verifying the new token, revoke the old credential")
    finish.add_argument("cred_id")
    finish.add_argument("--new", required=True, dest="new_id")

    revoke = sub.add_parser("token-revoke", help="Revoke one credential by its id")
    revoke.add_argument("cred_id")

    listing = sub.add_parser("token-list", help="List credential metadata, never secrets")
    listing.add_argument("--seat", default="")

    verify = sub.add_parser("token-verify", help="Check a token locally without printing it")
    source = verify.add_mutually_exclusive_group(required=True)
    source.add_argument("--file", default=None)
    source.add_argument("--from-stdin", action="store_true")

    args = parser.parse_args(argv)
    if args.cmd in TOKEN_COMMANDS:
        return _token_command(args)
    if args.api:
        return _http(args)
    db = CrmDB(Path(args.db))
    if args.cmd == "list":
        for party in db.list_parties():
            print(badge_line(party))
        return 0
    if args.cmd == "get":
        from workflows.crm.auth import CrmError

        try:
            party = db.get_party(db.actor_for_seat("grok"), args.party_id)
        except CrmError as exc:
            print(exc.message, file=sys.stderr)
            return 1
        print(badge_line(party))
        print(json.dumps(party, indent=2))
        return 0
    if args.cmd == "search":
        parties = db.search(
            db.actor_for_seat("grok"),
            q=args.q,
            party_type=args.type,
            tag=args.tag,
            status=args.status,
        )
        for party in parties:
            print(badge_line(party))
        return 0
    return 2


def _http(args: argparse.Namespace) -> int:
    base = args.api.rstrip("/")
    if args.cmd == "list":
        # The HTTP API has no unscoped list. Search with an empty query.
        payload = _request(base, "GET", "/v1/search", args.token)
        for party in payload.get("results") or []:
            print(badge_line(party))
        return 0
    if args.cmd == "get":
        payload = _request(base, "GET", f"/v1/parties/{args.party_id}", args.token)
        print(badge_line(payload))
        print(json.dumps(payload, indent=2))
        return 0
    if args.cmd == "search":
        query = urllib_query(
            {"q": args.q, "type": args.type, "tag": args.tag, "status": args.status}
        )
        payload = _request(base, "GET", "/v1/search" + query, args.token)
        for party in payload.get("results") or []:
            print(badge_line(party))
        return 0
    return 2


def urllib_query(params: dict[str, str]) -> str:
    from urllib.parse import urlencode

    kept = {key: value for key, value in params.items() if value}
    return ("?" + urlencode(kept)) if kept else ""


def _request(base: str, method: str, path: str, token: str) -> dict[str, Any]:
    req = urllib.request.Request(base + path, method=method)
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        print(detail or exc.reason, file=sys.stderr)
        raise SystemExit(1) from exc
    parsed = json.loads(raw or "{}")
    return parsed if isinstance(parsed, dict) else {"data": parsed}


if __name__ == "__main__":
    raise SystemExit(main())
