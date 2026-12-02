"""Structured login diagnostics.

Emits a small, fixed set of named events so Heroku logs make the OTP
request lifecycle traceable end-to-end:

    LOGIN_REQUEST_STARTED
    TELETHON_CLIENT_INITIALIZED
    TELEGRAM_CONNECTION_SUCCESS
    OTP_REQUEST_STARTED
    OTP_REQUEST_SUCCESS
    OTP_REQUEST_FAILED
    DELIVERY_TYPE_RECEIVED
    PHONE_CODE_HASH_RECEIVED
    OTP_VERIFICATION_STARTED
    OTP_VERIFICATION_SUCCESS
    OTP_VERIFICATION_FAILED
    LOGIN_RESEND_STARTED

Privacy contract (hard rules, enforced by construction):
- NEVER logs the OTP code, the 2FA password, the phone_code_hash, the
  raw phone number, API_HASH, BOT_TOKEN or the session string.
- ONLY the following data is logged: the event name, the user id, the
  Telegram exception TYPE NAME (not message), a RPC error name if the
  library provides one (``.message`` on Telethon RPC errors is a short
  code such as ``PHONE_NUMBER_INVALID``, never a credential), a
  retry-after integer, the SentCode delivery CLASS name
  (``SentCodeTypeApp`` / ``SentCodeTypeSms`` ...), and the login stage.
- Telethon RPC error messages are *short snake_case API codes*
  (e.g. ``PHONE_CODE_INVALID``); they are NOT user-controlled fragments
  and contain no credentials, so they are safe to log. Other exception
  messages may echo user input, so for non-RPC exceptions we log only
  ``type(exc).__name__``.
"""
from __future__ import annotations

import logging
from typing import Any, Optional

logger = logging.getLogger("swaggy.login")

# The stage name that travels with every event, so a single Heroku log
# line is enough to reconstruct where the login is.
_STAGE_PHONE = "phone"
_STAGE_OTP = "otp"
_STAGE_PASSWORD = "password"
_STAGE_RESEND = "resend"


def _is_rpc_error(exc: BaseException) -> bool:
    """True for Telethon RPC errors whose ``.message`` is a short API code
    (safe to log) rather than free-form text."""
    # Telethon errors.RPCError subclasses set ``message`` to the API error
    # name (e.g. PHONE_NUMBER_INVALID, FLOOD_WAIT_X). Other exceptions
    # (ValueError, ConnectionError ...) carry free-form text that may echo
    # user input, so we never log their message.
    from telethon import errors as te_errors
    return isinstance(exc, te_errors.RPCError)


def _safe_rpc_name(exc: BaseException) -> Optional[str]:
    """Return the safe RPC error code for Telethon RPC errors, else None."""
    if _is_rpc_error(exc):
        # RPCError.message is the API error name (no credentials). For
        # FloodWaitError the message is FLOOD_WAIT_X; we still want the
        # clean type name for grep.
        msg = getattr(exc, "message", None)
        if isinstance(msg, str) and msg and msg.isupper():
            return msg
        return type(exc).__name__
    return None


def started(user_id: int, stage: str) -> None:
    logger.info("LOGIN_REQUEST_STARTED user=%s stage=%s", user_id, stage)


def client_initialized(user_id: int) -> None:
    logger.info("TELETHON_CLIENT_INITIALIZED user=%s", user_id)


def connection_success(user_id: int) -> None:
    logger.info("TELEGRAM_CONNECTION_SUCCESS user=%s", user_id)


def otp_request_started(user_id: int) -> None:
    logger.info("OTP_REQUEST_STARTED user=%s", user_id)


def otp_request_success(user_id: int, delivery: str, code_length: Optional[int]) -> None:
    logger.info(
        "OTP_REQUEST_SUCCESS user=%s delivery=%s length=%s",
        user_id, delivery, code_length if code_length is not None else "-",
    )


def delivery_type_received(user_id: int, delivery: str) -> None:
    logger.info("DELIVERY_TYPE_RECEIVED user=%s delivery=%s", user_id, delivery)


def phone_code_hash_received(user_id: int) -> None:
    # Only logs that a hash exists; the hash value itself is NEVER logged.
    logger.info("PHONE_CODE_HASH_RECEIVED user=%s", user_id)


def otp_request_failed(user_id: int, exc: BaseException, stage: str) -> None:
    rpc = _safe_rpc_name(exc)
    retry_after = getattr(exc, "seconds", None)
    logger.warning(
        "OTP_REQUEST_FAILED user=%s stage=%s exc_type=%s rpc=%s retry_after=%s",
        user_id, stage, type(exc).__name__, rpc or "-", retry_after,
    )


def verification_started(user_id: int) -> None:
    logger.info("OTP_VERIFICATION_STARTED user=%s", user_id)


def verification_success(user_id: int) -> None:
    logger.info("OTP_VERIFICATION_SUCCESS user=%s", user_id)


def verification_failed(user_id: int, exc: BaseException) -> None:
    rpc = _safe_rpc_name(exc)
    retry_after = getattr(exc, "seconds", None)
    logger.warning(
        "OTP_VERIFICATION_FAILED user=%s exc_type=%s rpc=%s retry_after=%s",
        user_id, type(exc).__name__, rpc or "-", retry_after,
    )


def resend_started(user_id: int) -> None:
    logger.info("LOGIN_RESEND_STARTED user=%s", user_id)


def classify_delivery(sent: Any) -> tuple:
    """Map a Telethon ``SentCode`` to ``(delivery_label, code_length)``.

    ``delivery_label`` is a short, stable, lowercase token the UI and the
    logs both use: ``app``, ``sms``, ``call``, ``flash_call``,
    ``missed_call``, ``fragment``, ``email``, ``email_setup``,
    ``firebase_sms``, ``sms_phrase``, ``sms_word``. ``code_length`` is the
    expected code digit count when Telegram provides it.
    """
    code_type = getattr(sent, "type", None)
    cls_name = type(code_type).__name__ if code_type is not None else ""
    length = getattr(code_type, "length", None)
    mapping = {
        "SentCodeTypeApp": "app",
        "SentCodeTypeSms": "sms",
        "SentCodeTypeCall": "call",
        "SentCodeTypeFlashCall": "flash_call",
        "SentCodeTypeMissedCall": "missed_call",
        "SentCodeTypeFragmentSms": "fragment",
        "SentCodeTypeEmailCode": "email",
        "SentCodeTypeSetUpEmailRequired": "email_setup",
        "SentCodeTypeFirebaseSms": "firebase_sms",
        "SentCodeTypeSmsPhrase": "sms_phrase",
        "SentCodeTypeSmsWord": "sms_word",
    }
    label = mapping.get(cls_name, cls_name.lower() or "unknown")
    return label, length
