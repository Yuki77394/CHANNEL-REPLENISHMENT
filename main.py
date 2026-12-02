"""SWAGGY REPLACE BOT - application entry point.

Runs the Aiogram 3 bot (Bot API polling) and all Telethon user clients in a
single asyncio event loop. On SIGTERM (Heroku dyno restart) polling stops
gracefully, background tasks are cancelled, clients disconnect and MongoDB
is closed; interrupted jobs are clearly marked on the next boot.
"""
from __future__ import annotations

import asyncio
import logging
import sys
from typing import Any

from aiogram import Bot, Dispatcher
from aiogram.types import BotCommand

from app.config import Config, ConfigError
from app.database.mongo import Database
from app.database.repositories import Repositories
from app.handlers import errors as errors_module
from app.handlers import login, logout, pairs, replacement, start, text_dispatch
from app.handlers import owner as owner_module
from app.handlers.common import Deps, UserGateMiddleware
from app.jobs.manager import JobManager
from app.monitoring.activity import SEND_TIMEOUT_SECONDS, ActivityLogger
from app.security.encryption import SessionCipher
from app.sessions.manager import SessionManager
from app.workflow.states import WorkflowManager

logger = logging.getLogger("swaggy")


def setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    # Telethon chatter is noisy and may include low-level context; keep it
    # at WARNING. Sensitive values are never logged anywhere in this app.
    logging.getLogger("telethon").setLevel(logging.WARNING)
    logging.getLogger("aiogram.event").setLevel(logging.WARNING)


async def start_health_server(port: int) -> asyncio.AbstractServer:
    """Tiny HTTP health endpoint for web-dyno deployments.

    Only started when the PORT environment variable exists (Heroku sets it
    for web dynos). Worker dynos do not need it.
    """

    async def _handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await asyncio.wait_for(reader.read(1024), timeout=2)
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nOK")
            await writer.drain()
        except Exception:
            pass
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass

    server = await asyncio.start_server(_handle, host="0.0.0.0", port=port)
    logger.info("Health server listening on port %d.", port)
    return server


async def _close_bot_session(bot: Any) -> None:
    """Close the Aiogram Bot's internal aiohttp ClientSession.

    Aiogram 3.x lazily creates an aiohttp ClientSession on the first Bot API
    call and does NOT close it when ``dispatcher.start_polling()`` stops.
    Leaving it open is exactly what produces the Heroku shutdown warnings
    ``ERROR asyncio: Unclosed client session`` and ``Unclosed connector``.

    This must run AFTER the activity logger flush and the job manager
    shutdown, because both deliver final messages through this same
    session. It is safe to call when no send is in flight, and a no-op if
    the bot never opened a session (e.g. a standby web dyno that never sent).
    Idempotent: a second call sees ``session.closed`` and returns.
    """
    session = getattr(bot, "session", None)
    if session is None:
        return
    try:
        if not session.closed:
            await session.close()
    except Exception as exc:  # pragma: no cover - defensive, never fatal
        logger.warning("Bot aiohttp session close failed: %s", type(exc).__name__)


async def _safe_cleanup(label: str, coro) -> None:
    """Run one shutdown step so a failure in it cannot skip later steps.

    Every cleanup target (jobs, logger, Telethon, aiohttp, MongoDB, health
    server) is independent: if one raises, the others must still close. The
    exception type name is logged (never the message, which could carry
    credentials) and execution continues.
    """
    try:
        await coro
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("Shutdown step '%s' failed: %s", label, type(exc).__name__)


