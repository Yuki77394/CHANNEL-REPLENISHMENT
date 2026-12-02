"""Activity logger: sends important bot events to the LOGGER_ID chat.

Guarantees (spec sections 2 of the owner/logger update and 1 of the final
logger optimization update):
- LOGGER_ID comes from the environment (Config); when unset or invalid the
  logger is DISABLED and every method is a safe no-op.
- NON-BLOCKING: every event method formats its message, puts it on a bounded
  in-process queue and returns immediately. A single background worker task
  performs the Telegram send, so an unreachable, slow or rate-limited logger
  group can never delay a user operation (previously a send could stall the
  caller for up to the full 10 s send timeout; now the caller never waits).
- Logger failures (unavailable group, invalid id, missing permissions,
  Telegram API errors, timeouts) are swallowed and counted; they NEVER
  propagate and can therefore never crash the bot or interrupt a user flow.
- Exactly ONE background worker per logger instance: no task leaks, bounded
  memory (maxsize-queue; overflow events are dropped and counted). If the
  worker ever dies unexpectedly it is detected via a done-callback (the
  exception is retrieved, so asyncio never warns about unretrieved task
  exceptions) and restarted with the next event.
- Flood protection: at most max_per_minute messages per rolling 60 s window
  are sent; excess events are dropped and the drop count is reported in the
  next successful message. FloodWait responses are honoured ONCE with a
  bounded background pause (retry-after, capped) followed by a single retry
  - never a FloodWait loop, never a sleep in the caller's path.
- No silent loss in normal operation: the queue is drained by flush() during
  shutdown (main.py closes the logger before disconnecting), so the last
  events (bot stopping, task finished) are delivered, and persistent drops
  are always surfaced in the next successful log message.
- Privacy: OTP codes, 2FA passwords, session strings, API_HASH, BOT_TOKEN
  and the encryption key never reach this module. Phone numbers appear
  masked only. Error reports carry the exception TYPE NAME, never the
  exception text, so user-controlled fragments (pair values, input echoes)
  cannot leak.
- Bot-facing text uses the same Unicode small-caps typography as the UI;
  ids, phone masks and counters are data and stay verbatim. No emoji.
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from typing import Any, Deque, Optional, Tuple

from app.ui import text as ui
from app.utils.helpers import utcnow

logger = logging.getLogger(__name__)

# Rolling-window guard: the logger group must never be flooded by the bot.
DEFAULT_MAX_PER_MINUTE = 20
SEND_TIMEOUT_SECONDS = 10.0
# Bounded background backlog: keeps memory flat and surfaces overload as a
# counted drop instead of unbounded queue growth.
DEFAULT_QUEUE_SIZE = 200
# Longest pause the worker will sleep for a FloodWait (bounded retry window).
RETRY_AFTER_CAP_SECONDS = 45.0
# Default deadline for flush()/close() during shutdown. It must cover at
# least ONE full send timeout: a healthy-but-slow Telegram response may need
# up to SEND_TIMEOUT_SECONDS, and a shorter shutdown deadline would cancel
# an in-flight send that was about to succeed (dropping important final
# events such as "bot stopping").
FLUSH_TIMEOUT_SECONDS = SEND_TIMEOUT_SECONDS


def _ts() -> str:
    return utcnow().strftime("%Y-%m-%d %H:%M:%S")


class ActivityLogger:
    """Fire-and-forget Telegram activity logger for the LOGGER_ID chat.

    Every public event method returns immediately after enqueueing its
    message. Use flush() to wait until queued events have been delivered
    (used during shutdown so important logs are not lost) and close() to
    stop the background worker.
    """

    def __init__(
        self,
        bot: Any,
        chat_id: Optional[int],
        *,
        max_per_minute: int = DEFAULT_MAX_PER_MINUTE,
        send_timeout: float = SEND_TIMEOUT_SECONDS,
        queue_size: int = DEFAULT_QUEUE_SIZE,
        retry_after_cap: float = RETRY_AFTER_CAP_SECONDS,
    ) -> None:
        self._bot = bot
        self._chat_id = chat_id
        self._max_per_minute = max(1, max_per_minute)
        self._send_timeout = send_timeout
        self._retry_after_cap = max(0.0, retry_after_cap)
        self._queue: asyncio.Queue = asyncio.Queue(maxsize=max(1, queue_size))
        self._worker: Optional[asyncio.Task] = None
        self._closed = False
        self._sent_at: Deque[float] = deque()
        self._dropped = 0

    # ------------------------------------------------------------------
    # plumbing
    # ------------------------------------------------------------------

    @property
    def enabled(self) -> bool:
        """True when a LOGGER_ID is configured and a bot is available."""
        return self._chat_id is not None and self._bot is not None

    @property
    def pending(self) -> int:
        """Events currently waiting in the bounded backlog."""
        return self._queue.qsize()

    def _enqueue(self, body: str) -> None:
        """Queue an event without ever blocking or raising."""
        if not self.enabled or self._closed:
            return
        try:
            self._queue.put_nowait(body)
        except asyncio.QueueFull:
            self._dropped += 1
            logger.warning(
                "Activity log backlog full; event dropped (bounded memory)."
            )
            return
        self._ensure_worker()

    def _ensure_worker(self) -> None:
        """Start the single background worker if it is not running."""
        if self._closed:
            return
        if self._worker is not None and not self._worker.done():
            return
        self._worker = asyncio.create_task(
            self._worker_loop(), name="activity-logger-worker"
        )
        self._worker.add_done_callback(self._on_worker_done)

    def _on_worker_done(self, task: asyncio.Task) -> None:
        """Retrieve the worker outcome so no exception goes unhandled and
        clear the reference so the next event can restart the worker."""
        if self._worker is task:
            self._worker = None
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.error(
                "Activity logger worker died unexpectedly (%s); it will be "
                "restarted with the next event.", type(exc).__name__,
            )

    async def _worker_loop(self) -> None:
        """Single consumer: delivers queued events, one at a time, forever.

        Every exception is contained; CancelledError is the only way out
        (close() cancels this task after flush()).
        """
        while True:
            body = await self._queue.get()
            try:
                if body is not None:
                    await self._deliver(body)
            except asyncio.CancelledError:
                raise
            except Exception:
                # Absolutely nothing here may kill the worker.
                logger.exception("Activity logger worker internal error; event dropped.")
            finally:
                self._queue.task_done()

    async def _deliver(self, body: str) -> bool:
        """Best-effort background delivery. NEVER raises; returns True when
        delivered."""
        if not self._acquire_send_slot():
            return False

        text = self._header() + body
        if self._dropped:
            # The pending drop count is ATTACHED here but deliberately NOT
            # cleared yet: if this send fails, the accounting must survive
            # so the next successful message can still report it. The
            # counter is cleared only after a confirmed delivery below.
            text += small_caps_line(
                f"dropped by flood guard or backlog: {self._dropped}"
            )

        ok, wait = await self._try_send(text)
        if not ok and wait > 0:
            # FloodWait: one bounded pause in the BACKGROUND worker (never
            # in any caller path), then a single retry.
            await asyncio.sleep(wait)
            ok, _ = await self._try_send(text)
        if ok:
            self._sent_at.append(time.monotonic())
            # Delivered: the drop report reached the logger group, so the
            # accounting can be cleared now (and only now).
            self._dropped = 0
        return ok

    def _acquire_send_slot(self) -> bool:
        now = time.monotonic()
        while self._sent_at and now - self._sent_at[0] > 60.0:
            self._sent_at.popleft()
        if len(self._sent_at) >= self._max_per_minute:
            self._dropped += 1
            logger.info("Activity log message dropped by the flood guard.")
            return False
        return True

    async def _try_send(self, text: str) -> Tuple[bool, float]:
        """One send attempt. Returns (delivered, bounded-retry-after)."""
        try:
            await asyncio.wait_for(
                self._bot.send_message(self._chat_id, text),
                timeout=self._send_timeout,
            )
        except asyncio.CancelledError:
            raise
        except asyncio.TimeoutError:
            logger.warning(
                "Activity log send timed out; event discarded (never blocking)."
            )
            return False, 0.0
        except Exception as exc:
            # Unavailable group, invalid id, missing permissions, any
            # Telegram API error: the main bot keeps running as if logging
            # were off.
            wait = getattr(exc, "retry_after", None)          # aiogram
            if not isinstance(wait, (int, float)) or wait <= 0:
                wait = getattr(exc, "seconds", None)          # telethon
            if not isinstance(wait, (int, float)) or wait <= 0:
                wait = 0.0
            if wait > 0:
                capped = min(float(wait), self._retry_after_cap)
                logger.warning(
                    "Activity logger FloodWait %ss; pausing %.1fs in the "
                    "background worker only.", wait, capped,
                )
                return False, capped
            logger.warning(
                "Activity log send failed: %s (event discarded).",
                type(exc).__name__,
            )
            return False, 0.0
        return True, 0.0

    async def flush(self, timeout: float = FLUSH_TIMEOUT_SECONDS) -> bool:
        """Wait until every queued event has been delivered or dropped.

        Returns True when the backlog is empty within the deadline. Used on
        shutdown so important logs are not silently lost.
        """
        if not self.enabled:
            return True
        self._ensure_worker()  # revive a dead worker so the backlog drains
        if self._queue.empty():
            return True
        try:
            await asyncio.wait_for(self._queue.join(), timeout=timeout)
            return True
        except asyncio.TimeoutError:
            logger.warning(
                "Activity logger flush deadline exceeded; %d event(s) remain.",
                self._queue.qsize(),
            )
            return False

    async def close(self, timeout: float = FLUSH_TIMEOUT_SECONDS) -> None:
        """Flush remaining events, then stop the background worker.

        Idempotent: ``_closed`` is set first so a second call (and any event
        queued concurrently) becomes a safe no-op. The flush deadline covers
        at least one send timeout so a healthy-but-slow final send (e.g.
        the "bot stopping" event) can complete instead of being cancelled.
        """
        if self._closed:
            return
        self._closed = True
        if not self.enabled:
            return
        await self.flush(timeout)
        worker = self._worker
        if worker is not None:
            worker.cancel()
            # gather(return_exceptions=True) absorbs the worker's own
            # cancellation without swallowing ours.
            await asyncio.gather(worker, return_exceptions=True)
            self._worker = None

    def _header(self) -> str:
        return ui.TITLE + "\n" + ui.SEP + "\n"

    # ------------------------------------------------------------------
    # events (all fire-and-forget: they enqueue and return immediately)
    # ------------------------------------------------------------------

    async def bot_started(
        self, role: str, *, protection_on: bool, owner_configured: bool
    ) -> None:
        body = _body(
            ("event", "bot started", True),
            ("process", role, True),
            ("premium emoji protection", "on" if protection_on else "off", True),
            ("owner", "configured" if owner_configured else "not configured", True),
            ("logger group", "active", True),
            ("time", _ts() + " utc"),
        )
        self._enqueue(body)

    async def bot_stopping(self) -> None:
        body = _body(
            ("event", "bot stopping", True),
            ("time", _ts() + " utc"),
        )
        self._enqueue(body)

    async def login_started(self, user_id: int, masked_phone: str) -> None:
        body = _body(
            ("event", "login code sent", True),
            ("user", user_id),
            ("phone", masked_phone or "-"),
            ("time", _ts() + " utc"),
        )
        self._enqueue(body)

    async def login_success(self, user_id: int, masked_phone: str) -> None:
        body = _body(
            ("event", "account connected", True),
            ("user", user_id),
            ("phone", masked_phone or "-"),
            ("time", _ts() + " utc"),
        )
        self._enqueue(body)

    async def login_failed(self, user_id: int, reason: str) -> None:
        # `reason` is a fixed operator-facing category (never a secret).
        body = _body(
            ("event", "login failed", True),
            ("user", user_id),
            ("reason", reason, True),
            ("time", _ts() + " utc"),
        )
        self._enqueue(body)

    async def logout(self, user_id: int, masked_phone: str) -> None:
        body = _body(
            ("event", "account disconnected", True),
            ("user", user_id),
            ("phone", masked_phone or "-"),
            ("time", _ts() + " utc"),
        )
        self._enqueue(body)

    async def task_started(
        self, user_id: int, channel_id: str, mode: str,
        pairs_count: int, operation: str = "scan",
    ) -> None:
        body = _body(
            ("event", "replacement task started", True),
            ("operation", operation, True),
            ("user", user_id),
            ("channel", channel_id or "-"),
            ("mode", _mode_label(mode), True),
            ("pairs", pairs_count),
            ("time", _ts() + " utc"),
        )
        self._enqueue(body)

    async def task_finished(
        self,
        user_id: int,
        channel_id: str,
        mode: str,
        status: str,
        *,
        updated: int = 0,
        skipped: int = 0,
        failed: int = 0,
        pairs_count: int = 0,
        emoji_kept: Optional[int] = None,
        emoji_skips: Optional[int] = None,
        emoji_verify_failures: Optional[int] = None,
    ) -> None:
        body = _body(
            ("event", "replacement task finished", True),
            ("user", user_id),
            ("channel", channel_id or "-"),
            ("mode", _mode_label(mode), True),
            ("status", status, True),
            ("updated", updated),
            ("skipped", skipped),
            ("failed", failed),
            ("pairs", pairs_count),
        )
        if emoji_kept is not None or emoji_skips is not None:
            body += _kv_line(
                "premium emoji",
                f"kept {emoji_kept or 0} / skips {emoji_skips or 0}"
                f" / verify-fail {emoji_verify_failures or 0}",
            )
        body += _kv_line("time", _ts() + " utc")
        self._enqueue(body)

    async def task_failed(
        self, user_id: int, channel_id: str, reason: str
    ) -> None:
        """Operational task failure (session invalid, channel gone, ...)."""
        body = _body(
            ("event", "replacement task failed", True),
            ("user", user_id),
            ("channel", channel_id or "-"),
            ("reason", reason, True),
            ("time", _ts() + " utc"),
        )
        self._enqueue(body)

    async def protection_skips(
        self, user_id: int, channel_id: str,
        unsafe_matches: int, unsafe_posts: int,
    ) -> None:
        """Premium Emoji Protection skips: matches left unapplied because
        they overlapped a protected custom emoji (and posts left untouched
        because ALL their matches were unsafe)."""
        body = _body(
            ("event", "premium emoji protection skips", True),
            ("user", user_id),
            ("channel", channel_id or "-"),
            ("unsafe matches skipped", unsafe_matches),
            ("posts left untouched", unsafe_posts),
            ("time", _ts() + " utc"),
        )
        self._enqueue(body)

    async def error(
        self, context: str, exc: Optional[BaseException] = None,
        *, user_id: Optional[int] = None,
    ) -> None:
        """Important error report. Only the exception TYPE NAME is sent;
        exception text may embed user-controlled fragments and is never
        forwarded to Telegram."""
        lines = [("event", "error", True), ("context", context, True)]
        if user_id is not None:
            lines.append(("user", user_id))
        if exc is not None:
            # Exception class names are technical data: verbatim, never
            # styled, so operators can grep them directly.
            lines.append(("exception", type(exc).__name__))
        lines.append(("time", _ts() + " utc"))
        self._enqueue(_body(*lines))


# ----------------------------------------------------------------------
# formatting helpers (small-caps labels; fixed bot vocabulary is styled,
# ids/phones/counters/timestamps are data and stay verbatim)
# ----------------------------------------------------------------------


def small_caps_line(label: str) -> str:
    return ui.small_caps(label)


def _kv_line(label: str, value: Any, style_value: bool = False) -> str:
    rendered = ui.small_caps(str(value)) if style_value else str(value)
    return ui.small_caps(f"{label}: ") + rendered + "\n"


def _body(*entries: tuple) -> str:
    return "".join(_kv_line(*entry) for entry in entries)


def _mode_label(mode: str) -> str:
    return str(ui.MODE_LABELS.get(mode, mode))
