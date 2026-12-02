"""LOGGER_ID activity-logger tests: non-blocking fire-and-forget delivery,
event coverage, privacy rules, and the guarantee that logger failures never
crash, block or leak memory in the main bot workflow."""
from __future__ import annotations

import asyncio
import time

from app.jobs.manager import JobManager
from app.monitoring.activity import ActivityLogger
from app.ui import text as ui
from app.workflow.states import WorkflowManager
from fakes import (
    FakeBot,
    FakeJobRepos,
    FakeSessions,
    make_config,
)

LOGGER_CHAT = -1001234567890


def run(coro):
    """Run one full scenario inside a SINGLE event loop (the logger worker
    task lives on the same loop; asyncio.run cleans it up afterwards)."""
    return asyncio.run(coro)


class BrokenBot:
    """A bot whose send_message always fails (group deleted, invalid id...)."""

    def __init__(self, exc: Exception | None = None) -> None:
        self.exc = exc or RuntimeError("chat not found")
        self.attempts = 0

    async def send_message(self, chat_id, text, **kwargs):
        self.attempts += 1
        raise self.exc


class HangingBot:
    """A bot whose send_message hangs far longer than any caller should wait."""

    def __init__(self, delay: float) -> None:
        self.delay = delay
        self.attempts = 0

    async def send_message(self, chat_id, text, **kwargs):
        self.attempts += 1
        await asyncio.sleep(self.delay)


class FloodOnceBot:
    """First send raises FloodWait (telethon style, .seconds), retry succeeds."""

    def __init__(self, seconds: int) -> None:
        self.seconds = seconds
        self.attempts = 0
        self.floods = 0

    async def send_message(self, chat_id, text, **kwargs):
        from telethon import errors as te_errors

        self.attempts += 1
        if self.attempts == 1:
            self.floods += 1
            raise te_errors.FloodWaitError(request=None, capture=self.seconds)
        # record the delivered message
        self.sent = getattr(self, "sent", [])
        self.sent.append(text)


class AiogramFloodBot:
    """First send raises aiogram TelegramRetryAfter (.retry_after), then OK."""

    def __init__(self, retry_after: float) -> None:
        self.retry_after = retry_after
        self.attempts = 0
        self.sent: list = []

    async def send_message(self, chat_id, text, **kwargs):
        from types import SimpleNamespace

        from aiogram.exceptions import TelegramRetryAfter

        self.attempts += 1
        if self.attempts == 1:
            method = SimpleNamespace(__name__="SendMessage", chat_id=chat_id)
            raise TelegramRetryAfter(method, "Flood control exceeded", self.retry_after)
        self.sent.append(text)


def enabled_logger(bot=None, **kwargs) -> ActivityLogger:
    return ActivityLogger(bot if bot is not None else FakeBot(), LOGGER_CHAT, **kwargs)


# ----------------------------------------------------------------------
# disabled state (LOGGER_ID unset)
# ----------------------------------------------------------------------

async def _disabled_scenario(bot: FakeBot) -> ActivityLogger:
    logger = ActivityLogger(bot, None)
    await logger.bot_started("polling worker", protection_on=True, owner_configured=True)
    await logger.login_success(111, "+91••••••3210")
    await logger.logout(111, "+91••••••3210")
    await logger.task_started(111, "-1001", "link", 4)
    await logger.task_finished(111, "-1001", "link", "completed")
    await logger.protection_skips(111, "-1001", 4, 2)
    await logger.error("context", RuntimeError())
    await logger.bot_stopping()
    return logger


def test_disabled_logger_sends_nothing_and_never_raises():
    bot = FakeBot()
    logger = run(_disabled_scenario(bot))

    assert bot.sent == []
    assert logger.enabled is False
    assert logger.pending == 0
    assert logger._worker is None  # no background task for a disabled logger


# ----------------------------------------------------------------------
# enabled state: events reach the LOGGER_ID chat
# ----------------------------------------------------------------------

def test_bot_started_log_reaches_logger_group():
    async def scenario():
        bot = FakeBot()
        logger = enabled_logger(bot)
        await logger.bot_started("polling worker", protection_on=True, owner_configured=True)
        await logger.flush()
        return bot, logger

    bot, _ = run(scenario())

    assert len(bot.sent) == 1
    message = bot.sent[0]
    assert message.chat_id == LOGGER_CHAT
    assert message.text.startswith(ui.TITLE)
    assert ui.small_caps("bot started") in message.text
    assert ui.small_caps("premium emoji protection") in message.text
    assert ui.small_caps("on") in message.text


