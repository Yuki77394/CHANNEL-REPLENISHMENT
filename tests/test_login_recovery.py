"""Login recovery regression tests (bug fix #1).

Covers the restart scenario: MongoDB pending logins survive a dyno restart
while Telethon's in-memory state does not. The user must be able to resume
the OTP step, must never be stuck on "login in progress", and OTP/2FA
secrets must never reach MongoDB or the fake repositories.
"""
from __future__ import annotations

import asyncio

from app.handlers import login as login_flow
from app.ui import text as ui
from app.utils.helpers import mask_phone
from app.workflow.states import State
from fakes import FakeCallback, FakeLoginClient, FakeRepos, FakeSessions, \
    FakeUserMessage, make_deps


def run(coro):
    """Run a scenario on a fresh event loop and always close it."""
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


PHONE = "+919876543210"
HASH = "HASH-9f2c"


def seed_pending(repos: FakeRepos, step: str = "otp", ttl: int = 600):
    run(repos.save_pending_login(111, PHONE, HASH, step, ttl))


def login_callback():
    return FakeCallback("login:start", user_id=111)


# ----------------------------------------------------------------------
# clicking LOGIN detects and resumes an existing pending login
# ----------------------------------------------------------------------

def test_login_click_resumes_otp_after_restart():
    deps = make_deps(sessions=FakeSessions(connected=False))  # no live client
    seed_pending(deps.repos, step="otp")
    callback = login_callback()
    wf = deps.workflows.get(111)

    run(login_flow.cb_login_start(callback, deps, wf))

    assert wf.state == State.LOGIN_OTP
    assert wf.get("phone") == PHONE
    assert wf.get("phone_code_hash") == HASH  # restored from MongoDB
    assert deps.sessions.started_logins == 1  # fresh unauthenticated client
    assert deps.sessions.get_login_client(111) is not None
    assert deps.repos.pending_logins          # pending kept for sign_in
    # Resume uses the delivery-aware prompt; the seeded pending record has
    # no delivery field, so it defaults to "app" (chat 777000).
    assert callback.message.edits[-1]["text"] == ui.login_otp_prompt_with_delivery(
        mask_phone(PHONE), "app", None
    )


def test_login_click_resumes_otp_screen_text():
    deps = make_deps(sessions=FakeSessions(connected=False))
    seed_pending(deps.repos, step="otp")
    callback = login_callback()
    wf = deps.workflows.get(111)

    run(login_flow.cb_login_start(callback, deps, wf))

    assert callback.message.edits, "OTP prompt must be rendered"
    assert callback.message.edits[-1]["text"] == ui.login_otp_prompt_with_delivery(
        mask_phone(PHONE), "app", None
    )


def test_login_click_resumes_otp_with_live_client_without_new_client():
    client = FakeLoginClient()
    deps = make_deps(sessions=FakeSessions(connected=False, login_client=client))
    seed_pending(deps.repos, step="otp")
    wf = deps.workflows.get(111)

    run(login_flow.cb_login_start(login_callback(), deps, wf))

    assert deps.sessions.started_logins == 0  # the live client is reused
    assert deps.sessions.get_login_client(111) is client
    assert wf.state == State.LOGIN_OTP


def test_login_click_resumes_password_with_live_client():
    client = FakeLoginClient()
    deps = make_deps(sessions=FakeSessions(connected=False, login_client=client))
    seed_pending(deps.repos, step="password")
    callback = login_callback()
    wf = deps.workflows.get(111)

    run(login_flow.cb_login_start(callback, deps, wf))

    assert wf.state == State.LOGIN_PASSWORD
    assert wf.get("phone") == PHONE
    assert callback.message.edits[-1]["text"] == ui.login_password_prompt()
    assert deps.repos.pending_logins  # still pending until sign-in completes


