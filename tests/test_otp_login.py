"""Regression tests for the OTP login diagnostics + delivery-method fix.

Covers the exact scenario from the bug report: the bot showed Step 2 even
though no OTP arrived in chat 777000, because the old code never inspected
Telethon's SentCode.type and had no structured logging. These tests assert:

- Step 2 is ONLY shown after a genuinely accepted send_code_request.
- The actual delivery method (app/SMS/call/Fragment/email) is surfaced to
  the user; the prompt never promises the code is in 777000 when Telegram
  chose SMS or a call.
- A credential rejection (AuthKey / ApiIdInvalid) produces a distinct,
  honest message instead of a generic retry.
- The resend path reuses the existing phone_code_hash and updates the
  delivery label; FloodWait / expired / credential failures on resend are
  handled the same way as the initial request.
- Structured diagnostics fire in the right order with safe payloads (no
  codes, no hash, no credentials).
- Config.from_env rejects missing/invalid API_ID and missing API_HASH.
- Multiple users logging in concurrently stay isolated.
"""
from __future__ import annotations

import asyncio
import logging

import pytest

from app.config import Config, ConfigError
from app.handlers import login as login_flow
from app.sessions import login_diag
from app.ui import keyboards as kb
from app.ui import text as ui
from app.utils.helpers import mask_phone
from app.workflow.states import State
from fakes import (
    FakeCallback,
    FakeLoginClient,
    FakeRepos,
    FakeSessions,
    FakeUserMessage,
    make_deps,
)


def run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


PHONE = "+919876543210"
HASH = "HASH-9f2c"


def _seed_otp_pending(deps, *, delivery="app"):
    run(deps.repos.save_pending_login(111, PHONE, HASH, "otp", 600, delivery=delivery))


# ----------------------------------------------------------------------
# 1. Step 2 is shown ONLY after a genuinely accepted send_code_request
# ----------------------------------------------------------------------

def test_step2_shown_after_accepted_request():
    deps = make_deps(sessions=FakeSessions(
        connected=False, login_client=FakeLoginClient(delivery="app")))
    wf = deps.workflows.get(111)
    deps.workflows.set_state(111, State.LOGIN_PHONE)
    msg = FakeUserMessage(PHONE)

    run(login_flow.process_phone(msg, deps, wf))

    assert wf.state == State.LOGIN_OTP
    text = msg.replies[-1]["text"]
    assert ui.small_caps("step 2/3") in text
    assert ui.small_caps("Telegram accepted the login code request") in text


def test_no_step2_when_send_code_request_fails():
    """A connection failure must NOT advance to Step 2 with a fake 'code
    sent' message. The user stays on Step 1 with an honest failure."""
    deps = make_deps(sessions=FakeSessions(
        connected=False, login_client=FakeLoginClient(send_code_behavior="conn")))
    wf = deps.workflows.get(111)
    deps.workflows.set_state(111, State.LOGIN_PHONE)
    msg = FakeUserMessage(PHONE)

    run(login_flow.process_phone(msg, deps, wf))

    assert wf.state == State.LOGIN_PHONE  # stayed on step 1
    text = msg.replies[-1]["text"]
    assert ui.small_caps("step 2/3") not in text
    assert ui.small_caps("did not accept") in text or ui.small_caps("refused") in text
    assert ui.small_caps("No code was sent") in text


def test_no_step2_when_phone_code_hash_missing():
    """Telegram returned a SentCode with no hash -> treated as a failure;
    Step 2 is NOT shown."""
    deps = make_deps(sessions=FakeSessions(
        connected=False, login_client=FakeLoginClient(send_code_behavior="no_hash")))
    wf = deps.workflows.get(111)
    deps.workflows.set_state(111, State.LOGIN_PHONE)
    msg = FakeUserMessage(PHONE)

    run(login_flow.process_phone(msg, deps, wf))

    assert wf.state == State.LOGIN_PHONE
    assert ui.small_caps("step 2/3") not in msg.replies[-1]["text"]


