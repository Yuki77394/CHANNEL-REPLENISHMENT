"""Workflow navigation regression tests (bug fix #2).

Every Back button must lead to the actual previous step, must preserve
entered pairs/channel/mode, and must never route through the resetting
main menu. Cancel keeps its distinct, explicitly destructive behaviour.
Also guards: every keyboard button must have a registered handler
(no dead buttons) and preview-edit must release the awaiting job.
"""
from __future__ import annotations

import asyncio
import inspect
import re

from app.handlers import login as login_module
from app.handlers import logout as logout_module
from app.handlers import pairs as pairs_module
from app.handlers import replacement as replacement_module
from app.handlers import start as start_module
from app.handlers import text_dispatch as text_dispatch_module
from app.handlers.common import send_main_menu
from app.jobs.manager import ActiveJobError
from app.ui import keyboards as kb
from app.ui import text as ui
from app.workflow.states import State
from fakes import FakeCallback, FakeJobs, FakeUserMessage, make_deps

from app.engine.parser import Pair


def run(coro):
    """Run a scenario on a fresh event loop and always close it."""
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


USER = 111
CHANNEL = {"marked_id": "-100123456789", "title": "Test Channel"}
PAIRS = [Pair("oldsite.com", "newsite.com"), Pair("@oldname", "@newname")]


def setup_flow(deps, *, state: State) -> object:
    wf = deps.workflows.get(USER)
    deps.workflows.set_state(USER, state, mode="link")
    wf.set("channel", dict(CHANNEL))
    wf.set("pairs", [Pair(p.old, p.new) for p in PAIRS])
    return wf


def same_pairs(left, right) -> bool:
    return [(p.old, p.new) for p in left] == [(p.old, p.new) for p in right]


# ----------------------------------------------------------------------
# channel screen
# ----------------------------------------------------------------------

def test_back_from_channel_screen_returns_to_mode():
    deps = make_deps()
    wf = setup_flow(deps, state=State.REPL_CHANNEL)
    callback = FakeCallback("repl:back", user_id=USER)

    run(replacement_module.cb_repl_back(callback, deps, wf))

    assert wf.state == State.REPL_MODE
    assert same_pairs(wf.get("pairs"), PAIRS)
    assert wf.get("channel") == CHANNEL
    assert callback.message.edits[-1]["text"] == ui.select_replacement_type()


# ----------------------------------------------------------------------
# pair input screen (the reported data-loss bug)
# ----------------------------------------------------------------------

def test_back_from_pair_input_returns_to_channel_not_menu():
    deps = make_deps()
    wf = setup_flow(deps, state=State.PAIRS_INPUT)
    wf.set("pairs_origin", "channel")
    callback = FakeCallback("pairs:input:back", user_id=USER)

    run(replacement_module.cb_pairs_input_back(callback, deps, wf))

    assert wf.state == State.REPL_CHANNEL
    assert same_pairs(wf.get("pairs"), PAIRS)      # data preserved
    assert wf.get("channel") == CHANNEL            # channel preserved
    text = callback.message.edits[-1]["text"]
    assert text == ui.channel_verified("link", CHANNEL["marked_id"], CHANNEL["title"])


def test_stale_legacy_back_on_pair_input_also_preserves_data():
    """Old messages still carry the repl:back button on the pair-input
    screen; pressing it must behave like the dedicated Back."""
    deps = make_deps()
    wf = setup_flow(deps, state=State.PAIRS_INPUT)
    wf.set("pairs_origin", "channel")
    callback = FakeCallback("repl:back", user_id=USER)

    run(replacement_module.cb_repl_back(callback, deps, wf))

    assert wf.state == State.REPL_CHANNEL
    assert same_pairs(wf.get("pairs"), PAIRS)


def test_back_from_pair_input_after_add_more_returns_to_review():
    deps = make_deps()
    wf = setup_flow(deps, state=State.PAIRS_INPUT)
    wf.set("pairs_origin", "review")  # user tapped Add More Pairs
    callback = FakeCallback("pairs:input:back", user_id=USER)

    run(replacement_module.cb_pairs_input_back(callback, deps, wf))

    assert wf.state == State.PAIR_REVIEW
    assert same_pairs(wf.get("pairs"), PAIRS)


def test_add_more_pairs_sets_review_origin():
    deps = make_deps()
    wf = setup_flow(deps, state=State.PAIR_REVIEW)
    callback = FakeCallback("pairs:add", user_id=USER)

    run(replacement_module.cb_pairs_add(callback, deps, wf))

    assert wf.state == State.PAIRS_INPUT
    assert wf.get("pairs_origin") == "review"
    markup = callback.message.edits[-1]["reply_markup"]
    back_cb = markup.inline_keyboard[0][0].callback_data
    assert back_cb == kb.CB_PAIRS_INPUT_BACK


