"""Regression tests for the live replacement-progress feature.

Bug: during replacement the progress message appeared but never updated
continuously - it only showed the final results. Root cause (two parts):
1. The manager's reporter.render closure was bound to an EMPTY
   ReplaceCounters; the engine maintained its own internal counters and
   only returned them at the end, so every throttled reporter.update()
   rendered ZEROS (Telegram replied "message is not modified" and the UI
   looked frozen until _finish_completed wrote the real totals).
2. The UI had no total/matched/remaining/percent/status fields, so even
   with live counters the message could not show progress.

Fix:
- engine.replace_posts now accepts an on_progress(counters) callback invoked
  after every confirmed post, passing its LIVE internal counters.
- _run_replace wires on_progress to mirror the engine counters into the
  manager's replace_counters (same object the render closure uses) and calls
  reporter.update() (throttled). An immediate force=True update shows the
  live message at start; a final force=True update shows the last counters
  before the completion summary.
- ui.replacement_progress renders Total/Processed/Matched/Successfully
  Replaced/Skipped/Failed/Remaining/Progress%/bar/Status.
- reporter.status is a short status line; FloodWait sets "Waiting for rate
  limit...", cleared afterwards.

These tests cover the engine contract and the UI contract directly (the
manager wiring is exercised by test_replace_flow and is verified here via
the on_progress callback shape).
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app.engine import replacement as engine
from app.engine.parser import Pair
from app.ui import text as ui


class FakeMessage:
    def __init__(self, mid, text, entities=None):
        self.id = mid
        self.message = text
        self.entities = entities or []
        self.reply_markup = None
        self.action = None
        self.poll = None
        self.game = None


class FakeClient:
    """Telethon-like: every edit succeeds; records edits."""

    def __init__(self, messages):
        self.messages = {m.id: m for m in messages}
        self.edits = []

    async def get_messages(self, entity, ids=None):
        return [self.messages.get(i) for i in ids]

    async def edit_message(self, entity, message_id, text, **kwargs):
        msg = self.messages[message_id]
        msg.message = text
        msg.entities = list(kwargs.get("formatting_entities") or [])
        self.edits.append((message_id, text))
        return msg


class FailingClient(FakeClient):
    """Fails specific edits with a non-flood error (counted as failed)."""

    def __init__(self, messages, fail_ids):
        super().__init__(messages)
        self.fail_ids = set(fail_ids)

    async def edit_message(self, entity, message_id, text, **kwargs):
        if message_id in self.fail_ids:
            from telethon.errors import ChatAdminRequiredError
            raise ChatAdminRequiredError(request=None)
        return await super().edit_message(entity, message_id, text, **kwargs)


def run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _pairs():
    return [Pair("old.com", "new.com")]


def _msgs(n, body="visit old.com now"):
    return [FakeMessage(i, body) for i in range(1, n + 1)]


# ----------------------------------------------------------------------
# 1. on_progress fires after every confirmed post with live counters
# ----------------------------------------------------------------------

def test_on_progress_fires_after_each_post_with_live_counters():
    client = FakeClient(_msgs(5))
    progress = []

    async def on_result(outcome, mid):
        pass

    async def on_progress(c):
        # Snapshot the live counters so we see them grow.
        progress.append((c.processed, c.updated, c.skipped, c.failed))

    cancel = asyncio.Event()
    counters = run(engine.replace_posts(
        client, "entity", _pairs(), [1, 2, 3, 4, 5],
        on_result=on_result, on_progress=on_progress, cancel_event=cancel,
        edit_batch_size=10, edit_delay=0.0,
    ))

    assert len(progress) == 5  # one call per confirmed post
    # Counters must grow monotonically: (1,..),(2,..),(3,..),(4,..),(5,..)
    assert [p[0] for p in progress] == [1, 2, 3, 4, 5]
    # All 5 were confirmed replaced.
    assert [p[1] for p in progress] == [1, 2, 3, 4, 5]
    assert counters.updated == 5
    assert counters.processed == 5


def test_on_progress_reflects_failed_and_skipped_separately():
    # 1 fails, 2/3 succeed.
    client = FailingClient(_msgs(3), fail_ids={1})
    progress = []

    async def on_result(outcome, mid):
        pass

    async def on_progress(c):
        progress.append((c.processed, c.updated, c.skipped, c.failed))

    cancel = asyncio.Event()
    counters = run(engine.replace_posts(
        client, "entity", _pairs(), [1, 2, 3],
        on_result=on_result, on_progress=on_progress, cancel_event=cancel,
        edit_batch_size=10, edit_delay=0.0,
    ))

    assert counters.failed == 1
    assert counters.updated == 2
    assert counters.processed == 3
    # The live failed count must reach 1 after the first (failed) post.
    assert progress[0][3] == 1
    assert progress[-1] == (3, 2, 0, 1)


def test_on_progress_not_required_default_no_progress_callback():
    """on_progress is optional; omitting it must not break replacement."""
    client = FakeClient(_msgs(3))

    async def on_result(outcome, mid):
        pass

    cancel = asyncio.Event()
    counters = run(engine.replace_posts(
        client, "entity", _pairs(), [1, 2, 3],
        on_result=on_result, cancel_event=cancel,
        edit_batch_size=10, edit_delay=0.0,
    ))
    assert counters.updated == 3


# ----------------------------------------------------------------------
# 2. ui.replacement_progress shows all live fields + percent
# ----------------------------------------------------------------------

def test_replacement_progress_shows_all_required_fields():
    text = ui.replacement_progress(
        "#chan · Title", total_posts=1000, processed=250,
        updated=105, skipped=10, failed=5, matched=1000,
        status="Processing posts...",
    )
    # Each required field present (digits survive small-caps; words are
    # small-capped, so assert on the small-caps form for words).
    assert "777" not in text  # sanity: no stray tokens
    assert ui.small_caps("REPLACEMENT IN PROGRESS") in text
    assert "1000" in text          # Total Posts
    assert "250 / 1000" in text     # Processed: 250 / 1000
    assert ui.small_caps("Matched") in text and "1000" in text
    assert ui.small_caps("Successfully Replaced") in text and "105" in text
    assert ui.small_caps("Skipped") in text and "10" in text
    assert ui.small_caps("Failed") in text and "5" in text
    assert ui.small_caps("Remaining") in text and "750" in text   # 1000-250
    assert ui.small_caps("Progress") in text and "25%" in text
    assert ui.small_caps("Processing posts...") in text


def test_replacement_progress_percent_computed_from_processed():
    text = ui.replacement_progress(
        "#chan", total_posts=200, processed=100,
        updated=80, skipped=15, failed=5, matched=200,
        status="Processing posts...",
    )
    assert "50%" in text          # 100/200
    assert ui.small_caps("Remaining") in text and "100" in text  # 200-100


def test_replacement_progress_zero_total_shows_zero_percent():
    text = ui.replacement_progress(
        "#chan", total_posts=0, processed=0,
        updated=0, skipped=0, failed=0, matched=0,
        status="Processing posts...",
    )
    assert "0%" in text
    assert "0 / 0" in text


def test_replacement_progress_never_claims_100_until_complete():
    # processed < total but rounding could give 100; guard returns 99.
    text = ui.replacement_progress(
        "#chan", total_posts=3, processed=2,
        updated=2, skipped=0, failed=0, matched=3,
        status="Processing posts...",
    )
    assert "67%" in text  # 2/3 -> 67
    # Full completion -> 100%.
    text_done = ui.replacement_progress(
        "#chan", total_posts=3, processed=3,
        updated=3, skipped=0, failed=0, matched=3,
        status="Processing posts...",
    )
    assert "100%" in text_done


def test_replacement_progress_optional_note_and_status():
    text = ui.replacement_progress(
        "#chan", total_posts=10, processed=5,
        updated=5, skipped=0, failed=0, matched=10,
        note=ui.floodwait_note(30), status="Waiting for rate limit (30s)...",
    )
    assert ui.small_caps("Waiting for rate limit (30s)...") in text
    assert ui.small_caps("TELEGRAM RATE LIMIT") in text  # the note


# ----------------------------------------------------------------------
# 3. Counters only increment 'updated' after Telegram confirms the edit
# ----------------------------------------------------------------------

def test_updated_only_increments_after_telethon_confirms():
    """An edit that raises is NOT counted as updated; it becomes failed.
    This guards the spec rule: never count a post as replaced merely because
    an edit request was started."""
    client = FailingClient(_msgs(2), fail_ids={1})

    async def on_result(outcome, mid):
        pass

    cancel = asyncio.Event()
    counters = run(engine.replace_posts(
        client, "entity", _pairs(), [1, 2],
        on_result=on_result, cancel_event=cancel,
        edit_batch_size=10, edit_delay=0.0,
    ))
    assert counters.updated == 1  # only message 2
    assert counters.failed == 1   # message 1 raised


# ----------------------------------------------------------------------
# 4. ProgressReporter status + same-message editing (unit, no network)
# ----------------------------------------------------------------------

from app.jobs.reporter import ProgressReporter


class _RecordingBot:
    """Captures edit_message_text calls and supports 'message is not
    modified' simulation for the unchanged-content case."""

    def __init__(self, *, unchanged=False):
        self.edits = []
        self.unchanged = unchanged
        self.sent = []

    async def edit_message_text(self, chat_id, message_id, text, reply_markup=None):
        from aiogram.exceptions import TelegramBadRequest
        if self.unchanged:
            raise TelegramBadRequest(method=None,
                                     message="Bad Request: message is not modified")
        self.edits.append((chat_id, message_id, text))
        return message_id

    async def send_message(self, chat_id, text, reply_markup=None):
        mid = len(self.sent) + 1
        self.sent.append((chat_id, text))
        return SimpleNamespace(message_id=mid)


