# Loaded by bland_relay.py into the bland_relay module namespace.
# Do not import this file directly.
# 904 photo capture: SMSGate mms:downloaded webhooks and RCS image uploads from
# a companion notification app on the 904 phone. Attachments are stored
# privately on the Pi and delivered to Alexandra as signed, expiring links.
if __name__ not in ("bland_relay", "__main__"):
    raise RuntimeError("load relay_media.py through bland_relay.py")

MEDIA_MAX_BODY = 24 * 1024 * 1024
MEDIA_LINK_TTL_DEFAULT_S = 7 * 24 * 3600
MEDIA_RETENTION_DEFAULT_DAYS = 30
MEDIA_ID_RE = re.compile(r"^[0-9a-f]{32}$")
MEDIA_ROUTE_PREFIX = "/media/"
MEDIA_IMAGE_EXT = {
    "image/jpeg": ".jpg", "image/jpg": ".jpg", "image/png": ".png", "image/gif": ".gif",
    "image/webp": ".webp", "image/heic": ".heic", "image/heif": ".heif", "image/bmp": ".bmp",
}
_media_lock = threading.Lock()


def media_dir():
    override = env("MEDIA_STORE_DIR")
    return Path(override) if override else _state_dir() / "media"


def _media_index_path():
    return media_dir() / "index.json"


def _media_ensure_dir():
    d = media_dir()
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    return d


def _media_load_index():
    data = _load_json(_media_index_path())
    return data if isinstance(data, dict) else {}


def _media_save_index(index):
    _media_ensure_dir()
    _save_json(_media_index_path(), index)


def _media_link_ttl_s():
    try:
        hours = float(env("MEDIA_LINK_TTL_H") or 0)
    except ValueError:
        hours = 0
    return int(hours * 3600) if hours > 0 else MEDIA_LINK_TTL_DEFAULT_S


def _media_retention_s():
    try:
        days = float(env("MEDIA_RETENTION_DAYS") or 0)
    except ValueError:
        days = 0
    return (days if days > 0 else MEDIA_RETENTION_DEFAULT_DAYS) * 86400


def _media_link_key():
    """HMAC key for signed links: derived from an existing relay secret, never stored."""
    for name in ("RCS_HOOK_TOKEN", "SEND_TOKEN", "FWD_TOKEN"):
        val = env(name)
        if val:
            return hmac.new(val.encode(), b"bland-relay media link v1", hashlib.sha256).digest()
    return None


def media_attachment_id(source, *parts):
    raw = "\n".join([source] + [str(p if p is not None else "") for p in parts])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _media_sign(aid, exp):
    key = _media_link_key()
    if key is None:
        return None
    return hmac.new(key, ("%s\n%d" % (aid, exp)).encode(), hashlib.sha256).hexdigest()


def _media_public_base(headers=None):
    base = env("MEDIA_PUBLIC_BASE").rstrip("/")
    if base:
        return base
    if headers is not None:
        host = (headers.get("X-Forwarded-Host") or headers.get("Host") or "").strip()
        if host and not host.startswith(("127.", "localhost", "[::1]")) and re.fullmatch(r"[A-Za-z0-9.:\-]+", host):
            proto = (headers.get("X-Forwarded-Proto") or "https").split(",")[0].strip() or "https"
            return "%s://%s" % (proto, host)
    return ""


def media_link(aid, headers=None, now=None):
    now = time.time() if now is None else now
    exp = int(now + _media_link_ttl_s())
    sig = _media_sign(aid, exp)
    if sig is None:
        return None, None
    return "%s%s%s?exp=%d&sig=%s" % (_media_public_base(headers), MEDIA_ROUTE_PREFIX, aid, exp, sig), exp


def _media_sniff(data, declared):
    declared = (declared or "").split(";")[0].strip().lower()
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[4:12] in (b"ftypheic", b"ftypheix", b"ftypmif1", b"ftypheif"):
        return "image/heic"
    if data[:4] == b"%PDF":
        return "application/pdf"
    return declared or "application/octet-stream"