async def main() -> int:
    setup_logging()
    try:
        config = Config.from_env()
    except ConfigError as exc:
        logger.error("Configuration error: %s", exc)
        return 1

    logger.info("Starting SWAGGY REPLACE BOT (db=%s).", config.DB_NAME)
    if config.OWNER_ID is None:
        logger.warning("OWNER_ID is not configured; owner-restricted commands are disabled.")
    if config.LOGGER_ID is None:
        logger.warning("LOGGER_ID is not configured; activity logging is disabled.")

    db = Database(config.MONGO_URI, config.DB_NAME)
    await db.connect()
    await db.setup_indexes()
    repos = Repositories(db)

    cipher = SessionCipher(config.SESSION_ENCRYPTION_KEY)
    workflows = WorkflowManager()
    sessions = SessionManager(config, repos, cipher)
    bot = Bot(config.BOT_TOKEN)
    # Activity logger for the LOGGER_ID group. Every call is best-effort:
    # logger failures never crash or delay the bot.
    activity = ActivityLogger(bot, config.LOGGER_ID)
    jobs = JobManager(config, repos, sessions, workflows, bot, activity=activity)
    deps = Deps(
        config=config,
        repos=repos,
        sessions=sessions,
        jobs=jobs,
        workflows=workflows,
        bot=bot,
        activity=activity,
    )

    dispatcher = Dispatcher()
    dispatcher["deps"] = deps

    # Per-user gate: private chats only, rate limiting, workflow isolation.
    dispatcher.message.outer_middleware(UserGateMiddleware(deps))
    dispatcher.callback_query.outer_middleware(UserGateMiddleware(deps))

    # Registration order matters: commands first (owner /stats included),
    # then callbacks, then the state-based text dispatch, then the fallback
    # and the error observer.
    dispatcher.include_router(start.router)
    dispatcher.include_router(owner_module.router)
    dispatcher.include_router(login.router)
    dispatcher.include_router(logout.router)
    dispatcher.include_router(replacement.router)
    dispatcher.include_router(pairs.router)
    dispatcher.include_router(text_dispatch.router)
    dispatcher.include_router(errors_module.router)

    # Process role: exactly ONE process polls Telegram updates. The worker
    # dyno polls; a web dyno (Procfile sets POLL_UPDATES=0) only serves the
    # health endpoint, so scaling both can never duplicate polling.
    polling = bool(config.POLL_UPDATES)
    if polling:
        # Mark jobs left behind by a previous dyno generation. This must run
        # ONLY in the polling process: a standby web dyno must never touch
        # live job records of the running worker.
        await jobs.recover_interrupted()

        try:
            await bot.delete_webhook(drop_pending_updates=False)
        except Exception as exc:
            logger.warning("delete_webhook failed: %s", type(exc).__name__)

        try:
            await bot.set_my_commands(
                [
                    BotCommand(command="start", description=ui_command("main menu")),
                    BotCommand(command="stats", description=ui_command("owner stats")),
                    BotCommand(command="cancel", description=ui_command("cancel current step")),
                    BotCommand(command="help", description=ui_command("help")),
                ]
            )
        except Exception as exc:
            logger.warning("set_my_commands failed: %s", type(exc).__name__)

    health_server = None
    if config.PORT:
        health_server = await start_health_server(config.PORT)

    exit_code = 0
    try:
        if polling:
            logger.info("SWAGGY REPLACE BOT is running. Press Ctrl+C to stop.")
            await activity.bot_started(
                "polling worker",
                protection_on=config.PROTECT_CUSTOM_EMOJI,
                owner_configured=config.OWNER_ID is not None,
            )
            # aiogram installs SIGINT/SIGTERM handlers and stops polling
            # gracefully, which is exactly what Heroku dyno restarts send.
            await dispatcher.start_polling(bot)
        else:
            logger.info(
                "Update polling disabled (POLL_UPDATES=0): standing by as web "
                "dyno. The worker process handles Telegram updates."
            )
            await activity.bot_started(
                "web standby",
                protection_on=config.PROTECT_CUSTOM_EMOJI,
                owner_configured=config.OWNER_ID is not None,
            )
            await standby_until_signal()
    except Exception:
        logger.exception("Fatal error in the bot loop.")
        exit_code = 1
    finally:
        # Centralized shutdown lifecycle. Each step is wrapped in
        # _safe_cleanup so ONE failure can never skip later resources.
        # Order (follows the spec; the activity logger must drain through
        # the bot before the bot's aiohttp session is closed):
        #   1. Stop accepting new jobs (jobs.shutdown gates new tasks).
        #   2. Flush the activity logger queue + stop its worker, so the
        #      final "bot stopping" event (queued just below) is delivered
        #      and no important log is silently dropped. This send goes
        #      THROUGH the bot, so it MUST happen before step 5.
        #   3. Disconnect every Telethon user client (no Telegram API calls
        #      after this; session strings stay encrypted in MongoDB).
        #   4. Close the health server (no new local connections).
        #   5. Close the bot's aiohttp ClientSession + connector (THE
        #      source of the "unclosed client session" Heroku warnings).
        #   6. Close MongoDB last (it stores the persisted sessions, so it
        #      must survive every step that reads or writes sessions).
        logger.info("Shutting down: stopping jobs, sessions and database.")
        await activity.bot_stopping()
        await _safe_cleanup("activity logger", activity.close(timeout=SEND_TIMEOUT_SECONDS))
        await _safe_cleanup("jobs", jobs.shutdown())
        await _safe_cleanup("telethon sessions", sessions.shutdown_all())
        if health_server is not None:
            await _safe_cleanup("health server", _close_health_server(health_server))
        await _safe_cleanup("bot aiohttp session", _close_bot_session(bot))
        await _safe_cleanup("mongodb", db.close())
        logger.info("Shutdown complete.")
    return exit_code


async def _close_health_server(server: asyncio.AbstractServer) -> None:
    """Idempotent close for the optional health endpoint."""
    try:
        server.close()
        await server.wait_closed()
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("Health server close failed: %s", type(exc).__name__)


async def standby_until_signal() -> None:
    """Web-dyno standby: do nothing until SIGTERM/SIGINT (dyno restart)."""
    import signal

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError):
            pass
    await stop.wait()


def ui_command(label: str) -> str:
    """Command descriptions use the same small-caps typography."""
    from app.ui.text import small_caps

    return small_caps(label)


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