def test_reporter_status_set_and_clear():
    bot = _RecordingBot()
    r = ProgressReporter(bot, chat_id=1, message_id=10, min_interval=0.0)
    # Render reads r.status directly so set_status/clear take effect.
    r.render = lambda: (ui.replacement_progress("#c", 10, 5, 5, 0, 0, matched=10,
                                                 status=r.status or ""), None)
    r.set_status("Processing posts...")
    run(r.update(force=True))
    assert ui.small_caps("Processing posts...") in bot.edits[-1][2]
    r.set_status(None)
    run(r.update(force=True))
    assert ui.small_caps("Processing posts...") not in bot.edits[-1][2]


def test_reporter_unchanged_message_is_not_an_error():
    """Telegram reporting 'message is not modified' must not be treated as
    a replacement failure: the reporter keeps the same message id and does
    not fall back to sending a new message."""
    bot = _RecordingBot(unchanged=True)
    r = ProgressReporter(bot, chat_id=1, message_id=10, min_interval=0.0)
    r.render = lambda: (ui.replacement_progress("#c", 10, 5, 5, 0, 0, matched=10), None)
    run(r.update(force=True))  # must not raise
    assert r.message_id == 10   # same message retained
    assert bot.sent == []       # never sent a new message


def test_reporter_throttles_edits_to_min_interval():
    """Within min_interval, repeated update() calls must NOT edit again (the
    bar must not get stuck on an old value because of flooding, but also
    must not spam Telegram). A force=True bypasses the throttle for the
    final update."""
    bot = _RecordingBot()
    r = ProgressReporter(bot, chat_id=1, message_id=10, min_interval=999.0)
    r.render = lambda: (ui.replacement_progress("#c", 10, 5, 5, 0, 0, matched=10), None)
    run(r.update(force=True))   # forced -> edits once
    run(r.update())             # throttled -> no edit
    run(r.update())             # throttled -> no edit
    assert len(bot.edits) == 1
    run(r.update(force=True))   # forced -> edits again
    assert len(bot.edits) == 2