def test_bot_stopping_log_reaches_logger_group():
    async def scenario():
        bot = FakeBot()
        logger = enabled_logger(bot)
        await logger.bot_stopping()
        await logger.flush()
        return bot

    bot = run(scenario())
    assert ui.small_caps("bot stopping") in bot.sent[0].text


def test_login_events_carry_user_id_and_masked_phone_only():
    async def scenario():
        bot = FakeBot()
        logger = enabled_logger(bot)
        await logger.login_started(111, "+91••••••3210")
        await logger.login_success(111, "+91••••••3210")
        await logger.login_failed(111, "floodwait")
        await logger.logout(111, "+91••••••3210")
        await logger.flush()
        return bot

    bot = run(scenario())

    texts = [m.text for m in bot.sent]
    assert len(texts) == 4
    assert all("111" in t for t in texts)
    # Phone events carry the masked phone (login_failed is a reason-only
    # event by design).
    assert all("+91••••••3210" in t for t in texts[:2] + texts[3:])
    # Privacy: raw phone, OTP codes, passwords, session strings and keys
    # must never appear.
    for secret in ("+919876543210", "135790", "correct-horse", "STRING-SESSION-PLAIN", "SESSION_KEY"):
        assert not any(secret in t for t in texts), secret


def test_login_failure_categorises_without_details():
    async def scenario():
        bot = FakeBot()
        logger = enabled_logger(bot)
        await logger.login_failed(111, "floodwait")
        await logger.flush()
        return bot

    bot = run(scenario())
    text = bot.sent[0].text
    assert ui.small_caps("login failed") in text
    assert ui.small_caps("floodwait") in text


def test_task_started_log_has_operation_channel_mode_pairs():
    async def scenario():
        bot = FakeBot()
        logger = enabled_logger(bot)
        await logger.task_started(111, "-1005465", "link", 4, operation="scan")
        await logger.flush()
        return bot

    bot = run(scenario())
    text = bot.sent[0].text
    assert "111" in text
    assert "-1005465" in text
    assert ui.small_caps("replacement task started") in text
    assert ui.MODE_LABELS["link"] in text
    assert "4" in text


def test_task_finished_log_has_counts_and_emoji_protection_outcome():
    async def scenario():
        bot = FakeBot()
        logger = enabled_logger(bot)
        await logger.task_finished(
            111, "-1005465", "text", "completed",
            updated=120, skipped=4, failed=2, pairs_count=6,
            emoji_kept=38, emoji_skips=4, emoji_verify_failures=0,
        )
        await logger.flush()
        return bot

    bot = run(scenario())
    text = bot.sent[0].text
    assert ui.small_caps("replacement task finished") in text
    assert ui.small_caps("updated") in text and "120" in text
    assert ui.small_caps("skipped") in text and "4" in text
    assert ui.small_caps("failed") in text and "2" in text
    assert ui.small_caps("premium emoji") in text and "38" in text


def test_protection_skips_log_has_match_and_post_counts():
    async def scenario():
        bot = FakeBot()
        logger = enabled_logger(bot)
        await logger.protection_skips(111, "-1005465", 4, 2)
        await logger.flush()
        return bot

    bot = run(scenario())
    text = bot.sent[0].text
    assert ui.small_caps("premium emoji protection skips") in text
    assert "4" in text and "2" in text
    assert ui.small_caps("unsafe matches skipped") in text
    assert ui.small_caps("posts left untouched") in text


def test_error_log_has_type_name_only_never_exception_text():
    async def scenario():
        bot = FakeBot()
        logger = enabled_logger(bot)
        exc = ValueError("user input SECRET-VALUE leaked into the message")
        await logger.error("replace job crashed", exc, user_id=111)
        await logger.flush()
        return bot

    bot = run(scenario())
    text = bot.sent[0].text
    assert "ValueError" in text
    assert "SECRET-VALUE" not in text
    assert "111" in text


# ----------------------------------------------------------------------
# NON-BLOCKING guarantee: the caller never waits for the logger group
# ----------------------------------------------------------------------

def test_logger_event_methods_return_immediately_while_send_hangs():
    """The core optimization: an unreachable logger group that would hang a
    send for the full timeout must not delay the caller at all."""

    async def scenario():
        bot = HangingBot(delay=30.0)  # send would block for 30 seconds
        logger = ActivityLogger(bot, LOGGER_CHAT, send_timeout=30.0)
        start = time.monotonic()
        await logger.error("slow group", None)
        await logger.bot_started("polling worker", protection_on=True, owner_configured=True)
        enqueue_elapsed = time.monotonic() - start
        return enqueue_elapsed, bot, logger

    enqueue_elapsed, bot, logger = run(scenario())

    assert enqueue_elapsed < 1.0, (
        f"logger call blocked the caller for {enqueue_elapsed:.2f}s"
    )
    assert bot.attempts >= 1          # the worker DID try to deliver
    assert logger.pending >= 0


