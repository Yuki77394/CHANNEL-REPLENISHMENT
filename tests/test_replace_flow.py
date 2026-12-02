"""Replacement flow behavior tests with a fake Telethon client:
edit outcomes, cancellation, batch failure handling."""
from __future__ import annotations

import asyncio

import pytest
from telethon.errors import ChatAdminRequiredError
from telethon.tl.types import MessageEntityBold

from app.engine import replacement as engine
from app.engine.parser import Pair


class FakeMessage:
    def __init__(self, mid, text, entities=None, markup=None):
        self.id = mid
        self.message = text
        self.entities = entities or []
        self.reply_markup = markup
        self.action = None
        self.poll = None
        self.game = None


class FakeClient:
    """Minimal Telethon-like client: records edits, can inject failures."""

    def __init__(self, messages, fail_ids=(), flood_once_ids=()):
        self.messages = {m.id: m for m in messages}
        self.edits = []
        self.fail_ids = set(fail_ids)
        self.flood_once_ids = set(flood_once_ids)
        self._flooded = set()

    async def get_messages(self, entity, ids=None):
        return [self.messages.get(i) for i in ids]

    async def iter_messages(self, entity, wait_time=None, limit=None):
        for message in self.messages.values():
            yield message

    async def edit_message(self, entity, message_id, text, **kwargs):
        if message_id in self.fail_ids:
            raise ChatAdminRequiredError(request=None)
        if message_id in self.flood_once_ids and message_id not in self._flooded:
            self._flooded.add(message_id)
            raise type("FloodWaitError", (Exception,), {})()  # replaced below
        message = self.messages[message_id]
        message.message = text
        message.entities = list(kwargs.get("formatting_entities") or [])
        self.edits.append((message_id, text, kwargs.get("buttons")))


class FloodClient(FakeClient):
    from telethon import errors as te_errors

    async def edit_message(self, entity, message_id, text, **kwargs):
        if message_id in self.flood_once_ids and message_id not in self._flooded:
            self._flooded.add(message_id)
            from telethon import errors as te_errors

            raise te_errors.FloodWaitError(request=None, capture=1)
        return await super().edit_message(entity, message_id, text, **kwargs)


def run(coro):
    """Run a scenario on a fresh event loop and always close it."""
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def make_pairs():
    return [Pair("old.com", "new.com")]


def test_successful_replace_updates_counters():
    messages = [FakeMessage(1, "see old.com now"), FakeMessage(2, "no old here")]
    client = FakeClient(messages)
    cancel = asyncio.Event()
    counters = run(engine.replace_posts(
        client, None, make_pairs(), [1, 2],
        on_result=lambda outcome, mid: asyncio.sleep(0),
        cancel_event=cancel, edit_delay=0.0,
    ))
    assert counters.updated == 1
    assert counters.processed == 2
    assert counters.skipped >= 1
    assert messages[0].message == "see new.com now"
    assert messages[1].message == "no old here"  # untouched


def test_entities_recalculated_on_edit():
    entities = [MessageEntityBold(offset=0, length=14)]
    messages = [FakeMessage(1, "bold old.com x", entities)]
    client = FakeClient(messages)
    run(engine.replace_posts(
        client, None, make_pairs(), [1],
        on_result=lambda outcome, mid: asyncio.sleep(0),
        cancel_event=asyncio.Event(), edit_delay=0.0,
    ))
    assert messages[0].message == "bold new.com x"
    assert messages[0].entities[0].offset == 0
    assert messages[0].entities[0].length == 14


def test_permanent_error_counts_failed_not_retry_forever():
    messages = [FakeMessage(1, "old.com here")]
    client = FakeClient(messages, fail_ids={1})
    outcomes = []

    async def collect(outcome, mid):
        outcomes.append(outcome)

    counters = run(engine.replace_posts(
        client, None, make_pairs(), [1],
        on_result=collect, cancel_event=asyncio.Event(), edit_delay=0.0,
    ))
    assert counters.failed == 1
    assert outcomes[0].kind == "failed"


def test_floodwait_is_waited_and_retried():
    messages = [FakeMessage(1, "old.com here")]
    client = FloodClient(messages, flood_once_ids={1})
    counters = run(engine.replace_posts(
        client, None, make_pairs(), [1],
        on_result=lambda outcome, mid: asyncio.sleep(0),
        cancel_event=asyncio.Event(), edit_delay=0.0,
    ))
    assert counters.updated == 1  # retried after the wait
    assert client.edits  # the edit eventually happened


def test_cancellation_stops_the_job():
    messages = [FakeMessage(i, f"old.com {i}") for i in range(1, 6)]
    client = FakeClient(messages)
    cancel = asyncio.Event()

    async def maybe_cancel(outcome, mid):
        cancel.set()  # cancel right after the first post

    # The run raises JobCancelled as soon as the cancel flag is observed.
    with pytest.raises(engine.JobCancelled):
        run(engine.replace_posts(
            client, None, make_pairs(), [1, 2, 3, 4, 5],
            on_result=maybe_cancel, cancel_event=cancel, edit_delay=0.0,
        ))
    # Already-updated posts stay updated; the rest were never touched.
    updated_ids = [mid for mid, text, _ in client.edits]
    assert updated_ids and len(updated_ids) < 5
    assert all(messages[mid - 1].message.startswith("new.com") for mid in updated_ids)
    assert any(messages[i].message.startswith("old.com") for i in range(len(updated_ids), 5))


def test_deleted_message_counts_skipped():
    client = FakeClient([])
    counters = run(engine.replace_posts(
        client, None, make_pairs(), [42],
        on_result=lambda outcome, mid: asyncio.sleep(0),
        cancel_event=asyncio.Event(), edit_delay=0.0,
    ))
    assert counters.skipped == 1 and counters.updated == 0


def test_scan_never_edits():
    messages = [FakeMessage(1, "old.com"), FakeMessage(2, "clean")]
    client = FakeClient(messages)
    outcome = run(engine.scan_channel(
        client, None, make_pairs(),
        on_progress=lambda counters: asyncio.sleep(0),
        progress_every=1, cancel_event=asyncio.Event(),
    ))
    assert client.edits == []  # scan phase must never edit
    assert outcome.counters.scanned == 2
    assert outcome.counters.matched == 1
    assert outcome.matched_ids == [1]


def test_scan_counts_unsupported_messages():
    messages = [FakeMessage(1, "old.com")]
    poll = FakeMessage(2, "poll old.com")
    poll.poll = object()
    service = FakeMessage(3, "service old.com")
    service.action = object()
    client = FakeClient(messages + [poll, service])
    outcome = run(engine.scan_channel(
        client, None, make_pairs(),
        on_progress=lambda counters: asyncio.sleep(0),
        progress_every=1, cancel_event=asyncio.Event(),
    ))
    assert outcome.counters.unsupported == 2
    assert outcome.matched_ids == [1]