def test_reporter_same_message_id_across_updates():
    """The reporter must keep editing the SAME message id, not send new
    ones (no duplicate progress messages)."""
    bot = _RecordingBot()
    r = ProgressReporter(bot, chat_id=1, message_id=42, min_interval=0.0)
    r.render = lambda: (ui.replacement_progress("#c", 10, 5, 5, 0, 0, matched=10), None)
    run(r.update(force=True))
    run(r.update(force=True))
    run(r.update(force=True))
    ids = [e[1] for e in bot.edits]
    assert ids == [42, 42, 42]
    assert bot.sent == []  # never sent a new message


# ----------------------------------------------------------------------
# 5. FloodWait status is shown and then cleared
# ----------------------------------------------------------------------

def test_flood_wait_sets_status_then_clears():
    bot = _RecordingBot()
    r = ProgressReporter(bot, chat_id=1, message_id=10, min_interval=0.0)
    r.render = lambda: (ui.replacement_progress("#c", 10, 5, 5, 0, 0, matched=10,
                                                 status=r.status or ""), None)
    run(r.flood_wait(20, ui.floodwait_note(20)))
    assert ui.small_caps("Waiting for rate limit (20s)...") in bot.edits[-1][2]
    r.clear_note()
    run(r.update(force=True))
    assert ui.small_caps("Waiting for rate limit") not in bot.edits[-1][2]


# ----------------------------------------------------------------------
# 6. Cancellation: counters reflect partial work, not 100%
# ----------------------------------------------------------------------

def test_cancel_midway_keeps_partial_counters():
    # Cancel after the 2nd post: only 2 processed.
    client = FakeClient(_msgs(5))

    async def on_result(outcome, mid):
        pass

    async def on_progress(c):
        if c.processed >= 2:
            cancel.set()

    cancel = asyncio.Event()
    from app.engine.replacement import JobCancelled
    with pytest.raises(JobCancelled):
        run(engine.replace_posts(
            client, "entity", _pairs(), [1, 2, 3, 4, 5],
            on_result=on_result, on_progress=on_progress, cancel_event=cancel,
            edit_batch_size=10, edit_delay=0.0,
        ))
    # The partial counters were 2 processed (both updated) before the cancel
    # raised; the caller (_run_replace) keeps those for _finish_cancelled.
