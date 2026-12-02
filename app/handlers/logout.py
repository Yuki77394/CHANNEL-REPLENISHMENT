"""Logout flow: revoke authorization, delete encrypted session, clean state."""
from __future__ import annotations

import logging

from aiogram import Router, F
from aiogram.types import CallbackQuery

from app.handlers.common import Deps, edit_or_send, safe_answer, send_main_menu
from app.ui import keyboards as kb
from app.ui import text as ui

logger = logging.getLogger(__name__)

router = Router(name="logout")


@router.callback_query(F.data == kb.CB_LOGOUT_START)
async def cb_logout_start(callback: CallbackQuery, deps: Deps) -> None:
    user_id = callback.from_user.id
    if not await deps.sessions.is_connected(user_id):
        await safe_answer(callback)
        await edit_or_send(callback, deps, callback.message.chat.id,
                           ui.not_connected(), kb.main_menu(connected=False))
        return
    masked = await deps.sessions.get_masked_phone(user_id)
    await safe_answer(callback)
    await edit_or_send(callback, deps, callback.message.chat.id,
                       ui.logout_confirm(masked), kb.logout_confirm_kb())


@router.callback_query(F.data == kb.CB_LOGOUT_CONFIRM)
async def cb_logout_confirm(callback: CallbackQuery, deps: Deps) -> None:
    user_id = callback.from_user.id
    masked = await deps.sessions.get_masked_phone(user_id)
    await safe_answer(callback)
    # This touches only THIS user's session, workflow and database records.
    await deps.sessions.logout(user_id)
    await deps.repos.delete_pending_login(user_id)
    deps.workflows.reset(user_id)
    # Activity log: masked phone only, never session material.
    await deps.activity.logout(user_id, masked)
    await edit_or_send(callback, deps, callback.message.chat.id,
                       ui.account_disconnected(), None)
    await send_main_menu(deps, callback.message.chat.id, user_id, event=callback)
