# Loaded by bland_relay.py into the bland_relay module namespace (#1107).
# Do not import this file directly.
if __name__ not in ("bland_relay", "__main__"):
    raise RuntimeError("load relay_helm_sms.py through bland_relay.py")

# Inbound 904 SMS -> Helm (kind=inbound_sms). Purely additive: gated by
# HELM_INBOUND_SMS_FORWARD=1, runs in a background thread, never changes the
# Alexandra forward or the HTTP response. Uses the same webhook URL and auth
# as the Turo Helm push (HELM_TURO_WEBHOOK_URL / _KEY / _HEADER).
# message_id: the source id when one exists ("smsgate:<messageId>"), else
# "sha256:<hex>" of from, body and the source timestamp (the 10-minute bucket
# of relay time when the source sent none). Seen ids persist in
# <state>/helm_sms_seen.json so phone retries do not wake Helm twice.
# Content dedupe (below) also drops phone re-sends that arrive with NEW ids.

HELM_SMS_SEEN_TTL_S = 14 * 24 * 3600
HELM_SMS_SEEN_MAX = 2000
HELM_SMS_BODY_MAX = 4000
HELM_SMS_TZ = "America/New_York"
_helm_sms_lock = threading.Lock()


def helm_sms_enabled():
    return env("HELM_INBOUND_SMS_FORWARD") == "1" and bool(env("HELM_TURO_WEBHOOK_URL"))


def _helm_sms_seen_path():
    return _state_dir() / "helm_sms_seen.json"


def _helm_sms_epoch(raw):
    """Source timestamp (epoch s/ms, digits, or ISO 8601) -> epoch seconds or None."""
    if raw is None or isinstance(raw, bool):
        return None
    s = str(raw).strip()
    if not s:
        return None
    if re.fullmatch(r"\d+(\.\d+)?", s):
        v = float(s)
        if v > 1e12:
            v /= 1000.0
        return v if v > 1e9 else None
    try:
        from datetime import datetime
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        from zoneinfo import ZoneInfo
        dt = dt.replace(tzinfo=ZoneInfo(HELM_SMS_TZ))
    return dt.timestamp()


def _helm_sms_et_iso(epoch):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    return datetime.fromtimestamp(epoch, ZoneInfo(HELM_SMS_TZ)).isoformat(timespec="seconds")