# ----------------------------------------------------------------------
# review screen
# ----------------------------------------------------------------------

def test_back_from_review_returns_to_pair_input_not_menu():
    deps = make_deps()
    wf = setup_flow(deps, state=State.PAIR_REVIEW)
    callback = FakeCallback("pairs:back", user_id=USER)

    run(replacement_module.cb_pairs_back(callback, deps, wf))

    assert wf.state == State.PAIRS_INPUT
    assert same_pairs(wf.get("pairs"), PAIRS)
    assert wf.get("channel") == CHANNEL
    markup = callback.message.edits[-1]["reply_markup"]
    back_cb = markup.inline_keyboard[0][0].callback_data
    assert back_cb == kb.CB_PAIRS_INPUT_BACK  # never the resetting menu button


def test_back_from_mode_screen_keeps_entered_data():
    deps = make_deps()
    wf = setup_flow(deps, state=State.REPL_MODE)
    callback = FakeCallback("repl:back", user_id=USER)

    run(replacement_module.cb_repl_back(callback, deps, wf))

    assert wf.state == State.IDLE              # menu shown
    assert same_pairs(wf.get("pairs"), PAIRS)  # but nothing was wiped
    assert wf.get("channel") == CHANNEL


# ----------------------------------------------------------------------
# edit / delete screens
# ----------------------------------------------------------------------

def test_back_from_edit_select_returns_to_review():
    deps = make_deps()
    wf = setup_flow(deps, state=State.PAIR_EDIT_SELECT)
    callback = FakeCallback("pe:back", user_id=USER)

    run(pairs_module.cb_edit_select_back(callback, deps, wf))

    assert wf.state == State.PAIR_REVIEW
    assert same_pairs(wf.get("pairs"), PAIRS)


def test_back_from_delete_select_returns_to_review():
    deps = make_deps()
    wf = setup_flow(deps, state=State.PAIR_DELETE_SELECT)
    callback = FakeCallback("pd:back", user_id=USER)

    run(pairs_module.cb_del_select_back(callback, deps, wf))

    assert wf.state == State.PAIR_REVIEW
    assert same_pairs(wf.get("pairs"), PAIRS)  # nothing was deleted


def test_back_from_value_prompt_returns_to_field_choice():
    deps = make_deps()
    wf = setup_flow(deps, state=State.PAIR_EDIT_VALUE)
    wf.set("edit_idx", 1)
    wf.set("edit_field", "old")
    callback = FakeCallback("pef:back", user_id=USER)

    run(pairs_module.cb_edit_field_back(callback, deps, wf))

    assert wf.state == State.PAIR_EDIT_FIELD
    assert wf.get("edit_idx") == 1
    assert same_pairs(wf.get("pairs"), PAIRS)
    assert callback.message.edits[-1]["text"] == \
        ui.pair_edit_field_prompt(1, wf.get("pairs")[1])
    markup = callback.message.edits[-1]["reply_markup"]
    back_cb = markup.inline_keyboard[2][0].callback_data
    assert back_cb == kb.CB_PAIRS_EDIT


def test_value_prompt_keyboard_uses_dedicated_back():
    markup = kb.pair_edit_value_kb()
    assert markup.inline_keyboard[0][0].callback_data == kb.CB_EDIT_FIELD_BACK
    assert markup.inline_keyboard[1][0].callback_data == kb.CB_PAIRS_CANCEL


def test_select_lists_use_dedicated_back_buttons():
    pe = kb.select_list_kb(prefix="pe", page=0, pages=1, count=1,
                           display_limit=1, page_cb=kb.CB_EDIT_PAGE,
                           select_cb=kb.CB_EDIT_SELECT)
    pd = kb.select_list_kb(prefix="pd", page=0, pages=1, count=1,
                           display_limit=1, page_cb=kb.CB_DEL_PAGE,
                           select_cb=kb.CB_DEL_SELECT)
    assert pe.inline_keyboard[-2][0].callback_data == kb.CB_EDIT_SELECT_BACK
    assert pd.inline_keyboard[-2][0].callback_data == kb.CB_DEL_SELECT_BACK


# ----------------------------------------------------------------------
# full reverse chain: review -> input -> channel -> mode, nothing lost
# ----------------------------------------------------------------------