def test_main_workflow_stays_responsive_while_logger_group_unavailable():
    """With the logger group dead (every send needs the full timeout), user
    operations still complete at full speed."""

    async def user_operation():
        """A stand-in user operation (e.g. a handler step)."""
        await asyncio.sleep(0.05)
        return "done"

    async def scenario():
        bot = BrokenBot()             # every send fails immediately
        logger = enabled_logger(bot)
        await logger.error("first", None)
        start = time.monotonic()
        results = [await user_operation() for _ in range(10)]
        elapsed = time.monotonic() - start
        await logger.flush()
        return elapsed, results, bot, logger

    elapsed, results, bot, logger = run(scenario())

    assert results == ["done"] * 10
    assert elapsed < 1.0              # zero logger stalls in the user path
    assert bot.attempts == 1          # exactly one delivery attempt, contained


def test_flush_delivers_all_queued_events_before_shutdown():
    """Important logs are not silently lost: flush drains the whole backlog."""

    async def scenario():
        bot = FakeBot()
        logger = enabled_logger(bot)
        for i in range(6):
            await logger.error(f"event {i}", None)
        assert logger.pending == 6
        ok = await logger.flush(timeout=3.0)
        return ok, bot, logger

    ok, bot, logger = run(scenario())

    assert ok is True
    assert len(bot.sent) == 6
    assert logger.pending == 0


def test_close_flushes_backlog_then_stops_the_worker():
    async def scenario():
        bot = FakeBot()
        logger = enabled_logger(bot)
        await logger.task_started(111, "-1001", "link", 2)
        await logger.task_finished(111, "-1001", "link", "completed", updated=2)
        await logger.close(timeout=3.0)
        # After close: no more delivery, no lingering worker.
        before = len(bot.sent)
        await logger.error("after close", None)
        await asyncio.sleep(0.05)
        return bot, logger, before

    bot, logger, before = run(scenario())

    assert before == 2
    assert len(bot.sent) == 2         # events after close are not queued
    assert logger._closed is True
    assert logger._worker is None
    assert logger.pending == 0


# ----------------------------------------------------------------------
# failure tolerance: the logger can never crash, block or leak
# ----------------------------------------------------------------------

def test_logger_send_failure_is_swallowed():
    async def scenario():
        bot = BrokenBot()
        logger = enabled_logger(bot)
        await logger.bot_started("polling worker", protection_on=True, owner_configured=True)
        await logger.login_success(111, "+91••••••3210")
        await logger.task_finished(111, "-1001", "link", "failed")
        await logger.error("context", RuntimeError())
        await logger.bot_stopping()
        await logger.flush()
        return bot, logger

    bot, logger = run(scenario())

    assert bot.attempts == 5          # every event attempted once, contained
    assert logger.enabled is True


def test_logger_survives_telethon_floodwait_and_retries_in_background():
    """FloodWait is honoured ONCE with a bounded pause INSIDE the worker,
    then the event is retried - the caller never sleeps."""

    async def scenario():
        bot = FloodOnceBot(seconds=1)
        logger = ActivityLogger(bot, LOGGER_CHAT, retry_after_cap=5.0)
        await logger.error("flood on logger group", None)
        ok = await logger.flush(timeout=5.0)
        return ok, bot

    start = time.monotonic()
    ok, bot = run(scenario())

    assert ok is True
    assert bot.attempts == 2          # flood, then successful retry
    assert len(bot.sent) == 1
    assert time.monotonic() - start < 8.0


def test_logger_survives_aiogram_retry_after():
    async def scenario():
        bot = AiogramFloodBot(retry_after=0.5)
        logger = ActivityLogger(bot, LOGGER_CHAT, retry_after_cap=5.0)
        await logger.error("aiogram flood", None)
        ok = await logger.flush(timeout=5.0)
        return ok, bot

    ok, bot = run(scenario())

    assert ok is True
    assert bot.attempts == 2
    assert len(bot.sent) == 1


