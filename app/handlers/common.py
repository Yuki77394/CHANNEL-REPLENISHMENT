"""Shared handler infrastructure: Deps container, user gate middleware,
message helpers."""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any, Optional

from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from app.config import Config
from app.database.repositories import Repositories
from app.jobs.manager import JobManager
from app.sessions.manager import SessionManager
from app.ui import keyboards as kb
from app.ui import text as ui
from app.workflow.states import State, Workflow, WorkflowManager

logger = logging.getLogger(__name__)


@dataclass
class Deps:
    """Single dependency container injected into every handler."""

    config: Config
    repos: Repositories
    sessions: SessionManager
    jobs: JobManager
    workflows: WorkflowManager
    bot: Any
    # Telegram activity logger (LOGGER_ID). Always usable: when no
    # LOGGER_ID is configured it degrades to a safe no-op logger.
    activity: Any = None

    def __post_init__(self) -> None:
        if self.activity is None:
            from app.monitoring.activity import ActivityLogger

            self.activity = ActivityLogger(self.bot, None)


class UserGateMiddleware:
    """Per-user middleware applied to private-chat updates.

    - Ignores non-private updates entirely (the bot is a private tool).
    - Rate limits each user's updates (button spam / flood protection).
    - Injects the user's own Workflow and serializes that user's updates
      with a personal lock, so double-taps can never interleave states.
      Different users are never blocked by each other.
    """

    def __init__(self, deps: Deps) -> None:
        self._deps = deps
        self._last_action: dict = {}

    async def __call__(self, handler, event, data):
        user = getattr(event, "from_user", None)
        if user is None or user.is_bot:
            return None

        chat = None
        if isinstance(event, Message):
            chat = event.chat
        elif isinstance(event, CallbackQuery) and event.message is not None:
            chat = event.message.chat
        if chat is None or chat.type != "private":
            return None

        now = time.monotonic()
        last = self._last_action.get(user.id, 0.0)
        if now - last < self._deps.config.CALLBACK_COOLDOWN_SECONDS:
            await safe_answer(event, ui.rate_limited())
            return None
        self._last_action[user.id] = now

        workflow = self._deps.workflows.get(user.id)
        if not self._deps.workflows.check_owner(workflow, user.id):
            # Ownership check: a workflow can only be driven by its owner.
            await safe_answer(event, ui.callback_expired())
            return None
        data["workflow"] = workflow
        data["deps"] = self._deps

        async with self._deps.workflows.lock(user.id):
            return await handler(event, data)


async def safe_answer(event: Any, text: Optional[str] = None, alert: bool = False) -> None:
    """Answer a callback without ever raising (old queries expire)."""
    if not isinstance(event, CallbackQuery):
        return
    try:
        await event.answer(text or "", show_alert=alert)
    except TelegramRetryAfter as exc:
        import asyncio

        await asyncio.sleep(exc.retry_after + 1)
    except Exception:
        pass


async def edit_or_send(
    event: Any,
    deps: Deps,
    chat_id: int,
    text: str,
    markup: Optional[InlineKeyboardMarkup] = None,
) -> None:
    """Edit the message a button was attached to; send a new one if the old
    message is no longer editable (keeps every screen reachable)."""
    message = getattr(event, "message", None)
    if isinstance(event, Message):
        try:
            await event.edit_text(text, reply_markup=markup)
            return
        except TelegramRetryAfter as exc:
            import asyncio

            await asyncio.sleep(exc.retry_after + 1)
        except Exception:
            pass
        try:
            await deps.bot.send_message(chat_id, text, reply_markup=markup)
        except Exception:
            logger.warning("edit_or_send failed for chat %s", chat_id)
        return

    if message is not None:
        try:
            await message.edit_text(text, reply_markup=markup)
            return
        except TelegramRetryAfter as exc:
            import asyncio

            await asyncio.sleep(exc.retry_after + 1)
        except TelegramBadRequest:
            pass
        except Exception:
            pass
    try:
        await deps.bot.send_message(chat_id, text, reply_markup=markup)
    except Exception:
        logger.warning("edit_or_send failed for chat %s", chat_id)


async def try_delete_user_message(deps: Deps, chat_id: int, message_id: Optional[int]) -> None:
    """Best-effort deletion of messages that contained OTP/passwords.

    The bot never stores or logs those values; deleting the chat bubble too
    reduces exposure on the user's device. Failures are ignored.
    """
    if message_id is None:
        return
    try:
        await deps.bot.delete_message(chat_id, message_id)
    except Exception:
        pass


async def send_main_menu(
    deps: Deps, chat_id: int, user_id: int, event: Any = None, *, reset: bool = True
) -> None:
    """Render the main menu.

    reset=True (default) clears the interactive workflow - this is what
    /start, /cancel and every explicit Cancel action expect. Back buttons
    that legitimately lead to the menu (e.g. from the mode screen) pass
    reset=False so already-entered pairs/channel data survive the trip and
    only an explicit Cancel ever wipes them.
    """
    workflow = deps.workflows.get(user_id)
    if reset:
        workflow.reset(State.IDLE)
    else:
        workflow.state = State.IDLE  # keep entered data
    connected = await deps.sessions.is_connected(user_id)
    masked = await deps.sessions.get_masked_phone(user_id) if connected else ""
    active_job = await deps.jobs.get_active_job(user_id)
    text = ui.welcome(
        connected=connected,
        masked_phone=masked,
        active_job=active_job is not None,
    )
    markup = kb.main_menu(connected=connected, active_job=active_job is not None)
    await edit_or_send(event, deps, chat_id, text, markup)


def channel_input_from_state(workflow: Workflow) -> Optional[dict]:
    return workflow.get("channel")


def mode_of(workflow: Workflow) -> str:
    return str(workflow.get("mode", "link"))