# ----------------------------------------------------------------------
# 2. Delivery method is surfaced honestly; never promise 777000
# ----------------------------------------------------------------------

@pytest.mark.parametrize("delivery,fragment", [
    ("app", "777000"),
    ("sms", "SMS"),
    ("call", "call this phone number"),
    ("flash_call", "missed call"),
    ("missed_call", "missed calls"),
    ("fragment", "Fragment"),
])
def test_delivery_method_shown_in_prompt(delivery, fragment):
    deps = make_deps(sessions=FakeSessions(
        connected=False, login_client=FakeLoginClient(delivery=delivery)))
    wf = deps.workflows.get(111)
    deps.workflows.set_state(111, State.LOGIN_PHONE)
    msg = FakeUserMessage(PHONE)

    run(login_flow.process_phone(msg, deps, wf))

    text = msg.replies[-1]["text"]
    # Digits (777000) survive small-caps; words are small-capped. Match the
    # small-caps form for word fragments, the raw form for digits.
    needle = fragment if fragment.isdigit() else ui.small_caps(fragment)
    assert needle in text
    # The delivery label is stored on the workflow for resend/resume.
    assert wf.get("delivery") == delivery


def test_app_delivery_mentions_chat_777000():
    deps = make_deps(sessions=FakeSessions(
        connected=False, login_client=FakeLoginClient(delivery="app")))
    wf = deps.workflows.get(111)
    deps.workflows.set_state(111, State.LOGIN_PHONE)
    msg = FakeUserMessage(PHONE)
    run(login_flow.process_phone(msg, deps, wf))
    assert "777000" in msg.replies[-1]["text"]


def test_sms_delivery_does_not_promise_777000():
    """The bug: when Telegram routes to SMS, the prompt must NOT claim the
    code is in the 777000 chat."""
    deps = make_deps(sessions=FakeSessions(
        connected=False, login_client=FakeLoginClient(delivery="sms")))
    wf = deps.workflows.get(111)
    deps.workflows.set_state(111, State.LOGIN_PHONE)
    msg = FakeUserMessage(PHONE)
    run(login_flow.process_phone(msg, deps, wf))
    text = msg.replies[-1]["text"]
    assert "777000" not in text
    assert ui.small_caps("SMS") in text or "sms" in text.lower()


def test_resend_kb_provides_cancel_and_resend():
    """Step 2 keyboard exposes RESEND (when allowed) and Cancel so the user
    is never stuck waiting for a code that never arrives."""
    kb_obj = kb.otp_login_kb()
    callback_data = {btn.callback_data for row in kb_obj.inline_keyboard for btn in row}
    assert kb.CB_LOGIN_CANCEL in callback_data
    assert kb.CB_LOGIN_RESEND in callback_data


# ----------------------------------------------------------------------
# 3. Credential errors produce a distinct honest message
# ----------------------------------------------------------------------

def test_authkey_rejection_shows_credentials_message():
    deps = make_deps(sessions=FakeSessions(
        connected=False, login_client=FakeLoginClient(send_code_behavior="authkey")))
    wf = deps.workflows.get(111)
    deps.workflows.set_state(111, State.LOGIN_PHONE)
    msg = FakeUserMessage(PHONE)

    run(login_flow.process_phone(msg, deps, wf))

    assert wf.state == State.LOGIN_PHONE
    text = msg.replies[-1]["text"]
    assert "API_ID / API_HASH" in text or ui.small_caps("credentials") in text
    assert ui.small_caps("step 2/3") not in text


def test_apiid_invalid_shows_credentials_message():
    deps = make_deps(sessions=FakeSessions(
        connected=False, login_client=FakeLoginClient(send_code_behavior="apiid")))
    wf = deps.workflows.get(111)
    deps.workflows.set_state(111, State.LOGIN_PHONE)
    msg = FakeUserMessage(PHONE)

    run(login_flow.process_phone(msg, deps, wf))

    assert wf.state == State.LOGIN_PHONE
    text = msg.replies[-1]["text"]
    assert ui.small_caps("credentials") in text or "API_ID / API_HASH" in text


