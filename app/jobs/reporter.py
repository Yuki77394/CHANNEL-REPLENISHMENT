"""Throttled progress message reporter for background jobs."""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Callable, Optional, Tuple

from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramNotFound,
    TelegramRetryAfter,
)

logger = logging.getLogger(__name__)


async def safe_edit_message(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    text: str,
    reply_markup: Any = None,
) -> Optional[int]:
    """Edit a bot message defensively.

    Returns the message id actually holding the content (a NEW message is
    sent when the old one became unavailable), or None when even that
    failed. Never raises to the caller.
    """
    if message_id is None:
        return await safe_send_message(bot, chat_id, text, reply_markup)
    try:
        await bot.edit_message_text(
            chat_id=chat_id, message_id=message_id, text=text, reply_markup=reply_markup
        )
        return message_id
    except TelegramRetryAfter as exc:
        await asyncio.sleep(exc.retry_after + 1)
        return await safe_edit_message(bot, chat_id, message_id, text, reply_markup)
    except TelegramBadRequest as exc:
        lowered = str(exc).lower()
        if "message is not modified" in lowered:
            return message_id
        # Message deleted or not editable anymore: fall back to a new one.
        return await safe_send_message(bot, chat_id, text, reply_markup)
    except (TelegramNotFound, TelegramForbiddenError):
        return None
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("safe_edit_message failed: %s", type(exc).__name__)
        return None


async def safe_send_message(
    bot: Any, chat_id: int, text: str, reply_markup: Any = None
) -> Optional[int]:
    try:
        message = await bot.send_message(chat_id, text, reply_markup=reply_markup)
        return message.message_id
    except TelegramRetryAfter as exc:
        await asyncio.sleep(exc.retry_after + 1)
        return await safe_send_message(bot, chat_id, text, reply_markup)
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("safe_send_message failed: %s", type(exc).__name__)
        return None


class ProgressReporter:
    """Edits ONE progress message with time-based throttling.

    Telegram floods are prevented by never editing more often than
    min_interval seconds (plus retry-after handling in safe_edit_message).
    """

    def __init__(
        self,
        bot: Any,
        chat_id: int,
        message_id: Optional[int],
        *,
        min_interval: float = 3.0,
        pause_fn: Optional[Callable[[], bool]] = None,
    ) -> None:
        self._bot = bot
        self.chat_id = chat_id
        self.message_id = message_id
        self._min_interval = min_interval
        self._last_edit = 0.0
        self._pause_fn = pause_fn
        self.render: Optional[Callable[[], Tuple[str, Any]]] = None
        self.note: Optional[str] = None
        # A short human status line shown under the live progress bar
        # ("Processing posts...", "Waiting for rate limit..."). Cleared when
        # the job moves to its final state. Never implies completion.
        self.status: Optional[str] = None

    async def update(self, *, force: bool = False) -> None:
        """Re-render and edit the progress message (throttled)."""
        if self.render is None:
            return
        if self._pause_fn is not None and self._pause_fn() and not force:
            return
        now = time.monotonic()
        if not force and (now - self._last_edit) < self._min_interval:
            return
        self._last_edit = now
        text, markup = self.render()
        new_id = await safe_edit_message(self._bot, self.chat_id, self.message_id, text, markup)
        if new_id is not None:
            self.message_id = new_id

    async def flood_wait(self, seconds: int, note_text: str) -> None:
        """Show a persistent rate-limit note while waiting."""
        self.note = note_text
        self.status = f"Waiting for rate limit ({seconds}s)..."
        await self.update(force=True)

    def clear_note(self) -> None:
        self.note = None
        self.status = None

    def set_status(self, status: Optional[str]) -> None:
        """Update the short status line shown under the progress bar.

        Set to None to clear it. The next throttled update() picks it up; no
        edit is forced here so this never adds an extra message edit on its
        own.
        """
        self.status = status