def _media_ext(ctype):
    if ctype in MEDIA_IMAGE_EXT:
        return MEDIA_IMAGE_EXT[ctype]
    if ctype == "application/pdf":
        return ".pdf"
    return ".bin"


def _media_prune_locked(index, now):
    keep = _media_retention_s()
    for aid in [k for k, v in index.items() if now - float(v.get("stored_at") or 0) > keep]:
        try:
            (media_dir() / index[aid].get("file", "")).unlink()
        except OSError:
            pass
        index.pop(aid, None)


def media_store(aid, data, declared_type, meta, now=None):
    """Write one attachment (mode 600). -> index entry. Existing id is kept."""
    now = time.time() if now is None else now
    with _media_lock:
        index = _media_load_index()
        if aid in index and (media_dir() / index[aid].get("file", "")).is_file():
            return index[aid]
        d = _media_ensure_dir()
        ctype = _media_sniff(data, declared_type)
        fname = aid + _media_ext(ctype)
        tmp = d / (fname + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.chmod(tmp, 0o600)
        os.replace(tmp, d / fname)
        entry = dict(meta)
        entry.update({
            "file": fname,
            "content_type": ctype,
            "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
            "stored_at": now,
            "delivered": False,
        })
        index[aid] = entry
        _media_prune_locked(index, now)
        _media_save_index(index)
        return entry


def _media_mark_delivered(aids, now=None):
    now = time.time() if now is None else now
    with _media_lock:
        index = _media_load_index()
        for aid in aids:
            if aid in index:
                index[aid]["delivered"] = True
                index[aid]["delivered_at"] = now
        _media_save_index(index)


def _media_entry(aid):
    with _media_lock:
        return _media_load_index().get(aid)


def _media_decode_b64(raw):
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        return base64.b64decode(raw, validate=False)
    except Exception:  # noqa: BLE001
        return None


def _media_sender(raw_sender, name_hint=None):
    """-> (from value, sender_name). Maps RCS contact names through RCS_NAME_MAP."""
    num = normalize_nanp(raw_sender)
    if num:
        return num, name_hint
    title = " ".join(str(raw_sender or name_hint or "").split())
    if title:
        mapped = rcs_name_map().get(title.casefold())
        if mapped:
            return mapped, title
        return "unknown sender %s" % title[:80], title
    return None, None


def _media_deliver(frm, sender_name, text, subject, received_at, via, channel, items, missing, headers, test=False):
    """Forward one photo message to Alexandra (alert webhook + textcheck). -> ok bool."""
    links = []
    for it in items:
        url, exp = media_link(it["id"], headers)
        links.append({
            "id": it["id"],
            "content_type": it.get("content_type"),
            "name": it.get("name"),
            "size": it.get("size"),
            "url": url,
            "expires_at": None if exp is None else time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(exp)),
        })
    caption = " ".join(x for x in (str(subject or "").strip(), str(text or "").strip()) if x)
    n = len(links)
    label = "[%d photo%s]" % (n, "" if n == 1 else "s") if n else "[photo unavailable]"
    lines = [caption] if caption else []
    lines.append(label)
    for lk in links:
        if lk["url"]:
            lines.append(lk["url"])
    if missing:
        lines.append("%d attachment(s) arrived without data" % missing)
    body = "\n".join(lines)
    rec = {
        "source": "t-mobile-904-forwarder",
        "channel": channel,
        "kind": "inbound_media",
        "line": LINE_904,
        "from": frm,
        "body": body,
        "text": caption,
        "received_at": received_at,
        "relayed_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "via": via,
        "sender_name": sender_name,
        "attachments": links,
        "test": bool(test),
    }
    status, err, attempts = forward(json.dumps(rec, ensure_ascii=False).encode("utf-8"))
    if status is None:
        _spawn(alert_failure, ("904-media", err, attempts))
        return False
    try:
        textcheck_spawn(dict(rec, raw={}), "media:" + (items[0]["id"] if items else hashlib.sha256(body.encode()).hexdigest()[:16]))
    except Exception as e:  # noqa: BLE001
        log.info("media textcheck spawn failed: %s", type(e).__name__)
    return True