def test_full_back_chain_preserves_pairs_and_channel():
    deps = make_deps()
    wf = setup_flow(deps, state=State.PAIR_REVIEW)

    run(replacement_module.cb_pairs_back(FakeCallback("pairs:back"), deps, wf))
    assert wf.state == State.PAIRS_INPUT
    assert same_pairs(wf.get("pairs"), PAIRS)

    run(replacement_module.cb_pairs_input_back(
        FakeCallback("pairs:input:back"), deps, wf))
    assert wf.state == State.REPL_CHANNEL
    assert same_pairs(wf.get("pairs"), PAIRS)

    run(replacement_module.cb_repl_back(FakeCallback("repl:back"), deps, wf))
    assert wf.state == State.REPL_MODE
    assert same_pairs(wf.get("pairs"), PAIRS)
    assert wf.get("channel") == CHANNEL
    assert wf.get("mode") == "link"


# ----------------------------------------------------------------------
# Back vs Cancel semantics
# ----------------------------------------------------------------------

def test_cancel_clears_workflow_but_back_preserves_it():
    deps = make_deps()
    wf = setup_flow(deps, state=State.PAIR_REVIEW)

    run(replacement_module.cb_pairs_cancel(FakeCallback("pairs:cancel"), deps, wf))
    assert wf.state == State.IDLE
    assert wf.get("pairs") is None  # Cancel clears (no active job -> immediate)

    wf2 = setup_flow(deps, state=State.PAIR_REVIEW)
    run(replacement_module.cb_pairs_back(FakeCallback("pairs:back"), deps, wf2))
    assert wf2.state == State.PAIRS_INPUT
    assert same_pairs(wf2.get("pairs"), PAIRS)  # Back preserves


def test_send_main_menu_reset_flag_controls_data_loss():
    deps = make_deps()
    wf = setup_flow(deps, state=State.PAIR_REVIEW)

    run(send_main_menu(deps, 100, USER))  # default: reset
    assert wf.state == State.IDLE
    assert wf.get("pairs") is None

    wf2 = setup_flow(deps, state=State.PAIR_REVIEW)
    run(send_main_menu(deps, 100, USER, reset=False))  # Back-style menu trip
    assert wf2.state == State.IDLE
    assert same_pairs(wf2.get("pairs"), PAIRS)


# ----------------------------------------------------------------------
# preview / awaiting-job interactions
# ----------------------------------------------------------------------

def test_preview_edit_releases_awaiting_job():
    jobs = FakeJobs(active={"job_id": "j1", "status": "awaiting_confirmation",
                            "counters": {}, "channel_id": "-1001"})
    deps = make_deps(jobs=jobs)
    wf = setup_flow(deps, state=State.PREVIEW)
    callback = FakeCallback("prev:edit", user_id=USER)

    run(replacement_module.cb_preview_edit(callback, deps, wf))

    assert jobs.cancel_awaiting_calls == 1
    assert jobs.active is None
    assert wf.state == State.PAIR_REVIEW
    assert same_pairs(wf.get("pairs"), PAIRS)


def test_done_with_stale_awaiting_job_cancels_it_and_scans():
    jobs = FakeJobs(active={"job_id": "j1", "status": "awaiting_confirmation"},
                    start_error=ActiveJobError())
    deps = make_deps(jobs=jobs)
    wf = setup_flow(deps, state=State.PAIR_REVIEW)
    callback = FakeCallback("pairs:done", user_id=USER)

    run(replacement_module.cb_pairs_done(callback, deps, wf))

    assert jobs.cancel_awaiting_calls == 1
    assert jobs.scan_starts == 1              # the fresh scan really started
    assert wf.state == State.PREVIEW
    assert same_pairs(wf.get("pairs"), PAIRS)


def test_done_error_keeps_review_reachable():
    """A hard active-job block must keep the user on the review screen with
    all pairs, instead of bouncing to the resetting main menu."""
    class BlockingJobs(FakeJobs):
        async def start_scan_job(self, user_id, chat_id, **kwargs):
            raise ActiveJobError()

    jobs = BlockingJobs(active={"job_id": "j9", "status": "running"})
    deps = make_deps(jobs=jobs)
    wf = setup_flow(deps, state=State.PAIR_REVIEW)
    callback = FakeCallback("pairs:done", user_id=USER)

    run(replacement_module.cb_pairs_done(callback, deps, wf))

    assert jobs.scan_starts == 0
    assert same_pairs(wf.get("pairs"), PAIRS)
    markup = callback.message.edits[-1]["reply_markup"]
    callbacks = {b.callback_data for row in markup.inline_keyboard for b in row}
    assert kb.CB_PAIRS_BACK in callbacks      # review navigation intact
    assert kb.CB_PAIRS_DONE in callbacks


