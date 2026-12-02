"""Owner-restricted command: /stats.

The single owner-restricted surface of the bot. It reuses the generic
OWNER_ID gate (app.security.owner.guard_owner): unauthorized users get a
clear small-caps access-denied message and never see any data. No admin
panel, no other owner commands - this is deliberately minimal.
"""
from __future__ import annotations

import logging

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message

from app.handlers.common import Deps, edit_or_send
from app.security.owner import guard_owner
from app.ui import text as ui

logger = logging.getLogger(__name__)

router = Router(name="owner")


@router.message(Command("stats"))
async def cmd_stats(message: Message, deps: Deps) -> None:
    """Owner-only activity overview (aggregate counters only)."""
    if not await guard_owner(message, deps):
        return

    try:
        stats = await deps.repos.stats()
    except Exception:
        logger.exception("stats query failed.")
        stats = {}
    stats["protection"] = "on" if deps.config.PROTECT_CUSTOM_EMOJI else "off"
    await edit_or_send(message, deps, message.chat.id, ui.owner_stats(stats), None)