def _media_process_items(frm, sender_name, text, subject, received_at, via, channel, candidates, missing, headers):
    """Store new attachments, deliver undelivered ones once. -> (status, obj)."""
    fresh = []
    dup = 0
    for c in candidates:
        entry = _media_entry(c["id"])
        if entry is not None and entry.get("delivered"):
            dup += 1
            continue
        stored = media_store(c["id"], c["data"], c.get("content_type"), {
            "from": frm, "via": via, "name": c.get("name"), "message_id": c.get("message_id"),
            "part_id": c.get("part_id"),
        })
        fresh.append(dict(stored, id=c["id"], name=c.get("name")))
    tail = _tail4(frm or "")
    if not fresh:
        if dup:
            log.info("media duplicate: from=***%s via=%s n=%d", tail, via, dup)
            return 200, {"ok": True, "duplicate": True}
        if missing:
            log.warning("media: %d attachment(s) without data from=***%s via=%s", missing, tail, via)
            return 200, {"ok": True, "stored": 0, "missing": missing}
        return 200, {"ok": True, "ignored": "no attachments"}
    if frm:
        try:
            note_inbound(frm if normalize_nanp(frm) else None, text or "", via=via)
        except Exception as e:  # noqa: BLE001
            log.error("inbound note failed: %s", type(e).__name__)
    if not _media_deliver(frm, sender_name, text, subject, received_at, via, channel, fresh, missing, headers):
        log.warning("media forward failed: from=***%s via=%s n=%d", tail, via, len(fresh))
        return 502, {"ok": False, "error": "forward failed"}
    _media_mark_delivered([f["id"] for f in fresh])
    log.info("media delivered: from=***%s via=%s n=%d dup=%d missing=%d", tail, via, len(fresh), dup, missing)
    return 200, {"ok": True, "stored": len(fresh), "duplicate": dup}


def media_handle_mms(data, headers=None):
    """SMSGate mms:downloaded (or mms:batch:downloaded) envelope. -> (status, obj)."""
    event = data.get("event")
    if event == "mms:batch:downloaded":
        p = data.get("payload") if isinstance(data.get("payload"), dict) else {}
        msgs = p.get("messages") if isinstance(p.get("messages"), list) else []
        worst = (200, {"ok": True, "stored": 0})
        total = 0
        for m in msgs:
            if isinstance(m, dict):
                st, obj = media_handle_mms({"event": "mms:downloaded", "deviceId": data.get("deviceId"), "payload": m}, headers)
                if st == 502:
                    return st, obj
                total += int(obj.get("stored") or 0)
        return worst[0], {"ok": True, "stored": total}
    if event == "mms:received" or event == "mms:batch:received":
        log.info("smsgate webhook: %s noted (metadata only)", event)
        return 200, {"ok": True, "ignored": "mms metadata"}
    p = data.get("payload") if isinstance(data.get("payload"), dict) else {}
    device = str(data.get("deviceId") or "")
    mid = str(p.get("messageId") or "")
    frm, sender_name = _media_sender(p.get("sender"))
    if not frm:
        log.warning("mms:downloaded without sender")
        return 400, {"ok": False, "error": "bad payload"}
    candidates, missing = [], 0
    atts = p.get("attachments") if isinstance(p.get("attachments"), list) else []
    for i, a in enumerate(atts):
        if not isinstance(a, dict):
            continue
        ctype = str(a.get("contentType") or "")
        if ctype.lower() in ("application/smil", "text/plain"):
            continue
        part = a.get("partId", i)
        blob = _media_decode_b64(a.get("data"))
        if not blob:
            missing += 1
            continue
        aid = media_attachment_id("mms", device, mid, part, hashlib.sha256(blob).hexdigest())
        candidates.append({"id": aid, "data": blob, "content_type": ctype, "name": a.get("name"),
                           "message_id": mid, "part_id": part})
    return _media_process_items(frm, sender_name, p.get("body"), p.get("subject"), p.get("receivedAt"),
                                "smsgate-mms", "mms", candidates, missing, headers)


