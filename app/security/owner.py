"""Owner authorization: a reusable OWNER_ID gate.

OWNER_ID comes from the environment (Config.OWNER_ID). The check is
FAIL-CLOSED in every direction:

- No OWNER_ID configured -> nobody is the owner; owner-restricted
  functionality answers with a clear "not configured" message.
- An invalid OWNER_ID is turned into None by the config loader (with a
  loud warning), so it can never grant access to an unintended id.
- The id is never hardcoded; changing ownership is a pure Config Var
  change (heroku config:set OWNER_ID=... + restart).

The gate is reusable: any current or future owner-restricted handler
calls `guard_owner` once and receives either True (proceed) or False
(the user has already been shown the access-denied message).
"""
from __future__ import annotations

from typing import Any, Optional

from app.config import Config
from app.ui import text as ui


def is_owner(config: Config, user_id: Optional[int]) -> bool:
    """True only when OWNER_ID is configured and matches exactly."""
    if user_id is None:
        return False
    owner_id = getattr(config, "OWNER_ID", None)
    if owner_id is None:
        return False
    try:
        return int(user_id) == int(owner_id)
    except (TypeError, ValueError):
        return False


async def guard_owner(event: Any, deps: Any) -> bool:
    """Reusable owner authorization gate for handlers.

    Returns True when the update comes from the configured owner. For an
    unauthorized user a clear access-denied message is rendered (message
    or button screen, whichever fits the update type) and False is
    returned so the handler can stop immediately.
    """
    user = getattr(event, "from_user", None)
    user_id = getattr(user, "id", None)

    if is_owner(deps.config, user_id):
        return True

    if deps.config.OWNER_ID is None:
        text = ui.owner_not_configured()
    else:
        text = ui.owner_denied()

    chat_id = _chat_id_of(event)
    if chat_id is not None:
        from app.handlers.common import edit_or_send

        await edit_or_send(event, deps, chat_id, text, None)
    else:
        from app.handlers.common import safe_answer

        await safe_answer(event, ui.owner_denied(), alert=True)
    return False


def _chat_id_of(event: Any) -> Optional[int]:
    """Private-chat id of a Message or CallbackQuery, when reachable."""
    chat = getattr(getattr(event, "chat", None), "id", None)
    if chat is not None:
        return chat
    message = getattr(event, "message", None)
    return getattr(getattr(message, "chat", None), "id", None)