def test_login_click_password_after_restart_clears_pending_immediately():
    """2FA cannot be replayed on a fresh client: clear and allow a fresh
    login right away instead of showing the phone screen that then says
    "login in progress"."""
    deps = make_deps(sessions=FakeSessions(connected=False))  # restart: no client
    seed_pending(deps.repos, step="password")
    callback = login_callback()
    wf = deps.workflows.get(111)

    run(login_flow.cb_login_start(callback, deps, wf))

    assert deps.repos.pending_logins == {}  # stale pending removed
    assert wf.state == State.LOGIN_PHONE    # user can restart immediately
    assert callback.message.edits[-1]["text"] == ui.login_phone_prompt()


def test_login_click_with_expired_pending_starts_fresh():
    deps = make_deps(sessions=FakeSessions(connected=False))
    seed_pending(deps.repos, step="otp", ttl=-1)  # already expired
    callback = login_callback()
    wf = deps.workflows.get(111)

    run(login_flow.cb_login_start(callback, deps, wf))

    assert deps.repos.pending_logins == {}
    assert wf.state == State.LOGIN_PHONE
    assert callback.message.edits[-1]["text"] == ui.login_phone_prompt()


# ----------------------------------------------------------------------
# entering the phone number never dead-ends on "login in progress"
# ----------------------------------------------------------------------

def test_entering_phone_with_stale_pending_starts_new_login():
    deps = make_deps(sessions=FakeSessions(connected=False))  # restart: no client
    seed_pending(deps.repos, step="otp")
    wf = deps.workflows.get(111)
    deps.workflows.set_state(111, State.LOGIN_PHONE)
    message = FakeUserMessage(PHONE)

    run(login_flow.process_phone(message, deps, wf))

    assert deps.sessions.started_logins == 1
    client = deps.sessions.get_login_client(111)
    assert client.code_requests == [PHONE]
    assert wf.state == State.LOGIN_OTP
    assert wf.get("phone_code_hash") == f"HASH-{PHONE}"
    assert deps.repos.pending_logins[111]["step"] == "otp"
    # No "login in progress" dead end.
    for reply in message.replies:
        assert reply["text"] != ui.login_in_progress()


def test_entering_phone_with_live_login_still_warns():
    client = FakeLoginClient()
    deps = make_deps(sessions=FakeSessions(connected=False, login_client=client))
    seed_pending(deps.repos, step="otp")
    deps.workflows.set_state(111, State.LOGIN_PHONE)
    message = FakeUserMessage(PHONE)
    wf = deps.workflows.get(111)

    run(login_flow.process_phone(message, deps, wf))

    assert message.replies[0]["text"] == ui.login_in_progress()
    assert deps.sessions.started_logins == 0
    assert client.code_requests == []  # no second code was sent
    # The user always has the explicit cancel/restart path:
    assert message.replies[0]["reply_markup"] is not None


# ----------------------------------------------------------------------
# OTP step recovery and error handling
# ----------------------------------------------------------------------

def test_otp_recovers_after_client_was_lost():
    """Mid-flow client loss: the stored pending login restores phone and
    phone_code_hash and the code is verified against them."""
    repos = FakeRepos()
    deps = make_deps(sessions=FakeSessions(connected=False, repos=repos),
                     repos=repos)
    seed_pending(deps.repos, step="otp")
    wf = deps.workflows.get(111)
    deps.workflows.set_state(111, State.LOGIN_OTP, phone=PHONE)  # no hash yet
    message = FakeUserMessage("54321")

    run(login_flow.process_otp(message, deps, wf))

    client = deps.sessions.get_login_client(111)
    assert client.sign_in_calls == [{
        "phone": PHONE, "code": "54321",
        "phone_code_hash": HASH, "password": None,
    }]
    assert deps.sessions.finished                # login completed
    assert wf.state == State.IDLE                # workflow closed cleanly
    assert deps.repos.pending_logins == {}       # pending consumed
    assert message.replies[0]["text"] == ui.account_connected("+91••••••3210")


def test_invalid_otp_keeps_flow_alive():
    deps = make_deps(sessions=FakeSessions(
        connected=False,
        login_client=FakeLoginClient(sign_in_script=["invalid_code"]),
    ))
    seed_pending(deps.repos, step="otp")
    wf = deps.workflows.get(111)
    deps.workflows.set_state(111, State.LOGIN_OTP, phone=PHONE,
                             phone_code_hash=HASH)
    message = FakeUserMessage("00000")

    run(login_flow.process_otp(message, deps, wf))

    assert message.replies[0]["text"] == ui.invalid_otp()
    assert deps.repos.pending_logins  # pending intact
    assert wf.state == State.LOGIN_OTP  # user may retry
    assert deps.sessions.get_login_client(111) is not None