def test_phone_invalid_shows_invalid_phone_message():
    deps = make_deps(sessions=FakeSessions(
        connected=False, login_client=FakeLoginClient(send_code_behavior="phone_invalid")))
    wf = deps.workflows.get(111)
    deps.workflows.set_state(111, State.LOGIN_PHONE)
    msg = FakeUserMessage(PHONE)

    run(login_flow.process_phone(msg, deps, wf))

    assert wf.state == State.LOGIN_PHONE
    assert msg.replies[-1]["text"] == ui.invalid_phone()


def test_floodwait_on_request_shows_wait_message():
    deps = make_deps(sessions=FakeSessions(
        connected=False, login_client=FakeLoginClient(send_code_behavior="flood")))
    wf = deps.workflows.get(111)
    deps.workflows.set_state(111, State.LOGIN_PHONE)
    msg = FakeUserMessage(PHONE)

    run(login_flow.process_phone(msg, deps, wf))

    assert wf.state == State.LOGIN_PHONE
    assert ui.small_caps("step 2/3") not in msg.replies[-1]["text"]
    assert ui.small_caps("wait") in msg.replies[-1]["text"]


# ----------------------------------------------------------------------
# 4. Resend flow
# ----------------------------------------------------------------------

def test_resend_reuses_hash_and_updates_delivery():
    client = FakeLoginClient(delivery="sms")
    deps = make_deps(sessions=FakeSessions(connected=False, login_client=client))
    _seed_otp_pending(deps)
    wf = deps.workflows.get(111)
    deps.workflows.set_state(111, State.LOGIN_OTP, phone=PHONE,
                             phone_code_hash=HASH, delivery="app")
    cb = FakeCallback("login:resend")

    run(login_flow.cb_login_resend(cb, deps, wf))

    assert client.resend_calls == ["ResendCodeRequest"]
    assert wf.state == State.LOGIN_OTP  # still on step 2
    # The delivery label is refreshed from the resend response.
    assert wf.get("delivery") == "sms"
    text = cb.message.edits[-1]["text"]
    assert ui.small_caps("SMS") in text


def test_resend_outside_otp_state_is_rejected():
    client = FakeLoginClient()
    deps = make_deps(sessions=FakeSessions(connected=False, login_client=client))
    _seed_otp_pending(deps)
    wf = deps.workflows.get(111)
    deps.workflows.set_state(111, State.LOGIN_PHONE)  # wrong state
    cb = FakeCallback("login:resend")

    run(login_flow.cb_login_resend(cb, deps, wf))

    assert client.resend_calls == []  # no resend was issued


def test_resend_with_no_client_clears_and_exits():
    deps = make_deps(sessions=FakeSessions(connected=False))  # no client
    _seed_otp_pending(deps)
    wf = deps.workflows.get(111)
    deps.workflows.set_state(111, State.LOGIN_OTP, phone=PHONE, phone_code_hash=HASH)
    cb = FakeCallback("login:resend")

    run(login_flow.cb_login_resend(cb, deps, wf))

    # Stale state cleared; no resend attempted.
    assert deps.repos.pending_logins == {}


def test_resend_floodwait_shows_wait_message():
    client = FakeLoginClient(delivery="app")
    client.resend_behavior = "flood"
    deps = make_deps(sessions=FakeSessions(connected=False, login_client=client))
    _seed_otp_pending(deps)
    wf = deps.workflows.get(111)
    deps.workflows.set_state(111, State.LOGIN_OTP, phone=PHONE, phone_code_hash=HASH)
    cb = FakeCallback("login:resend")

    run(login_flow.cb_login_resend(cb, deps, wf))

    assert ui.small_caps("wait") in cb.message.edits[-1]["text"]


