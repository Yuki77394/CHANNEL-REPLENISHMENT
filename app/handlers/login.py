"""Individual Telegram account login flow (phone -> OTP -> 2FA).

Security rules implemented here:
- OTP codes and 2FA passwords are used immediately and never stored,
  never logged, and their chat messages are deleted best-effort.
- Pending login states expire (Mongo TTL + application check).
- Duplicate simultaneous logins for the same user are rejected.
- Every failure path cleans up the temporary Telethon client.

Restart recovery (dyno restarts wipe all in-memory Telethon state):
- An OTP-stage pending login CAN be resumed: the stored phone and
  phone_code_hash are replayed through client.sign_in() on a freshly
  created unauthenticated client (Telegram binds the code to the phone
  number via the hash, not to the auth key that requested it).
- A 2FA-password-stage pending login CANNOT be resumed after a restart:
  the password check belongs to the auth session that consumed the code.
  The stale pending record is cleared immediately and the user can start
  a fresh login - they are never left stuck on "login in progress".
"""
from __future__ import annotations

import logging

from aiogram import Router, F
from aiogram.types import CallbackQuery, Message
from telethon import errors as te_errors

from app.handlers.common import (
    Deps,
    edit_or_send,
    safe_answer,
    try_delete_user_message,
)
from app.ui import keyboards as kb
from app.ui import text as ui
from app.utils.helpers import is_valid_phone, normalize_phone, mask_phone
from app.workflow.states import State

logger = logging.getLogger(__name__)

router = Router(name="login")


async def _cleanup_failed_login(deps: Deps, user_id: int) -> None:
    await deps.sessions.cancel_login(user_id)
    await deps.repos.delete_pending_login(user_id)
    deps.workflows.reset(user_id, State.IDLE)


@router.callback_query(F.data == kb.CB_LOGIN_START)
async def cb_login_start(callback: CallbackQuery, deps: Deps, workflow) -> None:
    user_id = callback.from_user.id
    if await deps.sessions.is_connected(user_id):
        masked = await deps.sessions.get_masked_phone(user_id)
        await safe_answer(callback)
        await edit_or_send(callback, deps, callback.message.chat.id,
                           ui.login_already_connected(masked),
                           kb.main_menu(connected=True))
        return

    pending = await deps.repos.get_pending_login(user_id)
    if pending is not None:
        resumed = await _resume_pending_login(callback, deps, user_id, pending)
        if resumed:
            return
        # The pending state cannot be resumed (expired step / restart at the
        # 2FA stage / Telegram refused a fresh client): it has been cleared.
        # Fall through to a fresh phone prompt so the user is never stuck.

    await safe_answer(callback)
    deps.workflows.set_state(user_id, State.LOGIN_PHONE)
    await edit_or_send(callback, deps, callback.message.chat.id,
                       ui.login_phone_prompt(), kb.cancel_login_kb())


async def _resume_pending_login(
    callback: CallbackQuery, deps: Deps, user_id: int, pending: dict
) -> bool:
    """Continue an existing pending login at the exact step it stopped.

    Returns True when the login was resumed and the correct prompt shown;
    returns False after clearing an unusable pending state (the caller then
    starts a fresh login). A restart wipes Telethon's in-memory state, so
    resume decisions must never assume a live client exists.
    """
    step = str(pending.get("step", "otp"))
    live = deps.sessions.get_login_client(user_id) is not None

    if step == "otp":
        if not live:
            # Restart recovery: recreate an unauthenticated client. The code
            # itself is NOT re-sent; the stored phone_code_hash stays valid.
            try:
                await deps.sessions.start_login(user_id)
            except Exception:
                logger.info(
                    "Could not recreate the login client for user %s; clearing pending login.",
                    user_id,
                )
                await _cleanup_failed_login(deps, user_id)
                await safe_answer(callback, ui.login_state_expired())
                return False
        deps.workflows.set_state(
            user_id,
            State.LOGIN_OTP,
            phone=str(pending["phone"]),
            phone_code_hash=str(pending["phone_code_hash"]),
        )
        await safe_answer(callback)
        await edit_or_send(callback, deps, callback.message.chat.id,
                           ui.login_otp_prompt(mask_phone(str(pending["phone"]))),
                           kb.cancel_login_kb())
        return True

    # step == "password"
    if live:
        # Same-process login that reached the 2FA stage: fully resumable.
        deps.workflows.set_state(user_id, State.LOGIN_PASSWORD,
                                 phone=str(pending["phone"]))
        await safe_answer(callback)
        await edit_or_send(callback, deps, callback.message.chat.id,
                           ui.login_password_prompt(), kb.cancel_login_kb())
        return True

    # 2FA after a restart: the password check is bound to the auth session
    # that consumed the OTP code; a fresh client cannot replay it. Clear the
    # stale record and let the user start over immediately.
    await _cleanup_failed_login(deps, user_id)
    await safe_answer(callback, ui.login_state_expired())
    return False


