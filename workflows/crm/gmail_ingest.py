"""Default-off, read-only metadata ingestion from the Panamerica Gmail inbox."""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime, timedelta, timezone
from email.utils import getaddresses
from pathlib import Path
from typing import Any, Optional

from workflows.crm.auth import Actor, CrmError, require
from workflows.crm.ids import ulid
from workflows.crm.ingest import (
    BACKFILL_START, IngestError, _NoRedirect, load_tombstone_key, tombstone_hmac,
)
from workflows.crm.normalize import email_norm, lookup_phone_e164
from workflows.crm.pii import scrub

FLAG = "CRM_P2_GMAIL_INGEST"
MAILBOX = "panamerica.cars@gmail.com"
SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
API = "https://gmail.googleapis.com/gmail/v1/users/" + urllib.parse.quote(MAILBOX, safe="")
TOKEN_URL = "https://oauth2.googleapis.com/token"
TOKENINFO_URL = "https://oauth2.googleapis.com/tokeninfo"
FIELDS = frozenset({"mailbox", "id", "thread_id", "from", "to", "occurred_at", "subject"})
MAX_PAGES = 100


def enabled(environ=None) -> bool:
    env = os.environ if environ is None else environ
    return str(env.get(FLAG, "")).strip().lower() in ("on", "1", "true")


def require_poller(actor: Optional[Actor]) -> None:
    if actor is None:
        raise CrmError(401, "unauthorized")
    if actor.seat != "gmail-poller":
        raise CrmError(403, "gmail ingestion requires the gmail-poller seat")
    require(actor, "ingest:gmail")


def _private_json_or_text(path: str) -> str:
    try:
        p = Path(path).expanduser()
        info = p.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
            raise IngestError("credential file must be private")
        return p.read_text(encoding="utf-8")
    except OSError:
        raise IngestError("credential file is unreadable") from None