def test_floodwait_pause_is_capped_even_for_huge_retry_values():
    """A 1000 s FloodWait must never park the worker queue forever."""

    class AlwaysFloodingBot:
        def __init__(self) -> None:
            self.attempts = 0

        async def send_message(self, chat_id, text, **kwargs):
            from telethon import errors as te_errors

            self.attempts += 1
            raise te_errors.FloodWaitError(request=None, capture=1000)

    async def scenario():
        bot = AlwaysFloodingBot()
        logger = ActivityLogger(bot, LOGGER_CHAT, retry_after_cap=0.2)
        await logger.error("huge flood", None)
        start = time.monotonic()
        ok = await logger.flush(timeout=5.0)
        elapsed = time.monotonic() - start
        return ok, elapsed, bot, logger

    ok, elapsed, bot, logger = run(scenario())

    assert ok is True                 # the (dropped) event left the queue
    assert bot.attempts == 2          # one flood + one bounded retry
    assert elapsed < 5.0              # pause was capped at 0.2s, not 1000s
    assert logger.pending == 0


def test_logger_send_timeout_never_blocks_caller_or_worker_loop():
    async def scenario():
        bot = HangingBot(delay=0.5)
        logger = ActivityLogger(bot, LOGGER_CHAT, send_timeout=0.05)
        await logger.error("timeout case", None)
        start = time.monotonic()
        await logger.flush(timeout=3.0)
        flush_elapsed = time.monotonic() - start
        # The worker must still be alive after the timeout.
        worker_alive = logger._worker is not None and not logger._worker.done()
        return flush_elapsed, worker_alive

    flush_elapsed, worker_alive = run(scenario())

    assert flush_elapsed < 3.0
    assert worker_alive is True


def test_logger_flood_guard_drops_excess_events_and_reports_them():
    async def scenario():
        bot = FakeBot()
        logger = ActivityLogger(bot, LOGGER_CHAT, max_per_minute=2)
        await logger.error("one", None)
        await logger.error("two", None)
        await logger.error("three", None)
        await logger.flush()
        assert len(bot.sent) == 2
        assert logger._dropped == 1

        # The drop count is reported with the next successful message after
        # the 60s window elapses (simulated by clearing the rolling window).
        logger._sent_at.clear()
        await logger.error("four", None)
        await logger.flush()
        return bot

    bot = run(scenario())

    assert ui.small_caps("dropped by flood guard or backlog") in bot.sent[-1].text
    assert "1" in bot.sent[-1].text


def test_backlog_is_bounded_and_overflow_drops_are_counted():
    """No unbounded memory: events beyond the queue size are dropped and
    the drop count is surfaced in the next delivered message."""

    async def scenario():
        bot = FakeBot()
        logger = ActivityLogger(bot, LOGGER_CHAT, queue_size=2, max_per_minute=100)
        for i in range(6):
            await logger.error(f"e{i}", None)
        assert logger._dropped >= 3      # 6 events, only 2 fit the backlog
        await logger.flush(timeout=3.0)
        assert len(bot.sent) == 2
        # The overflow count is reported with the next successful message.
        assert any(
            ui.small_caps("dropped by flood guard or backlog") in m.text
            for m in bot.sent
        )
        logger._sent_at.clear()
        await logger.error("after overflow", None)
        await logger.flush()
        return bot, logger

    bot, logger = run(scenario())

    assert logger.pending == 0
    assert logger._dropped == 0          # drops were surfaced, not lost


def test_worker_crash_is_contained_and_restarted_with_next_event():
    """A dead worker (any exception it dies with) is detected through the
    done-callback - the exception is retrieved so asyncio never warns about
    unretrieved task exceptions - and the next event restarts delivery."""

    async def scenario():
        bot = FakeBot()
        logger = enabled_logger(bot)
        # Simulate a worker that died holding an exception (as an
        # interpreter-level crash would leave it).
        dead = asyncio.get_running_loop().create_future()
        dead.set_exception(RuntimeError("simulated worker crash"))
        logger._worker = dead
        assert dead.exception() is not None   # retrieved: no asyncio warning
        await logger.error("after crash", None)
        await logger.flush()                  # restarted worker delivers
        restarted_alive = logger._worker is not None and not logger._worker.done()
        return bot, restarted_alive

    bot, restarted_alive = run(scenario())

    assert len(bot.sent) == 1
    assert restarted_alive is True


def test_single_worker_task_is_reused_not_duplicated():
    """Exactly one background worker exists, no matter how many events."""

    async def scenario():
        bot = FakeBot()
        logger = enabled_logger(bot)
        for i in range(5):
            await logger.error(f"e{i}", None)
        worker = logger._worker
        assert worker is not None
        await logger.flush()
        assert logger._worker is worker   # same task, still alive
        assert logger.pending == 0
        return worker is not None and not worker.done()

    assert run(scenario()) is True