@router.callback_query(F.data == kb.CB_LOGIN_CANCEL)
async def cb_login_cancel(callback: CallbackQuery, deps: Deps, workflow) -> None:
    user_id = callback.from_user.id
    await _cleanup_failed_login(deps, user_id)
    await safe_answer(callback, ui.login_canceled())
    from app.handlers.common import send_main_menu

    await send_main_menu(deps, callback.message.chat.id, user_id, event=callback)


async def process_phone(message: Message, deps: Deps, workflow) -> None:
    user_id = message.from_user.id
    raw = (message.text or "").strip()
    await try_delete_user_message(deps, message.chat.id, message.message_id)

    if not is_valid_phone(raw):
        await message.answer(ui.invalid_phone(), reply_markup=kb.cancel_login_kb())
        return

    phone = normalize_phone(raw)
    if await deps.sessions.is_connected(user_id):
        deps.workflows.reset(user_id, State.IDLE)
        await message.answer(ui.login_already_connected(mask_phone(phone)),
                             reply_markup=kb.main_menu(connected=True))
        return

    pending = await deps.repos.get_pending_login(user_id)
    if pending is not None:
        if deps.sessions.get_login_client(user_id) is not None:
            # A live login really is in progress in this process. The user
            # can continue it or cancel it below - never a dead end.
            await message.answer(ui.login_in_progress(), reply_markup=kb.cancel_login_kb())
            return
        # Stale pending record from an earlier run with no live client:
        # unusable, so clear it and proceed with the new login right away.
        logger.info(
            "Clearing stale pending login for user %s (no live login client).", user_id
        )
        await deps.sessions.cancel_login(user_id)
        await deps.repos.delete_pending_login(user_id)

    try:
        client = await deps.sessions.start_login(user_id)
    except Exception:
        deps.workflows.set_state(user_id, State.LOGIN_PHONE)
        await message.answer(ui.generic_error(), reply_markup=kb.cancel_login_kb())
        return

    try:
        sent = await client.send_code_request(phone)
        phone_code_hash = sent.phone_code_hash or ""
        if not phone_code_hash:
            raise RuntimeError("Telegram did not return a phone_code_hash")
    except te_errors.FloodWaitError as exc:
        await _cleanup_failed_login(deps, user_id)
        deps.workflows.set_state(user_id, State.LOGIN_PHONE)
        await deps.activity.login_failed(user_id, "floodwait")
        await message.answer(ui.login_floodwait(exc.seconds), reply_markup=kb.cancel_login_kb())
        return
    except te_errors.PhoneNumberInvalidError:
        await _cleanup_failed_login(deps, user_id)
        deps.workflows.set_state(user_id, State.LOGIN_PHONE)
        await deps.activity.login_failed(user_id, "invalid phone")
        await message.answer(ui.invalid_phone(), reply_markup=kb.cancel_login_kb())
        return
    except te_errors.PhoneNumberBannedError:
        await _cleanup_failed_login(deps, user_id)
        deps.workflows.set_state(user_id, State.LOGIN_PHONE)
        await deps.activity.login_failed(user_id, "phone rejected")
        await message.answer(ui.phone_not_found(), reply_markup=kb.cancel_login_kb())
        return
    except te_errors.PhoneNumberUnoccupiedError:
        await _cleanup_failed_login(deps, user_id)
        deps.workflows.set_state(user_id, State.LOGIN_PHONE)
        await deps.activity.login_failed(user_id, "phone rejected")
        await message.answer(ui.phone_not_found(), reply_markup=kb.cancel_login_kb())
        return
    except Exception:
        logger.exception("send_code_request failed for user %s.", user_id)
        await _cleanup_failed_login(deps, user_id)
        deps.workflows.set_state(user_id, State.LOGIN_PHONE)
        await deps.activity.login_failed(user_id, "error")
        await message.answer(ui.generic_error(), reply_markup=kb.cancel_login_kb())
        return

    await deps.repos.save_pending_login(
        user_id, phone, phone_code_hash, "otp", deps.config.PENDING_LOGIN_TTL_SECONDS
    )
    deps.workflows.set_state(user_id, State.LOGIN_OTP, phone=phone,
                             phone_code_hash=phone_code_hash)
    # Activity log: masked phone only - the raw number, the OTP and the
    # phone_code_hash are never forwarded anywhere.
    await deps.activity.login_started(user_id, mask_phone(phone))
    await message.answer(ui.login_otp_prompt(mask_phone(phone)),
                         reply_markup=kb.cancel_login_kb())