def media_is_rcs_upload(body):
    try:
        data = json.loads(body)
    except Exception:  # noqa: BLE001
        return None
    if isinstance(data, dict) and str(data.get("kind") or "") == "rcs_media":
        return data
    return None


def media_handle_rcs(data, headers=None):
    """Companion app upload: {kind: rcs_media, sender|title|number, text, posted_at,
    notification_key, attachments: [{content_type, name, data(base64), id?}]}."""
    pkg = str(data.get("package") or "")
    if pkg and pkg != RCS_PACKAGE:
        return 200, {"ok": True, "ignored": "package"}
    sender = data.get("number") or data.get("sender") or data.get("title")
    frm, sender_name = _media_sender(sender, data.get("title"))
    if not frm:
        return 400, {"ok": False, "error": "no sender"}
    atts = data.get("attachments") if isinstance(data.get("attachments"), list) else []
    if not atts and data.get("data"):
        atts = [{"content_type": data.get("content_type"), "data": data.get("data"), "name": data.get("name")}]
    key = str(data.get("notification_key") or data.get("key") or "")
    posted = data.get("posted_at") or data.get("postedAt") or ""
    candidates, missing = [], 0
    for i, a in enumerate(atts):
        if not isinstance(a, dict):
            continue
        blob = _media_decode_b64(a.get("data"))
        if not blob:
            missing += 1
            continue
        digest = hashlib.sha256(blob).hexdigest()
        # Same image re-posted by a notification refresh has the same bytes; key on
        # sender + content so refreshes collapse, while a different photo is new.
        aid = media_attachment_id("rcs", normalize_nanp(frm) or frm, digest)
        candidates.append({"id": aid, "data": blob, "content_type": a.get("content_type"),
                           "name": a.get("name"), "message_id": key or str(posted), "part_id": i})
    return _media_process_items(frm, sender_name, data.get("text"), None, posted or None,
                                "rcs-media", "rcs", candidates, missing, headers)


def media_serve(handler):
    """GET /media/<id>?exp=&sig= -> the stored file while the signature is valid."""
    split = urllib.parse.urlsplit(handler.path)
    aid = split.path[len(MEDIA_ROUTE_PREFIX):]
    if not MEDIA_ID_RE.fullmatch(aid):
        return handler._send(404, {"ok": False, "error": "not found"})
    q = urllib.parse.parse_qs(split.query)
    try:
        exp = int((q.get("exp") or [""])[0])
    except ValueError:
        exp = 0
    sig = (q.get("sig") or [""])[0].strip().lower()
    want = _media_sign(aid, exp)
    if not want or not sig or not hmac.compare_digest(want, sig):
        log.info("media link refused: bad signature")
        return handler._send(403, {"ok": False, "error": "bad signature"})
    if time.time() > exp:
        return handler._send(410, {"ok": False, "error": "link expired"})
    entry = _media_entry(aid)
    path = media_dir() / entry["file"] if entry else None
    if not entry or not path.is_file():
        return handler._send(404, {"ok": False, "error": "not found"})
    blob = path.read_bytes()
    try:
        handler.send_response(200)
        handler.send_header("Content-Type", entry.get("content_type") or "application/octet-stream")
        handler.send_header("Content-Length", str(len(blob)))
        handler.send_header("Cache-Control", "private, no-store")
        handler.send_header("X-Content-Type-Options", "nosniff")
        handler.send_header("Content-Disposition", "inline; filename=\"%s\"" % entry["file"])
        handler.end_headers()
        handler.wfile.write(blob)
    except (BrokenPipeError, ConnectionResetError):
        handler.close_connection = True
    log.info("media link served: id=%s size=%d", aid[:8], len(blob))
    return None