def test_expired_otp_clears_pending_and_allows_restart():
    deps = make_deps(sessions=FakeSessions(
        connected=False,
        login_client=FakeLoginClient(sign_in_script=["expired_code"]),
    ))
    seed_pending(deps.repos, step="otp")
    wf = deps.workflows.get(111)
    deps.workflows.set_state(111, State.LOGIN_OTP, phone=PHONE,
                             phone_code_hash=HASH)
    message = FakeUserMessage("12345")

    run(login_flow.process_otp(message, deps, wf))

    assert deps.repos.pending_logins == {}   # cleaned
    assert deps.sessions.get_login_client(111) is None  # temp client dropped
    assert wf.state == State.IDLE            # fresh start possible
    assert message.replies[0]["text"] == ui.expired_otp()


def test_password_step_after_restart_cleans_up_safely():
    deps = make_deps(sessions=FakeSessions(connected=False))  # no client
    seed_pending(deps.repos, step="password")
    wf = deps.workflows.get(111)
    deps.workflows.set_state(111, State.LOGIN_PASSWORD, phone=PHONE)
    message = FakeUserMessage("hunter2")

    run(login_flow.process_password(message, deps, wf))

    assert deps.repos.pending_logins == {}
    assert wf.state == State.IDLE
    assert message.replies[0]["text"] == ui.login_state_expired()


def test_wrong_password_keeps_flow_alive():
    deps = make_deps(sessions=FakeSessions(
        connected=False,
        login_client=FakeLoginClient(sign_in_script=["need_password", "bad_password"]),
    ))
    seed_pending(deps.repos, step="otp")
    wf = deps.workflows.get(111)
    deps.workflows.set_state(111, State.LOGIN_OTP, phone=PHONE,
                             phone_code_hash=HASH)
    run(login_flow.process_otp(FakeUserMessage("11111"), deps, wf))
    assert wf.state == State.LOGIN_PASSWORD  # 2FA step reached

    message = FakeUserMessage("wrong-password")
    run(login_flow.process_password(message, deps, wf))

    assert message.replies[0]["text"] == ui.invalid_password()
    assert wf.state == State.LOGIN_PASSWORD  # retry possible
    assert deps.repos.pending_logins


def test_cancel_login_clears_everything():
    deps = make_deps(sessions=FakeSessions(connected=False))
    seed_pending(deps.repos, step="otp")
    wf = deps.workflows.get(111)
    deps.workflows.set_state(111, State.LOGIN_OTP, phone=PHONE)

    run(login_flow.cb_login_cancel(FakeCallback("login:cancel"), deps, wf))

    assert deps.repos.pending_logins == {}
    assert deps.sessions.cancel_logins == 1
    assert wf.state == State.IDLE


# ----------------------------------------------------------------------
# secrets never reach storage
# ----------------------------------------------------------------------

def test_otp_and_password_are_never_stored():
    repos = FakeRepos()
    deps = make_deps(sessions=FakeSessions(connected=False, repos=repos),
                     repos=repos)
    seed_pending(repos, step="otp")
    wf = deps.workflows.get(111)
    deps.workflows.set_state(111, State.LOGIN_OTP, phone=PHONE,
                             phone_code_hash=HASH)

    run(login_flow.process_otp(FakeUserMessage("918273"), deps, wf))  # -> 2FA
    run(login_flow.process_password(FakeUserMessage("super-secret-pw"), deps, wf))

    secrets = ("918273", "super-secret-pw")
    for doc in repos.written:
        for key, value in doc.items():
            if isinstance(value, str):
                assert not any(secret in value for secret in secrets), \
                    f"secret leaked into field {key!r}"
    assert deps.sessions.finished  # the login itself succeeded
    assert repos.pending_logins == {}