def helm_sms_message_id(source_id, frm, body, ts_raw, now=None):
    """-> (message_id, id_source). id_source is "source" or "sha256"."""
    sid = re.sub(r"[^A-Za-z0-9_.:-]", "", str(source_id or ""))[:96]
    if sid:
        return sid, "source"
    ts = str(ts_raw).strip() if ts_raw not in (None, "") else ""
    if not ts:
        now = time.time() if now is None else now
        ts = "bucket:%d" % (int(now) // 600 * 600)
    digest = hashlib.sha256(("%s\n%s\n%s" % (frm or "", body or "", ts)).encode("utf-8")).hexdigest()
    return "sha256:" + digest, "sha256"


def helm_sms_payload(rec, source_id=None, now=None):
    """Normalized inbound record (normalize_904 / _smsgate / _rcs) -> Helm payload."""
    now = time.time() if now is None else now
    frm = rec.get("from")
    body = rec.get("body") or ""
    ts_raw = rec.get("received_at")
    mid, id_src = helm_sms_message_id(source_id, frm, body, ts_raw, now)
    epoch = _helm_sms_epoch(ts_raw)
    payload = {
        "kind": "inbound_sms",
        "from": frm,
        "body": body[:HELM_SMS_BODY_MAX],
        "received_at": _helm_sms_et_iso(epoch if epoch is not None else now),
        "message_id": mid,
        "message_id_source": id_src,
        "line": LINE_904,
        "via": rec.get("via") or "sms",
        "test": bool(rec.get("test")),
    }
    return payload


@contextlib.contextmanager
def _helm_sms_file_lock():
    path = _helm_sms_seen_path().with_suffix(".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def _helm_sms_mutate(fn, now):
    with _helm_sms_lock, _helm_sms_file_lock():
        seen = _load_json(_helm_sms_seen_path())
        seen = {k: v for k, v in seen.items()
                if isinstance(v, (int, float)) and now - v <= HELM_SMS_SEEN_TTL_S}
        result = fn(seen)
        if len(seen) > HELM_SMS_SEEN_MAX:
            for k in sorted(seen, key=seen.get)[:len(seen) - HELM_SMS_SEEN_MAX]:
                seen.pop(k, None)
        _save_json(_helm_sms_seen_path(), seen)
        return result


def helm_sms_claim(mid, now=None):
    """True when mid is new (and is now recorded), False when already seen."""
    now = time.time() if now is None else now

    def fn(seen):
        if mid in seen:
            return False
        seen[mid] = now
        return True
    return _helm_sms_mutate(fn, now)


def helm_sms_unclaim(mid, now=None):
    now = time.time() if now is None else now
    return _helm_sms_mutate(lambda seen: seen.pop(mid, None), now)


# Content dedupe (2026-10-25). When the 904 phone reconnects it can re-send
# old inbound texts with NEW ids (new SMSGate messageId, fresh Messages
# notification post time), so the id check above misses them. Keys are salted
# HMAC-SHA256 hashes, never text, in <state>/helm_sms_content.json. Windows:
#   "e" keys (stable carrier/source timestamp): HELM_SMS_CONTENT_WINDOW_D days,
#   default and minimum 7.
#   "c" keys (sender + body only, no stable timestamp):
#   INBOUND_CONTENT_NOTS_WINDOW_H hours, default 24, minimum 1 (reconnect
#   re-sends seen on 2026-10-25 came 2-3 h apart; 1 h still covers a burst).
# Each key is pruned by its own window ("c" entries carry "v", "e" do not).
#   sender = normalize_nanp(from) or the case-folded name; body = _text_key().
#   "e" key = sender + body + source timestamp (whole seconds)
#   "c" key = sender + body, with last sighting time and path class
# Rules:
#   timestamped, not a notification (SMSGate receivedAt = carrier time,
#   forwarder timestamp): duplicate if the "e" key was seen, or if the "c"
#   key was seen via a notification at or after (source time - 300 s), i.e.
#   the notification copy of this same text already went through. A genuine
#   repeat has a new carrier time and passes.
#   notification, or no timestamp (post time changes on every re-post, so it
#   cannot identify a message): duplicate if the "c" key was seen in the
#   "c" window and no outbound 904 send to that sender is recorded after that
#   sighting. A reply in between means the same words may be a new turn
#   ("Yes" again) and the text passes.
# First-contact approvals ("YES <6 digits>") are exempt so a retry after a
# denied attempt still counts. Test records skip content dedupe. Outbound
# sending is never touched (sends are only read to apply the reply exception).
HELM_SMS_CONTENT_MAX = 5000
HELM_SMS_XPATH_TOL_S = 300


def _helm_sms_content_path():
    return _state_dir() / "helm_sms_content.json"


def _helm_sms_content_window_s():
    """Window for "e" keys (stable timestamp)."""
    try:
        days = float(env("HELM_SMS_CONTENT_WINDOW_D") or 7)
    except ValueError:
        days = 7.0
    return max(7.0, days) * 86400


HELM_SMS_NOTS_MIN_H = 1.0


def _helm_sms_nots_window_s():
    """Window for "c" keys (sender + body, no stable timestamp)."""
    try:
        hours = float(env("INBOUND_CONTENT_NOTS_WINDOW_H") or 24)
    except ValueError:
        hours = 24.0
    if hours != hours:  # NaN
        hours = 24.0
    return max(HELM_SMS_NOTS_MIN_H, hours) * 3600


def _helm_sms_key_window_s(entry, e_window, c_window):
    return c_window if "v" in entry else e_window


def _helm_sms_sender_key(frm):
    return normalize_nanp(frm) or " ".join(str(frm or "").split()).casefold()


def _helm_sms_hash(salt, *parts):
    import hmac
    msg = "\x1f".join(str(p) for p in parts).encode("utf-8")
    return hmac.new(salt.encode("ascii"), msg, hashlib.sha256).hexdigest()[:32]


def _helm_sms_last_send(num):
    """Latest outbound 904 send time to num (read-only), or None."""
    if not num:
        return None
    best = None
    for e in _load_json(_sms_state_path()).get("sends") or []:
        if isinstance(e, dict) and isinstance(e.get("at"), (int, float)) and normalize_nanp(e.get("to")) == num:
            best = e["at"] if best is None else max(best, e["at"])
    return best


def helm_sms_content_keys(rec, salt):
    """-> (ckey, ekey or None, src_epoch or None, is_notification)."""
    sender = _helm_sms_sender_key(rec.get("from"))
    body = _text_key(rec.get("body"))
    notif = str(rec.get("via") or "").startswith("rcs")
    epoch = _helm_sms_epoch(rec.get("received_at"))
    ckey = _helm_sms_hash(salt, "c", sender, body)
    ekey = None if (notif or epoch is None) else _helm_sms_hash(salt, "e", sender, body, int(round(epoch)))
    return ckey, ekey, epoch, notif


def helm_sms_content_check(rec, now=None, claim=True):
    """-> (verdict, rule, undo). verdict is "new" or "duplicate"; rule names why.

    With claim=True the keys are recorded (a duplicate refreshes the "c"
    sighting) under the same locks as the id store. undo() restores the
    previous entries, for a failed Helm post.
    """
    now = time.time() if now is None else now
    if FC_SMS_APPROVE_RE.match(str(rec.get("body") or "")):
        return "new", "exempt-approval", (lambda: None)  # a retried "YES <code>" must reach first-contact
    c_window = _helm_sms_nots_window_s()
    num = normalize_nanp(rec.get("from"))
    last_send = _helm_sms_last_send(num)
    result = {}

    def fn(store):
        keys = store.setdefault("keys", {})
        ckey, ekey, epoch, notif = helm_sms_content_keys(rec, store["salt"])
        c = keys.get(ckey)
        verdict, rule = "new", "new"
        if ekey is not None:
            if ekey in keys:
                verdict, rule = "duplicate", "exact"
            elif c and c.get("v") == "rcs" and c.get("t", 0) >= epoch - HELM_SMS_XPATH_TOL_S:
                verdict, rule = "duplicate", "xpath-notification"
        elif c and now - c.get("t", 0) <= c_window:
            if last_send is not None and last_send > c.get("t", 0):
                rule = "content-after-reply"
            else:
                verdict, rule = "duplicate", "content"
        prev = {k: (dict(keys[k]) if k in keys else None) for k in (ckey, ekey) if k}
        if claim:
            if verdict == "new" and ekey is not None:
                keys[ekey] = {"t": now}
            if verdict == "new" or rule == "content":
                keys[ckey] = {"t": now, "v": "rcs" if notif else "src"}
        result.update(verdict=verdict, rule=rule, prev=prev)

    _helm_sms_content_mutate(fn, now)
    prev = result["prev"]

    def undo():
        def restore(store):
            keys = store.setdefault("keys", {})
            for k, v in prev.items():
                if v is None:
                    keys.pop(k, None)
                else:
                    keys[k] = v
        _helm_sms_content_mutate(restore, time.time())
    return result["verdict"], result["rule"], (undo if claim else (lambda: None))


def _helm_sms_content_mutate(fn, now):
    e_window, c_window = _helm_sms_content_window_s(), _helm_sms_nots_window_s()
    with _helm_sms_lock, _helm_sms_file_lock():
        path = _helm_sms_content_path()
        store = _load_json(path)
        if not isinstance(store.get("salt"), str) or len(store["salt"]) < 32:
            import secrets
            store = {"v": 1, "salt": secrets.token_hex(16), "keys": {}}
        keys = store.get("keys") if isinstance(store.get("keys"), dict) else {}
        store["keys"] = {k: v for k, v in keys.items()
                         if isinstance(v, dict) and isinstance(v.get("t"), (int, float))
                         and now - v["t"] <= _helm_sms_key_window_s(v, e_window, c_window)}
        fn(store)
        if len(store["keys"]) > HELM_SMS_CONTENT_MAX:
            for k in sorted(store["keys"], key=lambda k: store["keys"][k]["t"])[:len(store["keys"]) - HELM_SMS_CONTENT_MAX]:
                store["keys"].pop(k, None)
        _save_json(path, store)


def inbound_content_gate(rec, now=None):
    """One content decision per inbound text, shared by the Alexandra forward
    and Helm. Handlers call it before forwarding. -> (duplicate, undo, checked).

    duplicate=True: drop the text for both sinks. On a new text the keys are
    recorded; the handler calls undo() only when the Alexandra forward fails
    (the phone then retries, and Helm's id store stops a second Helm wake).
    A Helm failure after this gate never rolls the content keys back.
    Test records and INBOUND_CONTENT_DEDUPE=0 skip the gate (checked=False, so
    Helm falls back to its own content check). A store error fails open.
    """
    noop = lambda: None  # noqa: E731
    if rec.get("test") or env("INBOUND_CONTENT_DEDUPE") == "0":
        return False, noop, False
    try:
        verdict, rule, undo = helm_sms_content_check(rec, now)
    except Exception as e:  # noqa: BLE001 - never block an inbound text on the store
        log.error("!!! inbound content check failed: %s (forwarding) !!!", type(e).__name__)
        return False, noop, False
    if verdict == "duplicate":
        log.info("inbound content duplicate rule=%s from=***%s via=%s: dropped for Alexandra and Helm",
                 rule, _tail4(str(rec.get("from") or "")), rec.get("via") or "sms")
        return True, noop, True
    return False, undo, True


def inbound_content_undo(undo):
    try:
        undo()
    except Exception as e:  # noqa: BLE001
        log.error("inbound content undo failed: %s", type(e).__name__)


def helm_forward_inbound_sms(rec, source_id=None, now=None, content_checked=False):
    """POST one inbound SMS to Helm. -> disabled|duplicate|ok|failed. Never raises.

    content_checked=True: the handler's inbound_content_gate already decided
    this text is new, so Helm skips its own content check and never rolls the
    shared content keys back on a failed post.
    """
    if not helm_sms_enabled():
        return "disabled"
    t0 = time.time()
    try:
        payload = helm_sms_payload(rec, source_id, now)
        mid = payload["message_id"]
        content_undo = lambda: None  # noqa: E731
        if not rec.get("test") and not content_checked:
            verdict, rule, content_undo = helm_sms_content_check(rec, now)
            if verdict == "duplicate":
                log.info("helm inbound_sms duplicate content rule=%s id=%s from=***%s via=%s",
                         rule, mid[:40], _tail4(str(payload.get("from") or "")), payload["via"])
                return "duplicate"
        if not helm_sms_claim(mid, now):
            content_undo()
            log.info("helm inbound_sms duplicate id=%s", mid[:40])
            return "duplicate"
    except Exception as e:  # noqa: BLE001
        log.error("!!! helm inbound_sms prepare failed: %s !!!", type(e).__name__)
        return "failed"
    src_at, lag_s = "-", "-"
    try:  # lag telemetry for relay-lag-alarm; never affects delivery
        _se = _helm_sms_epoch(rec.get("received_at"))
        if _se is not None:
            src_at = _helm_sms_et_iso(_se)
            lag_s = str(int(time.time() - _se))
    except Exception:  # noqa: BLE001
        pass
    hdr = helm_auth_header()
    try:
        status, err, attempts = post_json(env("HELM_TURO_WEBHOOK_URL"), payload,
                                          dict([hdr]) if hdr else None, _turo_timeout(), tries=2)
    except Exception as e:  # noqa: BLE001
        status, err, attempts = None, type(e).__name__, 1
    ms = int((time.time() - t0) * 1000)
    if status is not None:
        log.info("helm inbound_sms ok id=%s from=***%s via=%s len=%d id_src=%s attempts=%d ms=%d src_at=%s lag_s=%s -> %d",
                 mid[:40], _tail4(str(payload.get("from") or "")), payload["via"], len(payload["body"]),
                 payload["message_id_source"], attempts, ms, src_at, lag_s, status)
        return "ok"
    log.error("!!! helm inbound_sms FAILED id=%s via=%s attempts=%d ms=%d src_at=%s lag_s=%s error=%s !!!",
              mid[:40], payload["via"], attempts, ms, src_at, lag_s, _scrub(err))
    try:
        content_undo()
    except Exception as e:  # noqa: BLE001
        log.error("helm inbound_sms content undo failed: %s", type(e).__name__)
    try:
        helm_sms_unclaim(mid)  # a phone retry may try again
    except Exception as e:  # noqa: BLE001
        log.error("helm inbound_sms unclaim failed: %s", type(e).__name__)
    return "failed"


def helm_sms_spawn(rec, source_id=None, content_checked=False):
    """Handler hook: background, exception-proof, no-op unless the flag is on."""
    try:
        if helm_sms_enabled():
            _spawn(helm_forward_inbound_sms, (dict(rec), source_id, None, content_checked))
    except Exception as e:  # noqa: BLE001 - never affect the Alexandra path
        log.error("!!! helm inbound_sms spawn failed: %s !!!", type(e).__name__)
    textcheck_spawn(rec, source_id)


# Inbound 904 text -> Alexandra textcheck. One POST per message_id, after the
# handler has already accepted the text and dispatched Helm. Daemon thread.
# Unset URL or key: no request and no log. Failures stay in this thread.
# The guard below (TEXTCHECK_GUARD=0 turns it off) decides what is sent.
TEXTCHECK_TIMEOUT_S = 3.0
_textcheck_lock = threading.Lock()


def textcheck_authorization(key):
    """Authorization header value. Change the scheme here only."""
    return "Bearer " + str(key or "")


def _textcheck_seen_path():
    return _state_dir() / "textcheck_seen.json"


def _textcheck_received_at(raw, now=None):
    epoch = _helm_sms_epoch(raw)
    if epoch is None:
        epoch = time.time() if now is None else now
    from datetime import datetime, timezone
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def textcheck_payload(rec, source_id=None, now=None):
    """Normalized 904 record -> {line, from, to, body, received_at, message_id}."""
    now = time.time() if now is None else now
    frm = None if rec.get("from") is None else str(rec.get("from"))
    body = rec.get("body")
    mid, _src = helm_sms_message_id(source_id, frm, body, rec.get("received_at"), now)
    return {
        "line": LINE_904,
        "from": frm,
        "to": LINE_904,
        "body": "" if body is None else str(body),
        "received_at": _textcheck_received_at(rec.get("received_at"), now),
        "message_id": mid,
    }


def _textcheck_claim(mid, now):
    path = _textcheck_seen_path()
    with _textcheck_lock:
        try:
            seen = _load_json(path)
        except Exception:  # noqa: BLE001
            seen = {}
        if not isinstance(seen, dict):
            seen = {}
        seen = {k: v for k, v in seen.items()
                if isinstance(v, (int, float)) and now - float(v) <= HELM_SMS_SEEN_TTL_S}
        if mid in seen:
            return False
        seen[mid] = now
        if len(seen) > HELM_SMS_SEEN_MAX:
            for k in sorted(seen, key=seen.get)[:len(seen) - HELM_SMS_SEEN_MAX]:
                seen.pop(k, None)
        try:
            _save_json(path, seen)
        except OSError:
            return True
    return True


# Textcheck pre-filter and burst guard. Only this webhook is affected; the
# Alexandra forward and the Helm post keep their own behavior. State lives in
# <state>/textcheck_guard.json: salted hashes for seen content and senders,
# wake times for the cap, and held messages until their batch is sent.
TEXTCHECK_COALESCE_S = 90.0
TEXTCHECK_CAP_MAX = 6
TEXTCHECK_CAP_WINDOW_S = 600.0
TEXTCHECK_REPEAT_TTL_S = 24 * 3600
TEXTCHECK_REPEAT_LONG = 30
TEXTCHECK_REFRESH_S = 20.0
TEXTCHECK_STATE_MAX = 2000
TEXTCHECK_BATCH_MAX = 20

_TC_STATUS_RE = re.compile(r"(^|[:_.-])(status|delivered|delivery|sent|failed|receipt|dlr)($|[:_.-])", re.I)
_TC_READ_RE = re.compile(r"(^|[:_.-])(read|typing|seen|is_typing|composing)($|[:_.-])", re.I)
_TC_OUT_DIRS = frozenset({"outbound", "out", "outgoing", "sent", "outbox", "send"})
_TC_ECHO_RE = re.compile(r"^(you|me)\s*:\s+\S", re.I)
_TC_READ_BODY_RE = re.compile(
    r"^(typing(\.\.\.|…)?|.{0,64}\b(is|are) typing(\.\.\.|…)?|(message |read )?read receipt|"
    r"delivery receipt|(message )?(delivered|read|seen) at .*)$", re.I)
_TC_SYSTEM_BODY_RE = re.compile(
    r"^(\d+ new messages?|new messages?|messages? is doing work in the background.*|"
    r"(now )?(using|chatting with) rcs.*|chat features? .*(turned|enabled|connected).*|"
    r".*\bturned (on|off) (rcs|chat features?)\b.*|.{0,64}\b(joined|left) the (group|chat|conversation)|"
    r".*\bis now using rcs.*|rcs (chat|messaging) (connected|disconnected|setup|setting up).*|"
    r"(missed call|you have a new voicemail|new voicemail)|"
    r".*\b\d+ messages? (to .*)?(was|were) not sent.*|message not sent.*|you('|’)ve been unsubscribed.*|"
    r"you have (successfully )?been unsubscribed.*|you are (now )?(unsubscribed|subscribed).*)$", re.I)
_TC_SYSTEM_NAMES = frozenset({"messages", "google messages", "android system", "system", "system ui"})


def _tc_num_env(name, default, lo=0.0):
    try:
        v = float(env(name) or default)
    except ValueError:
        return default
    return v if v == v and v >= lo else default


def _tc_sender(frm):
    """Canonical sender key: NANP, short-code digits, or case-folded name."""
    s = " ".join(str(frm or "").split())
    if s.lower().startswith("unknown sender"):
        s = s[len("unknown sender"):].strip()
    num = normalize_nanp(s)
    if num:
        return num
    if re.fullmatch(r"\+?[\d\s().-]+", s):
        digits = re.sub(r"\D", "", s)
        if digits:
            return digits
    return s.casefold()


def _tc_fields(rec):
    raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
    inner = raw.get("payload") if isinstance(raw.get("payload"), dict) else {}
    out = {}
    for src in (inner, raw, rec):
        for k, v in src.items():
            if isinstance(v, (str, int, float, bool)):
                out.setdefault(str(k).lower(), v)
    return out


def textcheck_filter_reason(rec):
    """None for a genuine inbound text to 904, else the drop reason."""
    f = _tc_fields(rec)
    raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
    for name in ("event", "event_type", "eventtype", "type", "kind", "message_type", "status", "messagestatus"):
        val = str(f.get(name) or "").strip()
        if not val or val.lower() in ("sms:received", "received", "sms", "mms", "rcs", "inbound"):
            continue
        if _TC_READ_RE.search(val):
            return "read-or-typing"
        if _TC_STATUS_RE.search(val):
            return "status-callback"
    if str(f.get("direction") or "").strip().lower() in _TC_OUT_DIRS or f.get("from_me") in (True, "true", 1, "1"):
        return "outbound-echo"
    if rec.get("line") not in (None, "", LINE_904):
        return "wrong-line"
    sender = _tc_sender(rec.get("from"))
    if not sender:
        return "no-sender"
    if sender == LINE_904 or sender in ("you", "me"):
        return "outbound-echo"
    body = " ".join(str(rec.get("body") or "").split())
    if not body or _placeholder(body):
        return "empty-body"
    rcs = str(rec.get("via") or "").startswith("rcs")
    pkg = str(raw.get("package") or "")
    if rcs and pkg and not _placeholder(pkg) and pkg != RCS_PACKAGE:
        return "not-messages-app"
    if rcs and raw.get("ongoing") in (True, "true", "True", 1, "1"):
        return "system-message"
    if rcs and _TC_ECHO_RE.match(body):
        return "outbound-echo"
    if _TC_READ_BODY_RE.match(body):
        return "read-or-typing"
    if sender in _TC_SYSTEM_NAMES or _TC_SYSTEM_BODY_RE.match(body):
        return "system-message"
    return None


def _tc_log(decision, payload, via, reason="-", n=1):
    log.info("textcheck %s reason=%s id=%s from=***%s via=%s n=%d", decision, reason,
             str(payload.get("message_id") or "-")[:40], _tail4(_tc_sender(payload.get("from"))), via or "sms", n)


def _tc_guard_path():
    return _state_dir() / "textcheck_guard.json"


def _tc_mutate(fn, now):
    with _textcheck_lock:
        path = _tc_guard_path()
        st = _load_json(path)
        if not isinstance(st.get("salt"), str) or len(st["salt"]) < 32:
            import secrets
            st = {"salt": secrets.token_hex(16)}
        for k in ("content", "senders", "held"):
            if not isinstance(st.get(k), dict):
                st[k] = {}
        st["content"] = {k: v for k, v in st["content"].items()
                         if isinstance(v, dict) and now - float(v.get("t") or 0) <= TEXTCHECK_REPEAT_TTL_S}
        st["senders"] = {k: v for k, v in st["senders"].items()
                         if isinstance(v, dict) and now - float(v.get("t") or 0) <= TEXTCHECK_REPEAT_TTL_S}
        st["wakes"] = [t for t in st.get("wakes") or [] if isinstance(t, (int, float)) and now - t < TEXTCHECK_CAP_WINDOW_S]
        result = fn(st)
        for k in ("content", "senders"):
            extra = len(st[k]) - TEXTCHECK_STATE_MAX
            if extra > 0:
                for key in sorted(st[k], key=lambda x: st[k][x].get("t", 0))[:extra]:
                    st[k].pop(key, None)
        _save_json(path, st)
        return result


def _tc_repeat(st, rec, sender, now, last_send):
    """Content dedupe for replayed texts. Records new ones. -> reason or None."""
    body = _text_key(rec.get("body"))
    salt = st["salt"]
    rcs = str(rec.get("via") or "").startswith("rcs")
    epoch = _helm_sms_epoch(rec.get("received_at"))
    named = bool(rcs and not normalize_nanp(sender) and not sender.isdigit())
    ckey = _helm_sms_hash(salt, "c", sender, body)
    bkey = _helm_sms_hash(salt, "b", body) if len(body) >= 30 else None
    content = st["content"]
    prev = content.get(ckey)
    stable = epoch is not None and not rcs
    reason = None
    if prev:
        if stable:
            if prev.get("e") is not None and abs(prev["e"] - epoch) < 1:
                reason = "duplicate-content"
            elif prev.get("rcs") and prev["t"] >= epoch - HELM_SMS_XPATH_TOL_S:
                reason = "duplicate-xpath"
        elif len(body) >= TEXTCHECK_REPEAT_LONG or last_send is None or last_send <= prev["t"]:
            reason = "replay"
        else:
            last = st.get("last") or {}
            if last.get("s") != _helm_sms_hash(salt, "s", sender) and now - float(last.get("t") or 0) <= TEXTCHECK_REFRESH_S:
                reason = "replay-refresh"
    if reason is None and bkey and bkey in content:
        other = content[bkey]
        if other.get("s") != ckey and (named or other.get("named")):
            reason = "duplicate-xpath"
    if reason is None:
        content[ckey] = {"t": now, "rcs": rcs, "e": epoch if stable else None}
        if bkey:
            content[bkey] = {"t": now, "s": ckey, "named": named}
    st["last"] = {"t": now, "s": _helm_sms_hash(salt, "s", sender)}
    return reason


def _tc_batch(items):
    if len(items) == 1:
        return dict(items[0])
    out = dict(items[0])
    out["body"] = "\n".join(i.get("body") or "" for i in items)
    out["batched"] = len(items)
    out["messages"] = [{"message_id": i.get("message_id"), "received_at": i.get("received_at"),
                        "body": i.get("body")} for i in items]
    return out


def _tc_cap():
    return int(_tc_num_env("TEXTCHECK_CAP_MAX", TEXTCHECK_CAP_MAX, 1))


def _tc_window():
    return _tc_num_env("TEXTCHECK_COALESCE_S", TEXTCHECK_COALESCE_S, 0)


def _tc_wake(st, skey, now):
    st["wakes"].append(now)
    info = st["senders"].setdefault(skey, {})
    info.update(t=now, w=now)


def _tc_new_conversation(st, skey):
    return skey not in st["senders"]


def textcheck_decide(rec, payload, now):
    """-> (decision, reason, delay). decision: fire | filtered | queued | coalesced | capped."""
    reason = textcheck_filter_reason(rec)
    if reason:
        return "filtered", reason, 0.0
    sender = _tc_sender(rec.get("from"))
    num = normalize_nanp(sender)
    try:
        last_send = _helm_sms_last_send(num) if num else None
    except Exception:  # noqa: BLE001
        last_send = None
    body = str(rec.get("body") or "")
    via = rec.get("via") or "sms"
    exempt = bool(rec.get("test") or FC_SMS_APPROVE_RE.match(body))

    def fn(st):
        if not exempt:
            dup = _tc_repeat(st, rec, sender, now, last_send)
            if dup:
                return "filtered", dup, 0.0
        skey = _helm_sms_hash(st["salt"], "s", sender)
        window = _tc_window()
        first = _tc_new_conversation(st, skey)
        held = st["held"].get(skey)
        info = st["senders"].setdefault(skey, {"w": 0.0})
        info["t"] = now
        if held:
            held["items"] = (held["items"] + [payload])[-TEXTCHECK_BATCH_MAX:]
            return "coalesced", "burst", None
        if window > 0:
            due = max(now + window, float(info.get("w") or 0) + window)
            st["held"][skey] = {"due": due, "via": via, "new": first, "items": [payload]}
            return "queued", "new-conversation" if first else "inbound", due - now
        if len(st["wakes"]) >= _tc_cap() and not first:
            due = st["wakes"][0] + TEXTCHECK_CAP_WINDOW_S
            st["held"][skey] = {"due": due, "via": via, "new": False, "items": [payload]}
            return "capped", "global-cap", due - now
        _tc_wake(st, skey, now)
        return "fire", "new-conversation" if first else "inbound", 0.0
    return _tc_mutate(fn, now)


def _tc_schedule(delay, fn):
    timer = threading.Timer(max(0.0, delay) + 0.05, fn)
    timer.daemon = True
    timer.start()


def textcheck_flush(now=None, opener=None):
    """Send every held batch that is due. Never raises."""
    try:
        url, key = env("ALEXANDRA_TEXTCHECK_WEBHOOK_URL"), env("ALEXANDRA_TEXTCHECK_WEBHOOK_KEY")
        if not url or not key:
            return
        now = time.time() if now is None else now
        ready, waits = [], []

        def fn(st):
            for skey in sorted(st["held"], key=lambda k: st["held"][k].get("due", 0)):
                held = st["held"][skey]
                items = held.get("items") or []
                if not items:
                    st["held"].pop(skey)
                    continue
                if held.get("due", 0) > now:
                    continue
                new = bool(held.get("new"))
                over = len(st["wakes"]) >= _tc_cap()
                if over and not new:
                    held["due"] = st["wakes"][0] + TEXTCHECK_CAP_WINDOW_S
                    _tc_log("capped", items[0], held.get("via"), "global-cap", len(items))
                    waits.append(held["due"] - now)
                    continue
                st["held"].pop(skey)
                _tc_wake(st, skey, now)
                why = "new-conversation-over-cap" if over else (
                    "batch" if len(items) > 1 else ("new-conversation" if new else "inbound"))
                ready.append((_tc_batch(items), held.get("via"), len(items), why))
        _tc_mutate(fn, now)
        for payload, via, n, why in ready:
            _tc_log("fired", payload, via, why, n)
            _textcheck_send(url, key, payload, opener)
        if waits:
            _tc_schedule(min(waits), lambda: textcheck_flush(opener=opener))
    except Exception as e:  # noqa: BLE001
        log.error("textcheck flush failed: %s", type(e).__name__)


def textcheck_resume():
    """Startup: re-arm batches held across a restart."""
    try:
        if not env("ALEXANDRA_TEXTCHECK_WEBHOOK_URL") or not env("ALEXANDRA_TEXTCHECK_WEBHOOK_KEY"):
            return
        held = _load_json(_tc_guard_path()).get("held") or {}
        for h in held.values() if isinstance(held, dict) else ():
            _tc_schedule(float(h.get("due") or 0) - time.time(), textcheck_flush)
    except Exception as e:  # noqa: BLE001
        log.error("textcheck resume failed: %s", type(e).__name__)


def _textcheck_send(url, key, payload, opener=None):
    if env("TEXTCHECK_DRY_RUN") == "1":
        log.info("textcheck dry-run: not posted")
        return
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Authorization": textcheck_authorization(key),
    }
    post = opener or urllib.request.urlopen
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with post(req, timeout=TEXTCHECK_TIMEOUT_S) as resp:
            log.info("textcheck webhook sent status=%s", resp.status)
    except urllib.error.HTTPError as exc:
        log.info("textcheck webhook failed status=%s", exc.code)
    except Exception:
        log.info("textcheck webhook failed status=err")


def textcheck_post(rec, source_id=None, now=None, opener=None):
    """Filter, dedupe, coalesce, then POST. Swallows every error."""
    try:
        url = env("ALEXANDRA_TEXTCHECK_WEBHOOK_URL")
        key = env("ALEXANDRA_TEXTCHECK_WEBHOOK_KEY")
        if not url or not key:
            return
        now = time.time() if now is None else now
        payload = textcheck_payload(rec, source_id, now)
        via = rec.get("via") or "sms"
        guard = env("TEXTCHECK_GUARD") != "0"
        if guard:
            reason = textcheck_filter_reason(rec)
            if reason:
                _tc_log("filtered", payload, via, reason)
                return
        if not payload.get("message_id") or not _textcheck_claim(payload["message_id"], now):
            if guard:
                _tc_log("filtered", payload, via, "duplicate-id")
            return
        if guard:
            try:
                decision, reason, delay = textcheck_decide(rec, payload, now)
            except Exception as e:  # noqa: BLE001 - never lose a text on the guard store
                log.error("textcheck guard failed: %s (sending)", type(e).__name__)
                decision, reason, delay = "fire", "guard-error", 0.0
            if decision in ("queued", "coalesced", "capped"):
                _tc_log(decision, payload, via, reason)
                if delay is not None:
                    _tc_schedule(delay, lambda: textcheck_flush(opener=opener))
                return
            if decision == "filtered":
                _tc_log("filtered", payload, via, reason)
                return
            _tc_log("fired", payload, via, reason)
        _textcheck_send(url, key, payload, opener)
    except Exception:
        log.info("textcheck webhook failed status=err")


def textcheck_spawn(rec, source_id=None):
    """Daemon thread. No-op when either textcheck env var is unset."""
    try:
        if not env("ALEXANDRA_TEXTCHECK_WEBHOOK_URL") or not env("ALEXANDRA_TEXTCHECK_WEBHOOK_KEY"):
            return
        threading.Thread(
            target=textcheck_post, args=(dict(rec), source_id), daemon=True,
        ).start()
    except Exception:
        log.info("textcheck webhook failed status=err")