async def process_otp(message: Message, deps: Deps, workflow) -> None:
    user_id = message.from_user.id
    raw_code = (message.text or "").strip().replace(" ", "").replace("-", "")
    await try_delete_user_message(deps, message.chat.id, message.message_id)

    phone = str(workflow.get("phone", ""))
    client = deps.sessions.get_login_client(user_id)

    if client is None:
        # Process restart: recover from the stored pending login if fresh.
        pending = await deps.repos.get_pending_login(user_id)
        if pending is None:
            deps.workflows.reset(user_id, State.IDLE)
            await message.answer(ui.login_state_expired(), reply_markup=kb.main_menu(connected=False))
            return
        try:
            client = await deps.sessions.start_login(user_id)
        except Exception:
            deps.workflows.reset(user_id, State.IDLE)
            await message.answer(ui.login_state_expired(), reply_markup=kb.main_menu(connected=False))
            return
        phone = pending["phone"]
        workflow.set("phone", phone)
        workflow.set("phone_code_hash", pending["phone_code_hash"])

    phone_code_hash = str(workflow.get("phone_code_hash", ""))
    if not phone_code_hash:
        pending = await deps.repos.get_pending_login(user_id)
        if pending is not None:
            phone_code_hash = pending["phone_code_hash"]
            workflow.set("phone_code_hash", phone_code_hash)

    try:
        await client.sign_in(phone=phone, code=raw_code, phone_code_hash=phone_code_hash)
    except te_errors.SessionPasswordNeededError:
        await deps.repos.update_pending_login_step(user_id, "password")
        deps.workflows.set_state(user_id, State.LOGIN_PASSWORD)
        await message.answer(ui.login_password_prompt(), reply_markup=kb.cancel_login_kb())
        return
    except te_errors.PhoneCodeInvalidError:
        await message.answer(ui.invalid_otp(), reply_markup=kb.cancel_login_kb())
        return
    except te_errors.PhoneCodeExpiredError:
        await _cleanup_failed_login(deps, user_id)
        await deps.activity.login_failed(user_id, "code expired")
        await message.answer(ui.expired_otp(), reply_markup=kb.main_menu(connected=False))
        return
    except te_errors.FloodWaitError as exc:
        await _cleanup_failed_login(deps, user_id)
        await deps.activity.login_failed(user_id, "floodwait")
        await message.answer(ui.login_floodwait(exc.seconds), reply_markup=kb.main_menu(connected=False))
        return
    except Exception:
        logger.exception("sign_in failed for user %s (never logging the code).", user_id)
        await deps.activity.login_failed(user_id, "error")
        await message.answer(ui.invalid_otp(), reply_markup=kb.cancel_login_kb())
        return

    await _complete_login(message, deps, user_id, phone)


async def process_password(message: Message, deps: Deps, workflow) -> None:
    user_id = message.from_user.id
    password = message.text or ""
    await try_delete_user_message(deps, message.chat.id, message.message_id)

    client = deps.sessions.get_login_client(user_id)
    if client is None:
        # 2FA continuation cannot be recovered after a restart; the pending
        # check must be redone with a fresh code.
        await _cleanup_failed_login(deps, user_id)
        await message.answer(ui.login_state_expired(), reply_markup=kb.main_menu(connected=False))
        return

    try:
        # Password is used in-memory only; it is never stored or logged.
        await client.sign_in(password=password)
    except te_errors.PasswordHashInvalidError:
        await deps.activity.login_failed(user_id, "2fa rejected")
        await message.answer(ui.invalid_password(), reply_markup=kb.cancel_login_kb())
        return
    except te_errors.FloodWaitError as exc:
        await _cleanup_failed_login(deps, user_id)
        await deps.activity.login_failed(user_id, "floodwait")
        await message.answer(ui.login_floodwait(exc.seconds), reply_markup=kb.main_menu(connected=False))
        return
    except Exception:
        logger.exception("2FA sign_in failed for user %s (never logging the password).", user_id)
        await deps.activity.login_failed(user_id, "error")
        await message.answer(ui.invalid_password(), reply_markup=kb.cancel_login_kb())
        return

    phone = str(workflow.get("phone", ""))
    await _complete_login(message, deps, user_id, phone)


async def _complete_login(message: Message, deps: Deps, user_id: int, phone: str) -> None:
    client = deps.sessions.get_login_client(user_id)
    if client is None:
        await message.answer(ui.login_state_expired(), reply_markup=kb.main_menu(connected=False))
        return
    try:
        masked = await deps.sessions.finish_login(user_id, phone, client)
    except Exception:
        logger.exception("Saving the session failed for user %s.", user_id)
        await _cleanup_failed_login(deps, user_id)
        await deps.activity.login_failed(user_id, "save failed")
        await message.answer(ui.generic_error(), reply_markup=kb.main_menu(connected=False))
        return

    deps.workflows.reset(user_id, State.IDLE)
    # Activity log: masked phone only. Session strings, OTPs and passwords
    # never reach the logger (they never even reach this function).
    await deps.activity.login_success(user_id, masked)
    await message.answer(ui.account_connected(masked), reply_markup=kb.main_menu(connected=True))