def test_run_cancel_yes_on_awaiting_job_cancels_cleanly():
    jobs = FakeJobs(active={"job_id": "j1", "status": "awaiting_confirmation"})
    deps = make_deps(jobs=jobs)
    wf = setup_flow(deps, state=State.PREVIEW)
    callback = FakeCallback("run:cancel:yes", user_id=USER)

    run(replacement_module.cb_run_cancel_yes(callback, deps, wf))

    assert jobs.cancel_awaiting_calls == 1
    assert jobs.requested_cancels == []       # no task to signal for awaiting
    assert wf.state == State.IDLE


# ----------------------------------------------------------------------
# every keyboard button must have a registered handler (no dead buttons)
# ----------------------------------------------------------------------

HANDLER_MODULES = (start_module, login_module, logout_module,
                   replacement_module, pairs_module, text_dispatch_module)


def _handled_callbacks():
    exact, prefixes = set(), set()
    for module in HANDLER_MODULES:
        src = inspect.getsource(module)
        for match in re.finditer(r"F\.data\s*==\s*kb\.([A-Z_]+)", src):
            exact.add(getattr(kb, match.group(1)))
        for match in re.finditer(
                r'F\.data\.startswith\(\s*kb\.([A-Z_]+)\s*\+\s*":"\s*\)', src):
            prefixes.add(getattr(kb, match.group(1)) + ":")
        for match in re.finditer(r'F\.data\.startswith\(\s*kb\.([A-Z_]+)\s*\)', src):
            prefixes.add(getattr(kb, match.group(1)))
        for match in re.finditer(r'F\.data\.startswith\(\s*"([^"]+)"\s*\)', src):
            prefixes.add(match.group(1))
    return exact, prefixes


def _all_button_callbacks():
    builders = [
        lambda: kb.main_menu(connected=False),
        lambda: kb.main_menu(connected=True),
        lambda: kb.main_menu(connected=True, active_job=True),
        kb.cancel_login_kb,
        kb.cancel_only_kb,
        kb.back_only_kb,
        kb.replacement_type_kb,
        lambda: kb.channel_kb(False),
        lambda: kb.channel_kb(True),
        kb.pairs_input_kb,
        lambda: kb.pairs_actions_kb(False),
        lambda: kb.pairs_actions_kb(True),
        lambda: kb.pair_edit_field_kb(0),
        kb.pair_edit_value_kb,
        lambda: kb.select_list_kb(prefix="pe", page=0, pages=1, count=1,
                                  display_limit=1, page_cb=kb.CB_EDIT_PAGE,
                                  select_cb=kb.CB_EDIT_SELECT),
        lambda: kb.select_list_kb(prefix="pd", page=0, pages=1, count=1,
                                  display_limit=1, page_cb=kb.CB_DEL_PAGE,
                                  select_cb=kb.CB_DEL_SELECT),
        lambda: kb.pair_delete_confirm_kb(0),
        kb.preview_kb,
        kb.no_matches_kb,
        kb.running_kb,
        kb.cancel_running_kb,
        lambda: kb.final_kb(False),
        lambda: kb.final_kb(True),
        kb.logout_confirm_kb,
    ]
    callbacks = set()
    for build in builders:
        markup = build()
        for row in markup.inline_keyboard:
            for button in row:
                callbacks.add(button.callback_data)
    return callbacks


def test_every_keyboard_button_has_a_handler():
    exact, prefixes = _handled_callbacks()
    unhandled = sorted(
        cb for cb in _all_button_callbacks()
        if cb not in exact and not any(cb.startswith(p) for p in prefixes)
    )
    assert unhandled == [], f"dead buttons without handlers: {unhandled}"


def test_new_back_callbacks_are_registered():
    exact, _ = _handled_callbacks()
    for callback in (kb.CB_PAIRS_INPUT_BACK, kb.CB_EDIT_SELECT_BACK,
                     kb.CB_DEL_SELECT_BACK, kb.CB_EDIT_FIELD_BACK):
        assert callback in exact, f"{callback} has no exact handler"


# ----------------------------------------------------------------------
# real router dispatch: exact-match handlers must win over prefix filters
# ----------------------------------------------------------------------
# "pef:back" and "pef:cancel" also satisfy startswith("pef:"). Aiogram
# dispatches to the FIRST matching handler, so these routing tests exercise
# the real router (not the handler functions directly) and pin the
# registration order: the dedicated Back/Cancel handlers of the pair-edit
# value prompt must be reachable, or the buttons are dead.

