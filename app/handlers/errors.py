"""Global error handler: logs safely, keeps the user informed.

Credentials, OTP codes and 2FA passwords never appear in logs: handlers
never log their values, and this handler only logs exception types and
tracebacks of framework/internal errors.
"""
from __future__ import annotations

import logging

from aiogram import Router
from aiogram.types import CallbackQuery

from app.handlers.common import Deps, safe_answer
from app.ui import keyboards as kb
from app.ui import text as ui

logger = logging.getLogger(__name__)

router = Router(name="errors")


@router.error()
async def on_error(event, deps: Deps) -> bool:
    """Log the exception (type-level only for user input paths) and show a
    safe generic message. Returning True marks the exception as handled.

    `event` is an aiogram ErrorEvent wrapping the original Update.
    """
    exception = getattr(event, "exception", None)
    logger.error("Unhandled error: %s", type(exception).__name__, exc_info=exception)

    # Important errors go to the LOGGER_ID group: type name only, never the
    # exception text (it can embed user-controlled fragments).
    try:
        await deps.activity.error("unhandled handler error", exception)
    except Exception:
        pass

    update = getattr(event, "update", None)
    inner = getattr(update, "event", None) if update is not None else None
    try:
        if isinstance(inner, CallbackQuery):
            await safe_answer(inner, ui.generic_error(), alert=True)
        elif inner is not None and getattr(inner, "chat", None) is not None:
            await deps.bot.send_message(
                inner.chat.id, ui.generic_error(), reply_markup=kb.back_only_kb()
            )
    except Exception:
        pass
    return True