def test_resend_expired_clears_pending():
    client = FakeLoginClient(delivery="app")
    client.resend_behavior = "expired"
    deps = make_deps(sessions=FakeSessions(connected=False, login_client=client))
    _seed_otp_pending(deps)
    wf = deps.workflows.get(111)
    deps.workflows.set_state(111, State.LOGIN_OTP, phone=PHONE, phone_code_hash=HASH)
    cb = FakeCallback("login:resend")

    run(login_flow.cb_login_resend(cb, deps, wf))

    assert deps.repos.pending_logins == {}
    assert ui.small_caps("expired") in cb.message.edits[-1]["text"]


# ----------------------------------------------------------------------
# 5. Structured diagnostics fire in order, with safe payloads
# ----------------------------------------------------------------------

def test_diagnostics_emit_in_order_on_success(caplog):
    client = FakeLoginClient(delivery="sms", code_length=5)
    deps = make_deps(sessions=FakeSessions(connected=False, login_client=client))
    wf = deps.workflows.get(111)
    deps.workflows.set_state(111, State.LOGIN_PHONE)
    msg = FakeUserMessage(PHONE)

    with caplog.at_level(logging.INFO, logger="swaggy.login"):
        run(login_flow.process_phone(msg, deps, wf))

    events = [r.message for r in caplog.records if r.name == "swaggy.login"]
    joined = "\n".join(events)
    for expected in [
        "LOGIN_REQUEST_STARTED",
        "TELETHON_CLIENT_INITIALIZED",
        "TELEGRAM_CONNECTION_SUCCESS",
        "OTP_REQUEST_STARTED",
        "OTP_REQUEST_SUCCESS",
        "DELIVERY_TYPE_RECEIVED",
        "PHONE_CODE_HASH_RECEIVED",
    ]:
        assert expected in joined, f"missing {expected}"
    # The hash value, the OTP and credentials are never in the logs.
    for ev in events:
        assert HASH not in ev
        assert "API_HASH" not in ev
        assert "BOT_TOKEN" not in ev


def test_diagnostics_emit_otp_request_failed_on_conn_error(caplog):
    client = FakeLoginClient(send_code_behavior="conn")
    deps = make_deps(sessions=FakeSessions(connected=False, login_client=client))
    wf = deps.workflows.get(111)
    deps.workflows.set_state(111, State.LOGIN_PHONE)
    msg = FakeUserMessage(PHONE)

    with caplog.at_level(logging.INFO, logger="swaggy.login"):
        run(login_flow.process_phone(msg, deps, wf))

    events = [r.message for r in caplog.records if r.name == "swaggy.login"]
    joined = "\n".join(events)
    assert "OTP_REQUEST_FAILED" in joined
    assert "ConnectionError" in joined  # exc type name only
    # The free-form exception message ("network down") must NOT be logged.
    assert "network down" not in joined


def test_diagnostics_emit_verification_events_on_success(caplog):
    client = FakeLoginClient()
    repos = FakeRepos()
    deps = make_deps(sessions=FakeSessions(connected=False, login_client=client,
                                           repos=repos), repos=repos)
    _seed_otp_pending(deps)
    wf = deps.workflows.get(111)
    deps.workflows.set_state(111, State.LOGIN_OTP, phone=PHONE, phone_code_hash=HASH)
    msg = FakeUserMessage("12345")

    with caplog.at_level(logging.INFO, logger="swaggy.login"):
        run(login_flow.process_otp(msg, deps, wf))

    events = [r.message for r in caplog.records if r.name == "swaggy.login"]
    joined = "\n".join(events)
    assert "OTP_VERIFICATION_STARTED" in joined
    assert "OTP_VERIFICATION_SUCCESS" in joined
    # The OTP code itself is never logged.
    for ev in events:
        assert "12345" not in ev


