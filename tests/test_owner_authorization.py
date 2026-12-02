"""OWNER_ID authorization tests: fail-closed checks, the reusable gate and
the owner-restricted /stats surface."""
from __future__ import annotations

import asyncio

from app.config import Config
from app.handlers import owner as owner_module
from app.security.owner import guard_owner, is_owner
from app.ui import text as ui
from fakes import FakeCallback, FakeRepos, FakeUserMessage, make_config, make_deps


def run(coro):
    """Run a scenario on a fresh event loop and always close it."""
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


OWNER_ID = 111
STRANGER_ID = 222


def deps_with_owner(owner_id):
    deps = make_deps(repos=FakeRepos())
    deps.config = make_config(OWNER_ID=owner_id)
    return deps


# ----------------------------------------------------------------------
# is_owner: the pure authorization decision
# ----------------------------------------------------------------------

def test_is_owner_true_for_configured_owner():
    config = make_config(OWNER_ID=OWNER_ID)
    assert is_owner(config, OWNER_ID) is True


def test_is_owner_false_for_any_other_user():
    config = make_config(OWNER_ID=OWNER_ID)
    assert is_owner(config, STRANGER_ID) is False
    assert is_owner(config, OWNER_ID + 1) is False


def test_is_owner_fail_closed_when_not_configured():
    config = make_config(OWNER_ID=None)
    assert is_owner(config, OWNER_ID) is False
    assert is_owner(config, STRANGER_ID) is False


def test_is_owner_fail_closed_for_unknown_user_id():
    config = make_config(OWNER_ID=OWNER_ID)
    assert is_owner(config, None) is False


# ----------------------------------------------------------------------
# guard_owner: the reusable gate with denial messages
# ----------------------------------------------------------------------

def test_guard_owner_allows_configured_owner():
    deps = deps_with_owner(OWNER_ID)
    message = FakeUserMessage("/stats", user_id=OWNER_ID)
    assert run(guard_owner(message, deps)) is True
    assert deps.bot.sent == []  # no denial message for the owner


def test_guard_owner_denies_stranger_with_clear_message():
    deps = deps_with_owner(OWNER_ID)
    message = FakeUserMessage("/stats", user_id=STRANGER_ID)
    assert run(guard_owner(message, deps)) is False
    # Clear access-denied text, no data leak.
    assert deps.bot.sent[-1].text == ui.owner_denied()


def test_guard_owner_denies_everyone_when_owner_not_configured():
    deps = deps_with_owner(None)
    message = FakeUserMessage("/stats", user_id=OWNER_ID)
    assert run(guard_owner(message, deps)) is False
    assert deps.bot.sent[-1].text == ui.owner_not_configured()


def test_guard_owner_denies_stranger_on_callback_updates():
    deps = deps_with_owner(OWNER_ID)
    callback = FakeCallback("stats", user_id=STRANGER_ID)
    assert run(guard_owner(callback, deps)) is False
    assert callback.message.edits[-1]["text"] == ui.owner_denied()


# ----------------------------------------------------------------------
# /stats: the owner-restricted surface
# ----------------------------------------------------------------------

def test_stats_command_shows_aggregate_counters_to_owner():
    deps = deps_with_owner(OWNER_ID)
    deps.repos.stats_data.update({
        "users": 12, "users_connected": 8, "jobs_total": 34,
        "jobs_completed": 30, "jobs_failed": 4, "jobs_active": 1,
    })
    message = FakeUserMessage("/stats", user_id=OWNER_ID)

    run(owner_module.cmd_stats(message, deps))

    text = deps.bot.sent[-1].text
    assert text == ui.owner_stats({
        "users": 12, "users_connected": 8, "jobs_total": 34,
        "jobs_completed": 30, "jobs_failed": 4, "jobs_active": 1,
        "protection": "on",
    })
    assert "12" in text and "30" in text


def test_stats_command_denied_for_stranger_without_data():
    deps = deps_with_owner(OWNER_ID)
    deps.repos.stats_data.update({"users": 12, "users_connected": 8})
    message = FakeUserMessage("/stats", user_id=STRANGER_ID)

    run(owner_module.cmd_stats(message, deps))

    text = deps.bot.sent[-1].text
    assert text == ui.owner_denied()
    # The stranger must not see any aggregate data.
    assert "12" not in text and "8" not in text


def test_stats_command_denied_when_owner_not_configured():
    deps = deps_with_owner(None)
    message = FakeUserMessage("/stats", user_id=OWNER_ID)

    run(owner_module.cmd_stats(message, deps))

    assert deps.bot.sent[-1].text == ui.owner_not_configured()


def test_stats_reflects_protection_toggle():
    deps = deps_with_owner(OWNER_ID)
    deps.config = make_config(OWNER_ID=OWNER_ID, PROTECT_CUSTOM_EMOJI=False)
    message = FakeUserMessage("/stats", user_id=OWNER_ID)

    run(owner_module.cmd_stats(message, deps))

    text = deps.bot.sent[-1].text
    assert "off" in text


def test_owner_id_never_hardcoded_in_handlers():
    """The handler source must not contain a literal owner id."""
    import inspect

    from app.handlers import owner as src

    source = inspect.getsource(src)
    assert str(OWNER_ID) not in source
