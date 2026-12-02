"""Text-message dispatch by workflow state, plus the non-text fallback."""
from __future__ import annotations

import logging

from aiogram import Router, F
from aiogram.types import Message

from app.handlers import login as login_flow
from app.handlers import pairs as pairs_flow
from app.handlers import replacement as replacement_flow
from app.handlers.common import Deps, send_main_menu
from app.ui import text as ui
from app.workflow.states import State

logger = logging.getLogger(__name__)

router = Router(name="text_dispatch")

_STEP_HINTS = {
    State.LOGIN_PHONE: "the phone number",
    State.LOGIN_OTP: "the login code",
    State.LOGIN_PASSWORD: "the 2FA password",
    State.REPL_CHANNEL: "the channel ID",
    State.PAIRS_INPUT: "the OLD/NEW pairs",
    State.PAIR_EDIT_VALUE: "the new pair value",
}


@router.message(F.text)
async def dispatch_text(message: Message, deps: Deps, workflow) -> None:
    text = (message.text or "").strip()
    if text.startswith("/"):
        await message.answer(ui.unknown_command())
        return

    state = workflow.state
    if state == State.LOGIN_PHONE:
        await login_flow.process_phone(message, deps, workflow)
        return
    if state == State.LOGIN_OTP:
        await login_flow.process_otp(message, deps, workflow)
        return
    if state == State.LOGIN_PASSWORD:
        await login_flow.process_password(message, deps, workflow)
        return
    if state == State.REPL_CHANNEL:
        await replacement_flow.process_channel(message, deps, workflow)
        return
    if state == State.PAIRS_INPUT:
        await pairs_flow.process_pairs_message(message, deps, workflow)
        return
    if state == State.PAIR_EDIT_VALUE:
        await pairs_flow.process_edit_value(message, deps, workflow)
        return

    # No text expected in this state: guide the user back to the menu.
    await send_main_menu(deps, message.chat.id, message.from_user.id, event=message)


@router.message()
async def fallback_non_text(message: Message, deps: Deps, workflow) -> None:
    """Photos, stickers, voice notes etc. Only text is accepted in input
    steps; everywhere else the main menu is shown."""
    if workflow.state in _STEP_HINTS:
        await message.answer(ui.text_only_hint())
        return
    await send_main_menu(deps, message.chat.id, message.from_user.id, event=message)