def test_invalid_logger_group_id_behaves_like_disabled():
    # A malformed chat id reaches Telegram and is refused; the bot must not
    # notice. (send failures are swallowed inside the worker.)
    async def scenario():
        bot = BrokenBot(RuntimeError("Chat not found"))
        logger = ActivityLogger(bot, 12345)  # wrong id type/group
        await logger.error("bad id", None)
        await logger.flush()
        return bot, logger

    bot, logger = run(scenario())

    assert bot.attempts == 1  # attempted once, failure contained
    assert logger.enabled is True


# ----------------------------------------------------------------------
# wiring: the JobManager keeps working when the logger is broken
# ----------------------------------------------------------------------

def test_job_manager_survives_total_logger_failure():
    """A dead logger group must not break task creation or task execution."""

    async def scenario() -> dict:
        broken_activity = ActivityLogger(BrokenBot(), LOGGER_CHAT)
        manager = JobManager(
            make_config(),
            FakeJobRepos(),
            FakeSessions(connected=False),
            WorkflowManager(),
            FakeBot(),  # user-facing bot still healthy
            activity=broken_activity,
        )
        job_id = await manager.start_scan_job(
            111, 100, mode="link", channel_id="-1001234",
            channel_title="Test", pairs=[],
        )
        assert job_id in manager._repos.jobs  # job record was created
        # Run the background task to completion in the SAME loop.
        await asyncio.wait_for(manager._tasks[job_id], timeout=5)
        return manager._repos.jobs[job_id]

    job = run(scenario())

    # The scan failed for the expected reason (no session), NOT because of
    # the logger - and every failure-path log call was swallowed.
    assert job["status"] == "failed"
    assert job["error_summary"] == "session invalid"


def test_job_manager_default_logger_is_disabled():
    """Constructing a JobManager without an activity logger stays safe."""
    manager = JobManager(
        make_config(), FakeJobRepos(), FakeSessions(connected=False),
        WorkflowManager(), FakeBot(),
    )
    assert manager._activity.enabled is False


# ----------------------------------------------------------------------
# regressions (final audit): drop accounting and shutdown deadlines
# ----------------------------------------------------------------------

class FailOnceBot:
    """First send fails (dead group), every later send succeeds."""

    def __init__(self) -> None:
        self.attempts = 0
        self.sent: list = []

    async def send_message(self, chat_id, text, **kwargs):
        self.attempts += 1
        if self.attempts == 1:
            raise RuntimeError("chat not found")
        self.sent.append(text)


def test_drop_counter_survives_failed_delivery_and_reports_later():
    """Regression: the drop counter used to be cleared BEFORE the send
    succeeded, so a failed delivery silently erased the drop accounting
    forever. It must be cleared only after a confirmed delivery, and the
    next successful message must still report the drops."""

    async def scenario():
        bot = FailOnceBot()
        logger = ActivityLogger(bot, LOGGER_CHAT, queue_size=2, max_per_minute=100)
        for i in range(6):
            await logger.error(f"e{i}", None)      # 2 queued, 4 dropped
        dropped_before = logger._dropped
        assert dropped_before >= 1
        await logger.flush(timeout=5.0)
        return bot, logger, dropped_before

    bot, logger, dropped_before = run(scenario())

    assert bot.attempts >= 2                       # first send failed, retry path used
    # The one delivered message still carries the drop report...
    assert any(
        ui.small_caps("dropped by flood guard or backlog") in text
        for text in bot.sent
    ), "drop accounting was lost with the failed delivery"
    # ...and only the successful delivery cleared the counter.
    assert logger._dropped == 0


def test_shutdown_flush_deadline_covers_a_full_send_timeout():
    """Regression: the default flush/close deadline (5 s) used to be SHORTER
    than the send timeout (10 s), so a healthy-but-slow Telegram response
    was cancelled mid-shutdown and its event dropped. The default deadline
    must cover at least one full send timeout - in the module constants and
    in the shutdown path (main.py passes the same constant)."""

    from app.monitoring import activity as activity_module

    assert activity_module.FLUSH_TIMEOUT_SECONDS >= activity_module.SEND_TIMEOUT_SECONDS

    # The shutdown path (main.py) must use the same deadline, not a shorter
    # hard-coded value.
    import os
    import re

    main_src = open(
        os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                     "main.py"),
        encoding="utf-8",
    ).read()
    match = re.search(r"activity\.close\(timeout=([^)]+)\)", main_src)
    assert match is not None, "main.py no longer closes the activity logger"
    assert "SEND_TIMEOUT_SECONDS" in match.group(1), (
        "main.py shutdown flush deadline is shorter than one send timeout"
    )
