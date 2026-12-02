"""/start, /help, /cancel commands and the main menu callback."""
from __future__ import annotations

import logging

from aiogram import Router, F
from aiogram.filters import Command, CommandStart
from aiogram.types import CallbackQuery, Message

from app.handlers.common import Deps, edit_or_send, safe_answer, send_main_menu
from app.ui import keyboards as kb
from app.ui import text as ui
from app.workflow.states import State

logger = logging.getLogger(__name__)

router = Router(name="start")


@router.message(CommandStart())
async def cmd_start(message: Message, deps: Deps) -> None:
    user = message.from_user
    await deps.repos.upsert_user(user.id, user.first_name or "", user.username or "")
    # A fresh /start intentionally cancels any half-finished login attempt.
    await deps.sessions.cancel_login(user.id)
    await send_main_menu(deps, message.chat.id, user.id, event=message)


@router.message(Command("help"))
async def cmd_help(message: Message, deps: Deps) -> None:
    await deps.repos.upsert_user(
        message.from_user.id, message.from_user.first_name or "", message.from_user.username or ""
    )
    markup = kb.back_only_kb()
    await edit_or_send(message, deps, message.chat.id, ui.help_text(), markup)


@router.message(Command("cancel"))
async def cmd_cancel(message: Message, deps: Deps, workflow) -> None:
    user_id = message.from_user.id
    active_job = await deps.jobs.get_active_job(user_id)
    if active_job is not None and active_job.get("status") in ("scanning", "running"):
        # Never cancel a running operation silently: show the confirmation.
        text = ui.cancel_running_confirm(
            active_job.get("counters", {}).get("processed", 0),
            active_job.get("counters", {}).get("updated", 0),
            str(active_job.get("channel_id", "")),
        )
        await edit_or_send(message, deps, message.chat.id, text, kb.cancel_running_kb())
        return

    if workflow.state != State.IDLE:
        await deps.sessions.cancel_login(user_id)
        workflow.reset(State.IDLE)
        await edit_or_send(message, deps, message.chat.id, ui.workflow_cancelled(), None)
        await send_main_menu(deps, message.chat.id, user_id)
        return

    await edit_or_send(message, deps, message.chat.id, ui.nothing_to_cancel(), None)


@router.callback_query(F.data == kb.CB_MENU)
async def cb_menu(callback: CallbackQuery, deps: Deps) -> None:
    await safe_answer(callback)
    await send_main_menu(deps, callback.message.chat.id, callback.from_user.id, event=callback)


@router.callback_query(F.data.startswith("noop:"))
async def cb_noop(callback: CallbackQuery) -> None:
    """Interactive indicator buttons (e.g. the page counter). They answer
    with their value instead of doing nothing."""
    await safe_answer(callback, f"{callback.data.removeprefix('noop:')}")