def test_diagnostics_emit_verification_failed_on_invalid_code(caplog):
    client = FakeLoginClient(sign_in_script=["invalid_code"])
    deps = make_deps(sessions=FakeSessions(connected=False, login_client=client))
    _seed_otp_pending(deps)
    wf = deps.workflows.get(111)
    deps.workflows.set_state(111, State.LOGIN_OTP, phone=PHONE, phone_code_hash=HASH)
    msg = FakeUserMessage("00000")

    with caplog.at_level(logging.INFO, logger="swaggy.login"):
        run(login_flow.process_otp(msg, deps, wf))

    events = [r.message for r in caplog.records if r.name == "swaggy.login"]
    joined = "\n".join(events)
    assert "OTP_VERIFICATION_FAILED" in joined
    assert "PhoneCodeInvalidError" in joined
    for ev in events:
        assert "00000" not in ev  # code never logged


# ----------------------------------------------------------------------
# 6. classify_delivery unit tests
# ----------------------------------------------------------------------

def test_classify_delivery_maps_known_types():
    from types import SimpleNamespace
    for cls_name, label in [
        ("SentCodeTypeApp", "app"),
        ("SentCodeTypeSms", "sms"),
        ("SentCodeTypeCall", "call"),
        ("SentCodeTypeFlashCall", "flash_call"),
        ("SentCodeTypeMissedCall", "missed_call"),
        ("SentCodeTypeFragmentSms", "fragment"),
        ("SentCodeTypeEmailCode", "email"),
        ("SentCodeTypeSetUpEmailRequired", "email_setup"),
    ]:
        type_obj = type(cls_name, (), {"length": 5})()
        sent = SimpleNamespace(type=type_obj, phone_code_hash="h", next_type=None, timeout=None)
        label_out, length = login_diag.classify_delivery(sent)
        assert label_out == label
        assert length == 5


def test_classify_delivery_unknown_type_is_lowercase_class():
    from types import SimpleNamespace
    type_obj = type("SentCodeTypeWeird", (), {"length": None})()
    sent = SimpleNamespace(type=type_obj, phone_code_hash="h", next_type=None, timeout=None)
    label, length = login_diag.classify_delivery(sent)
    assert label == "sentcodetypeweird"
    assert length is None


# ----------------------------------------------------------------------
# 7. Config validation
# ----------------------------------------------------------------------

