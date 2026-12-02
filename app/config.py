"""Configuration module for SWAGGY REPLACE BOT.

All configuration comes from environment variables (Heroku Config Vars in
production, a local .env file for development). No credentials are ever
hardcoded in this project.
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Optional

logger = logging.getLogger("swaggy.config")


class ConfigError(Exception):
    """Raised when required configuration is missing or invalid."""


def _load_dotenv_if_present() -> None:
    """Load a local .env file when present (development convenience only).

    Heroku deployments rely on Config Vars, which are always present in the
    real environment, so this never overrides them.
    """
    try:
        from dotenv import load_dotenv

        load_dotenv()
    except ImportError:
        pass


def _require(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise ConfigError(
            f"Missing required environment variable: {name}. "
            f"Set it via Heroku Config Vars (heroku config:set {name}=...) "
            f"or a local .env file."
        )
    return value


def _optional_id(name: str) -> Optional[int]:
    """Parse an optional Telegram id (OWNER_ID / LOGGER_ID).

    Behaviour is deliberately FAIL-CLOSED and never crashes the bot:
    - unset / empty  -> None (the related feature stays disabled);
    - not an integer -> None plus a loud warning so the operator notices
      (an invalid OWNER_ID can never grant or leak owner access).
    LOGGER_GROUP ids may be negative (Telegram supergroups/channels).
    """
    raw = os.environ.get(name, "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        logger.warning(
            "%s is set but is not a valid integer; the related feature is "
            "DISABLED. Set it via Heroku Config Vars, e.g. "
            "heroku config:set %s=123456789",
            name,
            name,
        )
        return None


def _optional_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    return raw not in ("0", "false", "no", "off")


@dataclass(frozen=True)
class Config:
    """Immutable application configuration."""

    # Required credentials
    BOT_TOKEN: str
    API_ID: int
    API_HASH: str
    MONGO_URI: str
    SESSION_ENCRYPTION_KEY: str

    # Optional Telegram ids (Heroku Config Vars OWNER_ID / LOGGER_ID).
    # None = not configured: the related feature stays disabled. OWNER_ID is
    # checked with a fail-closed gate (see app.security.owner); LOGGER_ID is
    # the Telegram chat that receives activity logs (see
    # app.monitoring.activity). Ids are never hardcoded anywhere.
    OWNER_ID: Optional[int] = None
    LOGGER_ID: Optional[int] = None

    # Optional
    DB_NAME: str = "swaggy_replace_bot"
    PORT: int = 0
    APP_VERSION: str = "1.0.0"

    # Heroku process control: only ONE polling process may exist. The
    # worker dyno polls updates (POLL_UPDATES defaults to true); the web
    # dyno Procfile command sets POLL_UPDATES=0 and only serves the health
    # endpoint, so scaling both processes can never duplicate polling.
    POLL_UPDATES: bool = True

    # Login / pending state
    PENDING_LOGIN_TTL_SECONDS: int = 600          # pending logins expire after 10 minutes

    # Replacement pairs limits
    MAX_PAIRS_PER_MESSAGE: int = 50
    MAX_TOTAL_PAIRS: int = 100
    MAX_PAIR_VALUE_LENGTH: int = 512
    MAX_PAIRS_REVIEW_DISPLAY: int = 15            # pairs shown in the review screen

    # Scan engine
    SCAN_WAIT_TIME: float = 0.35                  # pause between scan request batches
    SCAN_PROGRESS_EVERY: int = 25                 # scan progress tick granularity (posts)
    MAX_SCAN_MESSAGES: int = 0                    # 0 = unlimited
    MAX_DIALOG_SCAN: int = 2000                   # dialogs searched when resolving an ID

    # Replace engine
    EDIT_BATCH_SIZE: int = 50
    EDIT_DELAY_SECONDS: float = 0.55              # delay between post edits
    EDIT_RETRIES: int = 3                         # retries for transient network errors
    RETRY_BACKOFF_BASE: float = 2.0               # exponential backoff base (seconds)
    MAX_CONSECUTIVE_FLOODWAITS: int = 12          # give up a single message after this many

    # Premium emoji protection: replacement matches that overlap a Telegram
    # Premium custom emoji entity are skipped so the emoji keeps its exact
    # document_id and text. ON by default; switch OFF only via the env var
    # PROTECT_CUSTOM_EMOJI (a future UI setting can reuse the same flag).
    PROTECT_CUSTOM_EMOJI: bool = True

    # Jobs
    PROGRESS_MIN_INTERVAL: float = 3.0            # minimum seconds between progress edits
    GLOBAL_JOB_LIMIT: int = 3                     # concurrent jobs across all users
    FAILED_LOG_CAP: int = 200                     # failed posts stored per job
    FAILED_VIEW_LIMIT: int = 25                   # failed posts shown in one message
    PREVIEW_SAMPLES: int = 3                      # sample posts in the preview screen
    JOB_START_COOLDOWN_SECONDS: int = 15          # anti-spam between job starts

    # UI / rate limiting
    CALLBACK_COOLDOWN_SECONDS: float = 0.4        # per-user update rate limit
    MAX_CONNECTED_CLIENTS: int = 80               # LRU cap on live Telethon clients

    @classmethod
    def from_env(cls) -> "Config":
        _load_dotenv_if_present()
        api_id_raw = _require("API_ID")
        try:
            api_id = int(api_id_raw)
        except ValueError as exc:
            raise ConfigError("API_ID must be an integer (see my.telegram.org).") from exc

        port_raw = os.environ.get("PORT", "0").strip() or "0"
        try:
            port = int(port_raw)
        except ValueError:
            port = 0

        # Premium emoji protection defaults to ON; an explicit falsy env
        # value is required to disable it.
        protect_custom_emoji = _optional_bool("PROTECT_CUSTOM_EMOJI", True)
        poll_updates = _optional_bool("POLL_UPDATES", True)

        return cls(
            BOT_TOKEN=_require("BOT_TOKEN"),
            API_ID=api_id,
            API_HASH=_require("API_HASH"),
            MONGO_URI=_require("MONGO_URI"),
            SESSION_ENCRYPTION_KEY=_require("SESSION_ENCRYPTION_KEY"),
            OWNER_ID=_optional_id("OWNER_ID"),
            LOGGER_ID=_optional_id("LOGGER_ID"),
            DB_NAME=os.environ.get("DB_NAME", "").strip() or "swaggy_replace_bot",
            PORT=port,
            PROTECT_CUSTOM_EMOJI=protect_custom_emoji,
            POLL_UPDATES=poll_updates,
        )