def test_value_prompt_back_is_reachable_through_real_router():
    async def scenario():
        deps = make_deps()
        wf = setup_flow(deps, state=State.PAIR_EDIT_VALUE)
        wf.set("edit_idx", 1)
        wf.set("edit_field", "old")
        callback = FakeCallback(kb.CB_EDIT_FIELD_BACK, user_id=USER)
        await pairs_module.router.callback_query.trigger(
            callback, deps=deps, workflow=wf
        )
        return deps, wf, callback

    deps, wf, callback = run(scenario())

    # The DEDICATED back handler ran: state moved to the field choice and
    # the field-choice prompt (not the stale value prompt) was rendered.
    assert wf.state == State.PAIR_EDIT_FIELD
    assert wf.get("edit_idx") == 1
    assert callback.message.edits[-1]["text"] == \
        ui.pair_edit_field_prompt(1, wf.get("pairs")[1])


def test_value_prompt_cancel_is_reachable_through_real_router():
    async def scenario():
        deps = make_deps()
        wf = setup_flow(deps, state=State.PAIR_EDIT_VALUE)
        wf.set("edit_idx", 0)
        wf.set("edit_field", "new")
        callback = FakeCallback(kb.CB_EDIT_FIELD_CANCEL, user_id=USER)
        await pairs_module.router.callback_query.trigger(
            callback, deps=deps, workflow=wf
        )
        return deps, wf, callback

    deps, wf, callback = run(scenario())

    # Cancel terminates the value step and returns to the pair review,
    # keeping the entered pairs (cancel semantics, not a reset to menu).
    assert wf.state == State.PAIR_REVIEW
    assert same_pairs(wf.get("pairs"), PAIRS)
    assert callback.message.edits, "review screen was not rendered"


def test_value_prompt_field_selection_still_reaches_generic_handler():
    async def scenario():
        deps = make_deps()
        wf = setup_flow(deps, state=State.PAIR_EDIT_FIELD)
        callback = FakeCallback("pef:1:new", user_id=USER)
        await pairs_module.router.callback_query.trigger(
            callback, deps=deps, workflow=wf
        )
        return deps, wf, callback

    deps, wf, callback = run(scenario())

    # The generic startswith handler still owns "pef:<idx>:<field>" data.
    assert wf.state == State.PAIR_EDIT_VALUE
    assert wf.get("edit_idx") == 1
    assert wf.get("edit_field") == "new"


# ----------------------------------------------------------------------
# general routing guard: an exact-match handler must never be shadowed by
# an earlier-registered prefix (startswith) handler in the same router.
# This is the bug class behind the "pef:back"/"pef:cancel" dead buttons; the
# guard scans EVERY router so it can never silently return.
# ----------------------------------------------------------------------

def _callback_universe() -> set:
    """Every real button payload plus the parameterized variants handlers
    actually receive from Telegram (pages, indexes, fields, noop, modes)."""
    data = _all_button_callbacks()
    variants = set()
    for cb in data:
        variants.add(cb)
    variants.update({
        "noop:page", "noop:x",
        "repl:mode:link", "repl:mode:username", "repl:mode:text",
        "pe:page:0", "pe:page:5", "pe:sel:0", "pe:sel:99",
        "pd:page:0", "pd:sel:0", "pd:sel:7", "pd:yes:0", "pd:yes:9",
        "pef:0:old", "pef:0:new", "pef:9:old", "pef:12:new",
    })
    return variants


def _handler_matches(handler, data: str) -> bool:
    from types import SimpleNamespace

    async def evaluate() -> bool:
        probe = SimpleNamespace(data=data)
        for filter_object in handler.filters:
            if not await filter_object.call(probe):
                return False
        return True

    return run(evaluate())


def _prefix_shadowing_violations(router) -> list:
    """(data, shadowing_handler, shadowed_handler) triples."""
    infos = []
    for handler in router.callback_query.handlers:
        matches = {d for d in _callback_universe() if _handler_matches(handler, d)}
        infos.append((handler, matches))
    violations = []
    for index, (handler, matches) in enumerate(infos):
        if len(matches) != 1:
            continue  # not an exact-match handler
        data = next(iter(matches))
        for earlier_handler, earlier_matches in infos[:index]:
            if data in earlier_matches:
                violations.append((
                    data,
                    earlier_handler.callback.__name__,
                    handler.callback.__name__,
                ))
    return violations


def test_exact_handlers_are_never_shadowed_by_prefix_handlers():
    routers = (
        login_module.router,
        logout_module.router,
        replacement_module.router,
        pairs_module.router,
        start_module.router,
        text_dispatch_module.router,
    )
    violations = []
    for router in routers:
        violations.extend(_prefix_shadowing_violations(router))
    assert violations == [], (
        "exact-match callbacks shadowed by earlier prefix handlers "
        "(dead buttons): " + str(violations)
    )
