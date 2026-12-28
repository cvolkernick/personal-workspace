"""904 photo capture: SMSGate mms:downloaded and companion RCS image uploads."""
import base64
import hashlib
import hmac
import json
import os
import stat
import threading
import time
import urllib.error
import urllib.request

import pytest

import bland_relay

HOOK = "/smsgate-secret-path"
RCS = "/rcs-secret-path"
RCS_TOKEN = "rcs-token-for-tests"
SG_KEY = "sg-signing-key"
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
JPG = b"\xff\xd8\xff\xe0" + b"\x00" * 64 + b"\xff\xd9"


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    for key in ("SMSGW_SIGNING_KEY", "MEDIA_PUBLIC_BASE", "MEDIA_LINK_TTL_H", "MEDIA_RETENTION_DAYS",
                "MEDIA_STORE_DIR", "RCS_HOOK_DISABLED", "ALEXANDRA_TEXTCHECK_WEBHOOK_URL",
                "ALEXANDRA_TEXTCHECK_WEBHOOK_KEY", "HELM_INBOUND_SMS_FORWARD"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("BLAND_RELAY_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("SMSGW_HOOK_PATH", HOOK.strip("/"))
    monkeypatch.setenv("RCS_HOOK_PATH", RCS.strip("/"))
    monkeypatch.setenv("RCS_HOOK_TOKEN", RCS_TOKEN)
    monkeypatch.setenv("MEDIA_PUBLIC_BASE", "https://media.example.test")
    monkeypatch.setenv("RCS_DEDUPE_WAIT_S", "0")
    monkeypatch.setenv("ALEXANDRA_ALERT_URL", "http://alexandra.invalid/alert")
    monkeypatch.setattr(bland_relay, "_spawn", lambda target, args=(): None)
    monkeypatch.setattr(bland_relay.time, "sleep", lambda _s: None)
    sent = []

    def fake_forward(body, timeout=10, call_id=None):
        sent.append(json.loads(body.decode()))
        return 200, "", 1

    monkeypatch.setattr(bland_relay, "forward", fake_forward)
    return sent


@pytest.fixture
def sent(isolated):
    return isolated


@pytest.fixture
def http():
    srv = bland_relay.ThreadingHTTPServer(("127.0.0.1", 0), bland_relay.H)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    host, port = srv.server_address
    try:
        yield f"http://{host}:{port}"
    finally:
        srv.shutdown()
        srv.server_close()


def post(base, path, body, headers=None):
    data = body if isinstance(body, bytes) else json.dumps(body).encode()
    hdrs = {"Content-Type": "application/json"}
    hdrs.update(headers or {})
    req = urllib.request.Request(base + path, data=data, headers=hdrs, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as err:
        raw = err.read().decode()
        return err.code, json.loads(raw) if raw else {}


def get(base, url):
    path = url.split("://", 1)[1].split("/", 1)[1]
    try:
        with urllib.request.urlopen(base + "/" + path, timeout=5) as resp:
            return resp.status, resp.headers.get("Content-Type"), resp.read()
    except urllib.error.HTTPError as err:
        return err.code, err.headers.get("Content-Type"), err.read()


def mms(mid="42", parts=((3, "image/jpeg", JPG),), sender="+12392701252", body=None, event_id="evt-1"):
    return {
        "deviceId": "dev1", "event": "mms:downloaded", "id": event_id,
        "payload": {
            "messageId": mid, "sender": sender, "recipient": "+19043343975", "simNumber": 1,
            "subject": None, "body": body, "receivedAt": "2026-12-28T22:42:40.000+00:00",
            "attachments": [
                {"partId": p, "contentType": ct, "name": None,
                 "size": None if d is None else len(d),
                 "data": None if d is None else base64.b64encode(d).decode()}
                for p, ct, d in parts
            ],
        },
    }


def test_mms_photo_stored_private_and_delivered_with_working_link(http, sent, tmp_path):
    status, obj = post(http, HOOK, mms(body="here is my card"))
    assert (status, obj["stored"]) == (200, 1)
    assert len(sent) == 1
    rec = sent[0]
    assert rec["kind"] == "inbound_media"
    assert rec["from"] == "+12392701252"
    assert rec["text"] == "here is my card"
    assert rec["via"] == "smsgate-mms"
    att = rec["attachments"][0]
    assert att["content_type"] == "image/jpeg"
    assert att["url"] in rec["body"]
    store = tmp_path / "state" / "media"
    files = [f for f in store.iterdir() if f.suffix == ".jpg"]
    assert len(files) == 1
    assert stat.S_IMODE(files[0].stat().st_mode) == 0o600
    assert stat.S_IMODE(store.stat().st_mode) == 0o700
    assert stat.S_IMODE((store / "index.json").stat().st_mode) == 0o600
    code, ctype, blob = get(http, att["url"])
    assert (code, ctype, blob) == (200, "image/jpeg", JPG)


def test_mms_retry_and_repeat_are_deduped_by_attachment(http, sent):
    assert post(http, HOOK, mms())[0] == 200
    status, obj = post(http, HOOK, mms(event_id="evt-retry"))
    assert status == 200 and obj.get("duplicate") is True
    assert len(sent) == 1


def test_two_different_photos_both_delivered(http, sent):
    post(http, HOOK, mms(mid="42", parts=((3, "image/jpeg", JPG),)))
    post(http, HOOK, mms(mid="43", parts=((3, "image/png", PNG),)))
    assert len(sent) == 2
    assert sent[0]["attachments"][0]["id"] != sent[1]["attachments"][0]["id"]


def test_multi_attachment_mms_one_delivery_with_all_links(http, sent):
    post(http, HOOK, mms(parts=((3, "image/jpeg", JPG), (4, "image/png", PNG), (2, "application/smil", b"<smil/>"))))
    assert len(sent) == 1
    assert len(sent[0]["attachments"]) == 2


def test_missing_attachment_data_is_reported_not_crashed(http, sent):
    status, obj = post(http, HOOK, mms(parts=((3, "image/jpeg", None),)))
    assert status == 200 and obj["missing"] == 1
    assert sent == []


def test_signature_required_when_signing_key_set(http, sent, monkeypatch):
    monkeypatch.setenv("SMSGW_SIGNING_KEY", SG_KEY)
    assert post(http, HOOK, mms())[0] == 401
    raw = json.dumps(mms()).encode()
    ts = str(int(time.time()))
    sig = hmac.new(SG_KEY.encode(), raw + ts.encode(), hashlib.sha256).hexdigest()
    status, obj = post(http, HOOK, raw, {"X-Timestamp": ts, "X-Signature": sig})
    assert status == 200 and obj["stored"] == 1


def test_sms_received_still_handled_as_before(http, sent, monkeypatch):
    body = {"event": "sms:received", "id": "s1", "payload": {"messageId": "m1", "message": "hello",
            "sender": "+12392701252", "receivedAt": "2026-12-28T22:42:30.000+00:00"}}
    status, obj = post(http, HOOK, body)
    assert status == 200
    assert sent and sent[0].get("body") == "hello" and "kind" not in sent[0]


def test_link_tamper_and_expiry(http, sent):
    post(http, HOOK, mms())
    url = sent[0]["attachments"][0]["url"]
    bad = url[:-1] + ("0" if url[-1] != "0" else "1")
    assert get(http, bad)[0] == 403
    aid = sent[0]["attachments"][0]["id"]
    exp = int(time.time()) - 5
    sig = bland_relay._media_sign(aid, exp)
    assert get(http, f"http://x/media/{aid}?exp={exp}&sig={sig}")[0] == 410
    assert get(http, "http://x/media/../../etc/passwd?exp=1&sig=2")[0] == 404


def test_forward_failure_returns_502_and_retry_delivers(http, sent, monkeypatch):
    calls = {"n": 0}

    def flaky(body, timeout=10, call_id=None):
        calls["n"] += 1
        if calls["n"] == 1:
            return None, "down", 2
        sent.append(json.loads(body.decode()))
        return 200, "", 1

    monkeypatch.setattr(bland_relay, "forward", flaky)
    assert post(http, HOOK, mms())[0] == 502
    status, obj = post(http, HOOK, mms())
    assert status == 200 and obj["stored"] == 1
    assert len(sent) == 1


def rcs_upload(data=PNG, sender="+12392701252", text="Image"):
    return {"kind": "rcs_media", "package": "com.google.android.apps.messaging", "sender": sender,
            "text": text, "posted_at": "2026-12-28T22:42:40Z", "notification_key": "k1",
            "attachments": [{"content_type": "image/png", "data": base64.b64encode(data).decode()}]}


def test_rcs_upload_requires_token_and_delivers(http, sent):
    assert post(http, RCS, rcs_upload())[0] == 401
    status, obj = post(http, RCS, rcs_upload(), {"Authorization": "Bearer " + RCS_TOKEN})
    assert status == 200 and obj["stored"] == 1
    rec = sent[0]
    assert rec["via"] == "rcs-media" and rec["channel"] == "rcs"
    assert rec["attachments"][0]["content_type"] == "image/png"
    assert get(http, rec["attachments"][0]["url"])[2] == PNG
    # Notification refresh re-posts the same image: deduped.
    status, obj = post(http, RCS, rcs_upload(), {"Authorization": "Bearer " + RCS_TOKEN})
    assert obj.get("duplicate") is True and len(sent) == 1
    # A different image from the same sender is new.
    status, obj = post(http, RCS, rcs_upload(data=JPG), {"Authorization": "Bearer " + RCS_TOKEN})
    assert obj["stored"] == 1 and len(sent) == 2


def test_plain_rcs_notification_unchanged(http, sent):
    body = {"package": "com.google.android.apps.messaging", "title": "+12392701252", "text": "hi there",
            "postedAt": "2026-12-28T22:42:30Z", "group_summary": False}
    status, obj = post(http, RCS, body, {"Authorization": "Bearer " + RCS_TOKEN})
    assert status == 200
    assert sent and sent[0]["body"] == "hi there"


def test_textcheck_receives_photo_notice(http, sent, monkeypatch):
    monkeypatch.setenv("ALEXANDRA_TEXTCHECK_WEBHOOK_URL", "http://textcheck.invalid/hook")
    monkeypatch.setenv("ALEXANDRA_TEXTCHECK_WEBHOOK_KEY", "k")
    monkeypatch.setenv("TEXTCHECK_GUARD", "0")
    posted = []

    class Resp:
        status = 200
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False

    def opener(req, timeout=None):
        posted.append(json.loads(req.data.decode()))
        return Resp()

    monkeypatch.setattr(bland_relay.urllib.request, "urlopen", urllib.request.urlopen)
    monkeypatch.setattr(bland_relay.threading.Thread, "start", lambda self: self.run())
    real = bland_relay._textcheck_send

    def capture(url, key, payload, opener_=None):
        posted.append(payload)

    monkeypatch.setattr(bland_relay, "_textcheck_send", capture)
    post(http, HOOK, mms())
    assert posted and "/media/" in posted[0]["body"]
    assert real is not None