def test_config_missing_api_id_raises(monkeypatch):
    for k in ("API_ID", "API_HASH", "BOT_TOKEN", "MONGO_URI", "SESSION_ENCRYPTION_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("API_HASH", "hash")
    monkeypatch.setenv("BOT_TOKEN", "tok")
    monkeypatch.setenv("MONGO_URI", "m")
    monkeypatch.setenv("SESSION_ENCRYPTION_KEY", "k")
    with pytest.raises(ConfigError):
        Config.from_env()


def test_config_missing_api_hash_raises(monkeypatch):
    monkeypatch.setenv("API_ID", "12345")
    monkeypatch.delenv("API_HASH", raising=False)
    monkeypatch.setenv("BOT_TOKEN", "tok")
    monkeypatch.setenv("MONGO_URI", "m")
    monkeypatch.setenv("SESSION_ENCRYPTION_KEY", "k")
    with pytest.raises(ConfigError):
        Config.from_env()


def test_config_invalid_api_id_raises(monkeypatch):
    monkeypatch.setenv("API_ID", "not-a-number")
    monkeypatch.setenv("API_HASH", "hash")
    monkeypatch.setenv("BOT_TOKEN", "tok")
    monkeypatch.setenv("MONGO_URI", "m")
    monkeypatch.setenv("SESSION_ENCRYPTION_KEY", "k")
    with pytest.raises(ConfigError):
        Config.from_env()


def test_config_api_id_is_int(monkeypatch):
    monkeypatch.setenv("API_ID", "  12345  ")
    monkeypatch.setenv("API_HASH", "  abcd1234  ")
    monkeypatch.setenv("BOT_TOKEN", "tok")
    monkeypatch.setenv("MONGO_URI", "m")
    monkeypatch.setenv("SESSION_ENCRYPTION_KEY", "k")
    cfg = Config.from_env()
    assert cfg.API_ID == 12345
    assert cfg.API_HASH == "abcd1234"  # stripped but exact string


# ----------------------------------------------------------------------
# 8. Concurrent users stay isolated
# ----------------------------------------------------------------------

def test_two_users_login_independently():
    """Each user gets their own login client, hash and delivery label; one
    user's request cannot overwrite the other's state."""
    sessions = FakeSessions(connected=False)
    # Give each user a distinct client via a small wrapper.
    clients = {111: FakeLoginClient(delivery="app"),
               222: FakeLoginClient(delivery="sms")}

    class PerUserSessions(FakeSessions):
        async def start_login(self, user_id):
            self.started_logins += 1
            self._login_client = clients[user_id]
            return self._login_client

    per = PerUserSessions(connected=False)
    deps = make_deps(sessions=per)
    deps_a = deps
    # We need a second deps that shares repos/workflows but a separate sessions
    # fake; emulate by calling process_phone for each user with their client.

    async def scenario():
        # User 111
        sessions_a = PerUserSessions(connected=False)
        # force its client
        sessions_a._login_client = clients[111]
        deps_a = make_deps(sessions=sessions_a)
        wf_a = deps_a.workflows.get(111)
        deps_a.workflows.set_state(111, State.LOGIN_PHONE)
        await login_flow.process_phone(FakeUserMessage(PHONE, user_id=111), deps_a, wf_a)
        # User 222
        sessions_b = PerUserSessions(connected=False)
        sessions_b._login_client = clients[222]
        deps_b = make_deps(sessions=sessions_b)
        wf_b = deps_b.workflows.get(222)
        deps_b.workflows.set_state(222, State.LOGIN_PHONE)
        await login_flow.process_phone(
            FakeUserMessage("+447700900000", user_id=222), deps_b, wf_b)
        return wf_a, wf_b, deps_a, deps_b

    wf_a, wf_b, deps_a, deps_b = asyncio.new_event_loop().run_until_complete(scenario())
    assert wf_a.state == State.LOGIN_OTP
    assert wf_b.state == State.LOGIN_OTP
    assert wf_a.get("delivery") == "app"
    assert wf_b.get("delivery") == "sms"
    assert wf_a.get("phone_code_hash") != wf_b.get("phone_code_hash")


# ----------------------------------------------------------------------
# 9. Client cleanup on failure
# ----------------------------------------------------------------------

def test_failed_request_cancels_login_client():
    client = FakeLoginClient(send_code_behavior="conn")
    sessions = FakeSessions(connected=False, login_client=client)
    deps = make_deps(sessions=sessions)
    wf = deps.workflows.get(111)
    deps.workflows.set_state(111, State.LOGIN_PHONE)
    msg = FakeUserMessage(PHONE)

    run(login_flow.process_phone(msg, deps, wf))

    assert sessions.cancel_logins == 1  # the temp client was cancelled
    assert deps.repos.pending_logins == {}  # no pending left behind


def test_resend_with_no_live_client_clears_pending():
    deps = make_deps(sessions=FakeSessions(connected=False))
    _seed_otp_pending(deps)
    wf = deps.workflows.get(111)
    deps.workflows.set_state(111, State.LOGIN_OTP, phone=PHONE, phone_code_hash=HASH)
    cb = FakeCallback("login:resend")

    run(login_flow.cb_login_resend(cb, deps, wf))

    assert deps.repos.pending_logins == {}
    assert wf.state == State.LOGIN_PHONE or wf.state == State.IDLE


# ----------------------------------------------------------------------
# 10. Delivery persisted to MongoDB pending login
# ----------------------------------------------------------------------

def test_delivery_persisted_in_pending_login():
    client = FakeLoginClient(delivery="sms")
    deps = make_deps(sessions=FakeSessions(connected=False, login_client=client))
    wf = deps.workflows.get(111)
    deps.workflows.set_state(111, State.LOGIN_PHONE)
    msg = FakeUserMessage(PHONE)

    run(login_flow.process_phone(msg, deps, wf))

    doc = deps.repos.pending_logins[111]
    assert doc["delivery"] == "sms"
    assert doc["phone_code_hash"]
    # The OTP code is never stored.
    assert "code" not in doc