class GmailReader:
    """Gmail requests are GET only and restricted to the Panamerica inbox."""

    def __init__(self, credential_file: str, opener=None):
        self.credential_file = credential_file
        self.opener = opener or urllib.request.build_opener(
            urllib.request.ProxyHandler({}), _NoRedirect()
        )
        self._token = ""
        self.verified = False

    def _open(self, request) -> dict:
        try:
            with self.opener.open(request, timeout=15) as response:
                raw = response.read(5 * 1024 * 1024 + 1)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise FileNotFoundError("gmail resource not found") from None
            raise IngestError(f"gmail request failed: HTTP {exc.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError):
            raise IngestError("gmail request failed") from None
        try:
            if len(raw) > 5 * 1024 * 1024:
                raise ValueError
            data = json.loads(raw.decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError
            return data
        except (ValueError, UnicodeDecodeError):
            raise IngestError("invalid gmail response") from None

    def _oauth(self, url: str, data: dict) -> dict:
        if url not in (TOKEN_URL, TOKENINFO_URL):
            raise IngestError("unsupported authorization endpoint")
        return self._open(urllib.request.Request(
            url, data=urllib.parse.urlencode(data).encode(),
            headers={"Content-Type": "application/x-www-form-urlencoded"}, method="POST",
        ))

    def verify(self) -> None:
        try:
            creds = json.loads(_private_json_or_text(self.credential_file))
        except ValueError:
            raise IngestError("invalid gmail credential file") from None
        if not isinstance(creds, dict):
            raise IngestError("invalid gmail credential file")
        declared = creds.get("scopes", creds.get("scope"))
        if declared is not None:
            values = set(declared.split()) if isinstance(declared, str) else (
                set(declared) if isinstance(declared, list) and all(isinstance(x, str) for x in declared)
                else set()
            )
            if values != {SCOPE}:
                raise IngestError("gmail credential must have only gmail.readonly")
        installed = creds.get("installed") if isinstance(creds.get("installed"), dict) else {}
        refresh = {
            "grant_type": "refresh_token",
            "refresh_token": creds.get("refresh_token"),
            "client_id": creds.get("client_id") or installed.get("client_id"),
            "client_secret": creds.get("client_secret") or installed.get("client_secret"),
        }
        if not all(isinstance(v, str) and v for v in refresh.values()):
            raise IngestError("gmail credential file is incomplete")
        result = self._oauth(TOKEN_URL, refresh)
        token = result.get("access_token")
        if not isinstance(token, str) or not token:
            raise IngestError("gmail authorization failed")
        # Inspect the actual grant, not only scopes claimed by the local file.
        info = self._oauth(TOKENINFO_URL, {"access_token": token})
        if set(str(info.get("scope") or "").split()) != {SCOPE}:
            raise IngestError("gmail credential must have only gmail.readonly")
        self._token = token
        profile = self._get("/profile", {"fields": "emailAddress"}, verifying=True)
        if str(profile.get("emailAddress") or "").strip().lower() != MAILBOX:
            self._token = ""
            raise IngestError("gmail credential is not for the Panamerica inbox")
        self.verified = True

    def _get(self, path: str, params: dict, verifying: bool = False) -> dict:
        if not self.verified and not verifying:
            raise IngestError("gmail inbox has not been verified")
        if not (
            path in ("/profile", "/messages")
            or re.fullmatch(r"/messages/[A-Za-z0-9_-]+", path)
        ):
            raise IngestError("unsupported gmail path")
        url = API + path + "?" + urllib.parse.urlencode(params, doseq=True)
        return self._open(urllib.request.Request(
            url, headers={"Authorization": "Bearer " + self._token, "Accept": "application/json"},
            method="GET",
        ))

    def list(self, query: str, page: str = "") -> dict:
        params = {"q": query, "maxResults": "100", "includeSpamTrash": "false",
                  "fields": "messages(id),nextPageToken"}
        if page:
            params["pageToken"] = page
        return self._get("/messages", params)

    def metadata(self, mid: str) -> dict:
        return self._get("/messages/" + mid, {
            "format": "metadata",
            "metadataHeaders": ["From", "To", "Subject"],
            "fields": "id,threadId,internalDate,labelIds,payload(headers)",
        })


def _addresses(value: str) -> list[str]:
    result = []
    for _, address in getaddresses([value]):
        normalized = email_norm(address)
        if normalized and normalized not in result:
            result.append(normalized)
    return result


def _time_ms(value: Any) -> datetime:
    try:
        return datetime.fromtimestamp(int(value) / 1000, tz=timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        raise IngestError("invalid gmail timestamp") from None


def extract_metadata(message: dict) -> tuple[Optional[dict], str]:
    """Copy only allowlisted metadata. Never read body, parts, or snippet."""
    labels = message.get("labelIds") or []
    if any(label in ("DRAFT", "SPAM", "TRASH") for label in labels):
        return None, "excluded"
    payload = message.get("payload") or {}
    headers: dict[str, str] = {}
    for header in payload.get("headers") or []:
        if isinstance(header, dict):
            name = str(header.get("name") or "").lower()
            if name in ("from", "to", "subject"):
                if name in headers:
                    raise IngestError("duplicate gmail header")
                headers[name] = str(header.get("value") or "")
    senders = _addresses(headers.get("from", ""))
    recipients = _addresses(headers.get("to", ""))
    if len(senders) != 1:
        return None, "unmatched"
    sender = senders[0]
    at = _time_ms(message.get("internalDate"))
    if at < BACKFILL_START:
        return None, "before_backfill"
    if sender == MAILBOX:
        external = [r for r in recipients if r != MAILBOX]
        if not external:
            return None, "unmatched"
        if len(recipients) != 1:
            return None, "ambiguous"
        recipient = external[0]
    else:
        recipient = MAILBOX
    return {
        "mailbox": MAILBOX,
        "id": str(message.get("id") or ""),
        "thread_id": str(message.get("threadId") or ""),
        "from": sender,
        "to": recipient,
        "occurred_at": at.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "subject": scrub(headers.get("subject", "")),
    }, ""


def check_tombstones(db: Any, key: Optional[bytes], message_id: str,
                     identities: list[str], party_id: str = "") -> bool:
    rows = db.conn.execute("SELECT kind, hmac FROM tombstone").fetchall()
    if not rows:
        return False
    if not key:
        raise CrmError(503, "tombstone key is missing")
    marks = {(r["kind"], r["hmac"]) for r in rows}
    raw = message_id[len("gmail:"):] if message_id.startswith("gmail:") else message_id
    for mid in {"gmail:" + raw, raw}:
        if ("message", tombstone_hmac(key, "message", mid)) in marks:
            return True
    values = set(v for v in identities if v)
    if party_id:
        values.update(
            r["value_norm"] for r in db.conn.execute(
                "SELECT value_norm FROM identity WHERE party_id=? AND kind IN ('email','phone')",
                (party_id,),
            )
        )
    for value in values:
        if "@" not in value:
            value = lookup_phone_e164(value) or value
        digest = tombstone_hmac(key, "identity", value)
        if any((kind, digest) in marks for kind in ("identity", "opt_out", "do_not_contact")):
            return True
    return False


def store(db: Any, actor: Optional[Actor], item: dict, environ=None) -> str:
    require_poller(actor)
    env = os.environ if environ is None else environ
    if not enabled(env):
        raise CrmError(503, "gmail ingestion is disabled")
    if not isinstance(item, dict) or set(item) != FIELDS:
        raise CrmError(400, "gmail metadata fields only")
    if not all(isinstance(item[k], str) for k in FIELDS):
        raise CrmError(400, "invalid gmail metadata")
    if item["mailbox"] != MAILBOX:
        raise CrmError(403, "gmail mailbox is not allowed")
    mid, thread = item["id"], item["thread_id"]
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", mid) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", thread):
        raise CrmError(400, "invalid gmail message identifiers")
    sender, recipient = email_norm(item["from"]), email_norm(item["to"])
    if not sender or not recipient:
        raise CrmError(400, "invalid gmail address")
    if sender == MAILBOX and recipient != MAILBOX:
        direction, contact = "out", recipient
    elif recipient == MAILBOX and sender != MAILBOX:
        direction, contact = "in", sender
    else:
        raise CrmError(400, "invalid gmail participants")
    try:
        at = datetime.fromisoformat(item["occurred_at"].replace("Z", "+00:00"))
        if at.tzinfo is None:
            raise ValueError
        at = at.astimezone(timezone.utc)
    except ValueError:
        raise CrmError(400, "invalid gmail timestamp") from None
    if at < BACKFILL_START:
        return "before_backfill"

    provider_id = "gmail:" + mid
    conn = db.conn
    with db._tx(export=False):
        # Reconfirm the credential inside the write transaction in case it was revoked.
        credential = conn.execute(
            "SELECT seat, scopes, revoked FROM credential WHERE id=?", (actor.cred_id,)
        ).fetchone()
        if credential is None or credential["revoked"] or credential["seat"] != "gmail-poller":
            raise CrmError(401, "unauthorized")
        try:
            scopes = json.loads(credential["scopes"])
        except ValueError:
            scopes = []
        if not isinstance(scopes, list) or "ingest:gmail" not in scopes:
            raise CrmError(403, "forbidden")

        try:
            key = load_tombstone_key(db, env)
        except IngestError:
            raise CrmError(503, "tombstone key is unavailable") from None
        party = conn.execute(
            """SELECT p.id, p.archived FROM identity i JOIN party p ON p.id=i.party_id
               WHERE i.kind='email' AND lower(i.value_norm)=?""",
            (contact,),
        ).fetchall()
        party_id = party[0]["id"] if len(party) == 1 else ""
        if check_tombstones(db, key, provider_id, [contact], party_id):
            return "blocked"
        existing = conn.execute(
            "SELECT provider, party_id FROM interaction WHERE provider_msg_id=?", (provider_id,)
        ).fetchone()
        if existing is not None:
            if existing["provider"] != "gmail" or not party_id or existing["party_id"] != party_id:
                raise CrmError(409, "conflicting message id")
            return "duplicate"
        if len(party) != 1:
            return "ambiguous" if party else "unmatched"
        if party[0]["archived"]:
            return "archived"
        subject = scrub(item["subject"])
        iid = ulid()
        conn.execute(
            """INSERT INTO interaction(
                 id, party_id, channel, direction, provider, provider_msg_id,
                 from_addr, to_addr, body, summary, transcript_ref, outcome,
                 occurred_at, logged_by, subject, thread_id
               ) VALUES (?, ?, 'email', ?, 'gmail', ?, ?, ?, '', ?, '', ?, ?, 'gmail-poller', ?, ?)""",
            (
                iid, party_id, direction, provider_id, sender, recipient, subject,
                "sent" if direction == "out" else "received",
                at.strftime("%Y-%m-%dT%H:%M:%SZ"), subject, thread,
            ),
        )
        from workflows.crm import followups

        if direction == "out" and followups.enabled(env):
            conn.execute("UPDATE interaction SET purpose='not recorded' WHERE id=?", (iid,))
        db._audit(actor, "interaction", iid, "create", None, {"source": "gmail-poller"}, "")
        return "created"


def poll(reader: Any, submit: Any, environ=None, start: Optional[datetime] = None) -> dict:
    env = os.environ if environ is None else environ
    if not enabled(env):
        return {"disabled": True}
    reader.verify()
    if not getattr(reader, "verified", False):
        raise IngestError("gmail inbox has not been verified")
    since = max(BACKFILL_START, start or BACKFILL_START)
    query = f"after:{int(since.timestamp()) - 1}"
    counts: Counter = Counter()
    errors: list[str] = []
    page = ""
    pages: set[str] = set()
    seen: set[str] = set()
    for _ in range(MAX_PAGES):
        if not enabled(env):
            return {"disabled": True, "counts": dict(counts), "errors": errors}
        try:
            listing = reader.list(query, page)
        except (IngestError, FileNotFoundError):
            errors.append("gmail list failed")
            break
        messages = listing.get("messages") or []
        if not isinstance(messages, list):
            errors.append("invalid gmail list")
            break
        for entry in messages:
            if not enabled(env):
                return {"disabled": True, "counts": dict(counts), "errors": errors}
            mid = str(entry.get("id") or "") if isinstance(entry, dict) else ""
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", mid):
                counts["invalid"] += 1
                errors.append("invalid gmail message identifier")
                continue
            if mid in seen:
                continue
            seen.add(mid)
            try:
                message = reader.metadata(mid)
            except FileNotFoundError:
                counts["missing"] += 1
                continue
            except IngestError as exc:
                errors.append(str(exc))
                # Stop on provider errors; the next run can safely replay.
                return {"counts": dict(counts), "errors": errors}
            if str(message.get("id") or "") != mid:
                counts["invalid"] += 1
                errors.append("gmail message identifier mismatch")
                continue
            try:
                item, reason = extract_metadata(message)
            except IngestError as exc:
                counts["invalid"] += 1
                errors.append(str(exc))
                continue
            if item is None:
                counts[reason] += 1
                continue
            if not enabled(env):
                return {"disabled": True, "counts": dict(counts), "errors": errors}
            counts[submit(item)] += 1
        page = str(listing.get("nextPageToken") or "")
        if not page:
            break
        if page in pages:
            errors.append("gmail pagination did not advance")
            break
        pages.add(page)
    else:
        errors.append("gmail page limit reached")
    return {"counts": dict(counts), "errors": errors}


class CrmClient:
    def __init__(self, token: str, opener=None):
        self.token = token
        self.opener = opener or urllib.request.build_opener(
            urllib.request.ProxyHandler({}), _NoRedirect()
        )

    def request(self, method: str, path: str, payload: Optional[dict] = None) -> dict:
        if (method, path) not in (("GET", "/v1/whoami"), ("POST", "/v1/ingest/gmail")):
            raise IngestError("unsupported CRM request")
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            "http://127.0.0.1:8791" + path, data=data, method=method,
            headers={"Authorization": "Bearer " + self.token, "Content-Type": "application/json"},
        )
        try:
            with self.opener.open(req, timeout=10) as response:
                result = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise IngestError(f"CRM request failed: HTTP {exc.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            raise IngestError("CRM request failed") from None
        if not isinstance(result, dict):
            raise IngestError("invalid CRM response")
        return result

    def verify(self) -> None:
        who = self.request("GET", "/v1/whoami")
        if who.get("seat") != "gmail-poller" or "ingest:gmail" not in (who.get("scopes") or []):
            raise IngestError("CRM credential is not the gmail-poller seat")

    def submit(self, item: dict) -> str:
        result = self.request("POST", "/v1/ingest/gmail", item)
        status = result.get("result")
        if status not in ("created", "duplicate", "blocked", "unmatched", "ambiguous",
                          "archived", "before_backfill"):
            raise IngestError("invalid CRM response")
        return status


def main(argv=None, environ=None) -> int:
    parser = argparse.ArgumentParser(description="Read-only Panamerica Gmail metadata ingestion")
    parser.parse_args(argv)
    env = os.environ if environ is None else environ
    if not enabled(env):
        print(json.dumps({"disabled": True}))
        return 0
    gmail_file = str(env.get("CRM_GMAIL_TOKEN_FILE") or "").strip()
    crm_file = str(env.get("CRM_GMAIL_POLLER_TOKEN_FILE") or "").strip()
    if not gmail_file or not crm_file:
        print(json.dumps({"error": "CRM_GMAIL_TOKEN_FILE and CRM_GMAIL_POLLER_TOKEN_FILE are required"}))
        return 1
    state_path = Path(str(env.get("CRM_GMAIL_STATE_FILE") or
                          Path.home() / ".local/state/panamerica-crm/gmail-ingest.json")).expanduser()
    try:
        client = CrmClient(_private_json_or_text(crm_file).strip())
        client.verify()
        start = None
        if state_path.exists():
            state = json.loads(state_path.read_text(encoding="utf-8"))
            if not isinstance(state, dict) or state.get("mailbox") != MAILBOX:
                raise IngestError("invalid gmail checkpoint")
            previous = datetime.fromisoformat(str(state.get("completed_at") or "").replace("Z", "+00:00"))
            if previous.tzinfo is None:
                raise IngestError("invalid gmail checkpoint")
            start = previous - timedelta(days=2)
        began = datetime.now(timezone.utc)
        result = poll(GmailReader(gmail_file), client.submit, environ=env, start=start)
        if not result.get("disabled") and not result.get("errors") and enabled(env):
            state_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            temp = state_path.with_name(state_path.name + f".{os.getpid()}.tmp")
            fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump({"mailbox": MAILBOX, "completed_at": began.strftime("%Y-%m-%dT%H:%M:%SZ")}, stream)
            os.replace(temp, state_path)
        print(json.dumps(result, sort_keys=True))
        return 1 if result.get("errors") else 0
    except (IngestError, OSError, ValueError):
        # Never print exception text that could contain credential or mailbox data.
        print(json.dumps({"error": "gmail ingestion failed; checkpoint not advanced"}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
