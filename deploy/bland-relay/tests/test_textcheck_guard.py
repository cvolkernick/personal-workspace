"""Textcheck pre-filter, replay dedupe, debounce and global cap."""

import json
import logging

import pytest

import bland_relay

URL = "https://textcheck.example.invalid/hook"
KEY = "textcheck-test-key"
A = "+19045550199"
B = "+19045550198"
C = "+19045550197"
T0 = 1_800_000_000.0


class Resp:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


@pytest.fixture
def rig(monkeypatch, tmp_path):
    for key in ("TEXTCHECK_GUARD", "TEXTCHECK_DRY_RUN", "TEXTCHECK_COALESCE_S", "TEXTCHECK_CAP_MAX"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("ALEXANDRA_TEXTCHECK_WEBHOOK_URL", URL)
    monkeypatch.setenv("ALEXANDRA_TEXTCHECK_WEBHOOK_KEY", KEY)
    monkeypatch.setenv("BLAND_RELAY_STATE_DIR", str(tmp_path))
    sent, timers = [], []

    def opener(req, timeout=None):
        sent.append(json.loads(req.data.decode()))
        return Resp()

    monkeypatch.setattr(bland_relay, "_tc_schedule", lambda delay, fn: timers.append(delay))
    n = [0]

    def post(body="need a car", frm=A, at=0.0, via=None, mid=None, **extra):
        n[0] += 1
        rec = {"from": frm, "body": body, "received_at": T0 + at, "line": bland_relay.LINE_904}
        if via:
            rec["via"] = via
        rec.update(extra)
        bland_relay.textcheck_flush(now=T0 + at, opener=opener)
        bland_relay.textcheck_post(rec, mid or "smsgate:m%d" % n[0], now=T0 + at, opener=opener)

    def settle():
        held = bland_relay._load_json(bland_relay._tc_guard_path()).get("held") or {}
        while held:
            bland_relay.textcheck_flush(now=min(h["due"] for h in held.values()), opener=opener)
            held = bland_relay._load_json(bland_relay._tc_guard_path()).get("held") or {}

    def flush(at):
        bland_relay.textcheck_flush(now=T0 + at, opener=opener)

    return type("Rig", (), {"post": staticmethod(post), "flush": staticmethod(flush),
                            "settle": staticmethod(settle), "sent": sent, "timers": timers,
                            "dir": tmp_path})


def rec(**kw):
    base = {"from": A, "body": "Is the car available?", "line": bland_relay.LINE_904}
    base.update(kw)
    return base


@pytest.mark.parametrize("kw,reason", [
    ({"raw": {"event": "sms:delivered"}}, "status-callback"),
    ({"raw": {"status": "failed"}}, "status-callback"),
    ({"raw": {"event": "message.read"}}, "read-or-typing"),
    ({"via": "rcs-notification", "body": "Sam is typing..."}, "read-or-typing"),
    ({"raw": {"direction": "outbound"}}, "outbound-echo"),
    ({"from": bland_relay.LINE_904}, "outbound-echo"),
    ({"via": "rcs-notification", "body": "You: see you at 3"}, "outbound-echo"),
    ({"body": "   "}, "empty-body"),
    ({"body": None}, "empty-body"),
    ({"body": "%text%"}, "empty-body"),
    ({"from": None}, "no-sender"),
    ({"from": "unknown sender None", "via": "rcs-notification", "body": "3 new messages"}, "system-message"),
    ({"from": "unknown sender Messages", "via": "rcs-notification"}, "system-message"),
    ({"via": "rcs-notification", "raw": {"package": bland_relay.RCS_PACKAGE, "ongoing": True}}, "system-message"),
    ({"via": "rcs-notification", "raw": {"package": "com.example.other"}}, "not-messages-app"),
    ({"line": "+19065550100"}, "wrong-line"),
])
def test_noise_is_filtered(kw, reason):
    assert bland_relay.textcheck_filter_reason(rec(**kw)) == reason


@pytest.mark.parametrize("kw", [
    {},
    {"raw": {"event": "sms:received", "payload": {"recipient": bland_relay.LINE_904}}},
    {"from": "63541", "body": "Your Turo trip starts in 30 minutes. Reply STOP to opt out."},
    {"from": "unknown sender Ariel", "via": "rcs-notification", "body": "Image",
     "raw": {"package": bland_relay.RCS_PACKAGE, "ongoing": False, "category": "msg"}},
    {"body": "Sent"},
    {"body": "I read your message"},
    {"body": "You: what do you think?"},
])
def test_genuine_texts_pass(kw):
    assert bland_relay.textcheck_filter_reason(rec(**kw)) is None


def test_filtered_event_is_logged_without_body(rig, caplog):
    caplog.set_level(logging.INFO)
    rig.post("secret words here", raw={"event": "sms:sent"})
    rig.settle()
    assert rig.sent == []
    assert "textcheck filtered reason=status-callback" in caplog.text
    assert "secret words" not in caplog.text and A not in caplog.text


def test_duplicate_id_logged(rig, caplog):
    caplog.set_level(logging.INFO)
    rig.post(mid="smsgate:x")
    rig.post("other", at=500, mid="smsgate:x")
    rig.settle()
    assert len(rig.sent) == 1
    assert "reason=duplicate-id" in caplog.text


def test_notification_replay_after_reply_dropped(rig, caplog):
    caplog.set_level(logging.INFO)
    body = "I thought another car had been lined up back in November"
    rig.post(body, via="rcs-notification")
    (rig.dir / "sms_send_state.json").write_text(json.dumps({"sends": [{"to": A, "at": T0 + 300}]}))
    rig.post(body, at=900, via="rcs-notification")
    rig.settle()
    assert len(rig.sent) == 1
    assert "reason=replay" in caplog.text


def test_short_repeat_after_reply_passes(rig):
    rig.post("Yes", via="rcs-notification")
    (rig.dir / "sms_send_state.json").write_text(json.dumps({"sends": [{"to": A, "at": T0 + 300}]}))
    rig.post("Yes", at=900, via="rcs-notification")
    rig.settle()
    assert len(rig.sent) == 2


def test_short_replay_in_notification_refresh_dropped(rig, caplog):
    caplog.set_level(logging.INFO)
    rig.post("Hey", via="rcs-notification")
    (rig.dir / "sms_send_state.json").write_text(json.dumps({"sends": [{"to": A, "at": T0 + 300}]}))
    rig.post("promo text from someone else", frm=B, at=9000)
    rig.post("Hey", at=9008, via="rcs-notification")
    rig.settle()
    assert [s["from"] for s in rig.sent] == [A, B]
    assert "reason=replay-refresh" in caplog.text


def test_short_code_replayed_as_unknown_sender_dropped(rig):
    body = "Account notice about your balance, call us today"
    rig.post(body, frm="636424")
    rig.post(body, frm="unknown sender 636424", at=3 * 3600, via="rcs-notification")
    rig.settle()
    assert len(rig.sent) == 1


def test_named_copy_of_numbered_text_dropped(rig):
    body = "Please pick the car up tomorrow morning at nine"
    rig.post(body)
    rig.post(body, frm="unknown sender Sam", at=7200, via="rcs-notification")
    rig.settle()
    assert len(rig.sent) == 1


def test_sms_repeat_with_new_carrier_time_passes(rig):
    body = "Is the Kia Rio still available for this weekend?"
    rig.post(body)
    rig.post(body, at=600)
    rig.settle()
    assert len(rig.sent) == 2


def test_replay_memory_expires_after_ttl(rig):
    body = "Are there any updates on the car at all?"
    rig.post(body, via="rcs-notification")
    rig.post(body, at=bland_relay.TEXTCHECK_REPEAT_TTL_S + 60, via="rcs-notification")
    rig.settle()
    assert len(rig.sent) == 2


def test_state_keeps_hashes_not_bodies(rig):
    rig.post("a distinctive private sentence")
    rig.settle()
    raw = (rig.dir / "textcheck_guard.json").read_text()
    assert "distinctive" not in raw and A not in raw


def test_burst_is_coalesced_into_one_wake(rig, caplog):
    caplog.set_level(logging.INFO)
    rig.post("first")
    rig.post("second", at=10)
    rig.post("third", at=40)
    assert rig.sent == []
    assert rig.timers == [90]
    rig.flush(89)
    assert rig.sent == []
    rig.flush(90)
    assert len(rig.sent) == 1
    batch = rig.sent[0]
    assert batch["body"] == "first\nsecond\nthird" and batch["batched"] == 3 and batch["from"] == A
    assert [m["body"] for m in batch["messages"]] == ["first", "second", "third"]
    rig.flush(400)
    assert len(rig.sent) == 1
    assert "textcheck queued reason=new-conversation" in caplog.text
    assert caplog.text.count("textcheck coalesced reason=burst") == 2
    assert "textcheck fired reason=batch" in caplog.text and "n=3" in caplog.text


def test_single_message_keeps_plain_shape(rig):
    rig.post("one")
    rig.flush(90)
    assert set(rig.sent[0]) == {"line", "from", "to", "body", "received_at", "message_id"}
    assert rig.sent[0]["body"] == "one"


def test_senders_batch_separately(rig):
    rig.post("hi", frm=A)
    rig.post("hello", frm=B, at=1)
    rig.post("again", frm=A, at=2)
    rig.settle()
    assert [(s["from"], s["body"]) for s in rig.sent] == [(A, "hi\nagain"), (B, "hello")]


def test_at_most_one_wake_per_sender_per_window(rig, monkeypatch):
    monkeypatch.setenv("TEXTCHECK_COALESCE_S", "60")
    rig.post("one")
    rig.flush(60)
    rig.post("two", at=61)
    rig.flush(100)
    assert len(rig.sent) == 1
    rig.flush(121)
    assert [s["body"] for s in rig.sent] == ["one", "two"]


def test_held_batch_survives_restart(rig):
    rig.post("one")
    rig.post("two", at=5)
    rig.timers.clear()
    bland_relay.textcheck_resume()
    assert len(rig.timers) == 1
    rig.settle()
    assert rig.sent[0]["body"] == "one\ntwo"


def test_global_cap_holds_followups_but_never_a_new_conversation(rig, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    monkeypatch.setenv("TEXTCHECK_CAP_MAX", "2")
    rig.post("a1", frm=A)
    rig.post("b1", frm=B, at=1)
    rig.settle()
    assert len(rig.sent) == 2
    rig.post("a2", frm=A, at=200)
    rig.post("new customer", frm=C, at=201)
    rig.post("a3", frm=A, at=210)
    rig.flush(300)
    assert rig.sent[-1]["from"] == C and len(rig.sent) == 3
    assert "textcheck capped reason=global-cap" in caplog.text
    assert "reason=new-conversation-over-cap" in caplog.text
    rig.flush(690)
    assert len(rig.sent) == 3
    rig.flush(691)
    assert rig.sent[-1]["body"] == "a2\na3"


def test_zero_window_sends_at_once(rig, monkeypatch):
    monkeypatch.setenv("TEXTCHECK_COALESCE_S", "0")
    rig.post("now")
    assert len(rig.sent) == 1 and rig.timers == []


def test_dry_run_logs_without_posting(rig, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    monkeypatch.setenv("TEXTCHECK_DRY_RUN", "1")
    rig.post("hello there")
    rig.settle()
    assert rig.sent == []
    assert "textcheck fired reason=new-conversation" in caplog.text
    assert "textcheck dry-run" in caplog.text


def test_guard_off_restores_old_behavior(rig, monkeypatch):
    monkeypatch.setenv("TEXTCHECK_GUARD", "0")
    rig.post("one")
    rig.post("two", at=1)
    assert len(rig.sent) == 2


def test_guard_store_error_fails_open(rig, monkeypatch):
    def boom(*a):
        raise OSError("disk")
    monkeypatch.setattr(bland_relay, "_tc_mutate", boom)
    rig.post("still goes")
    assert len(rig.sent) == 1


def test_real_timer_delivers_batch(monkeypatch, tmp_path):
    import threading
    monkeypatch.setenv("ALEXANDRA_TEXTCHECK_WEBHOOK_URL", URL)
    monkeypatch.setenv("ALEXANDRA_TEXTCHECK_WEBHOOK_KEY", KEY)
    monkeypatch.setenv("BLAND_RELAY_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("TEXTCHECK_COALESCE_S", "0.2")
    monkeypatch.delenv("TEXTCHECK_GUARD", raising=False)
    monkeypatch.delenv("TEXTCHECK_DRY_RUN", raising=False)
    monkeypatch.delenv("TEXTCHECK_CAP_MAX", raising=False)
    got, done = [], threading.Event()

    def opener(req, timeout=None):
        got.append(json.loads(req.data.decode()))
        done.set()
        return Resp()

    bland_relay.textcheck_post(rec(body="one"), "smsgate:t1", opener=opener)
    bland_relay.textcheck_post(rec(body="two"), "smsgate:t2", opener=opener)
    assert done.wait(3)
    assert len(got) == 1 and got[0]["body"] == "one\ntwo"
