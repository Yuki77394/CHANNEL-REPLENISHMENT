"""Telethon session manager: one isolated client per bot user.

Design guarantees (project spec section 4/15/19):
- Every bot user owns a completely separate Telethon session; sessions are
  never shared and never leave the encrypted MongoDB record.
- Session strings are stored ENCRYPTED at rest (Fernet) and are never logged
  or sent to Telegram chats.
- Clients are created lazily and reconnected on demand, so the bot can
  restart (Heroku dyno) and users remain connected via MongoDB persistence.
- Duplicate simultaneous login attempts are prevented.
- Live clients are capped (LRU) so a large user base cannot exhaust memory.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Dict, Optional

from cryptography.fernet import InvalidToken
from telethon import TelegramClient, errors as te_errors, utils as te_utils
from telethon.sessions import StringSession

from app.config import Config
from app.database.repositories import Repositories
from app.security.encryption import SessionCipher
from app.utils.helpers import mask_phone

logger = logging.getLogger(__name__)

# Never log these values; kept as constants for grep-ability.
_SENSITIVE_ATTRS = ("phone_code_hash", "encrypted_session", "session_string")


class LoginRequiredError(Exception):
    """The user has no stored session."""


class SessionInvalidError(Exception):
    """The stored session cannot be used anymore (revoked / corrupted)."""


class DuplicateLoginError(Exception):
    """A login is already in progress for this user."""


class SessionManager:
    def __init__(self, config: Config, repos: Repositories, cipher: SessionCipher) -> None:
        self._config = config
        self._repos = repos
        self._cipher = cipher
        self._clients: Dict[int, TelegramClient] = {}
        self._login_clients: Dict[int, TelegramClient] = {}
        self._locks: Dict[int, asyncio.Lock] = {}
        # Fire-and-forget disconnects spawned by _trim_clients / finish_login
        # / _purge_session. We track them so shutdown_all() can AWAIT them
        # instead of leaving "Task was destroyed but it is pending" warnings
        # and potential unclosed connectors behind on Heroku shutdown.
        self._pending_disconnects: set = set()
        # Once shutdown has begun, no new clients may be created: the event
        # loop is tearing down and a new TelegramClient would leak an
        # aiohttp connector that nobody will ever close.
        self._shutting_down = False

    # ------------------------------------------------------------------
    # client plumbing
    # ------------------------------------------------------------------

    def _lock(self, user_id: int) -> asyncio.Lock:
        lock = self._locks.get(user_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[user_id] = lock
        return lock

    def _new_client(self, session: StringSession) -> TelegramClient:
        client = TelegramClient(
            session,
            self._config.API_ID,
            self._config.API_HASH,
            device_model="SWAGGY Replace Bot",
            app_version=self._config.APP_VERSION,
            system_version="Linux",
            # Small floods auto-sleep silently; larger ones raise FloodWaitError
            # and are handled explicitly with user-visible waiting.
            flood_sleep_threshold=5,
        )
        # Never let Telethon parse bot-side text: user data must be sent
        # verbatim, and post edits always use explicit formatting_entities.
        client.parse_mode = None
        return client

    def _trim_clients(self) -> None:
        """Disconnect the least recently inserted clients beyond the cap."""
        if self._shutting_down:
            return
        overflow = len(self._clients) - self._config.MAX_CONNECTED_CLIENTS
        for _ in range(max(0, overflow)):
            oldest_user_id = next(iter(self._clients), None)
            if oldest_user_id is None:
                break
            client = self._clients.pop(oldest_user_id)
            self._spawn_disconnect(client)

    def _spawn_disconnect(self, client: Optional[TelegramClient]) -> None:
        """Schedule a disconnect we do not need to wait for inline, but DO
        need to settle before shutdown completes. Tracked in
        _pending_disconnects so shutdown_all() can await them and so a
        done callback clears the reference (no leak)."""
        if client is None:
            return
        task = asyncio.ensure_future(self._safe_disconnect(client))
        self._pending_disconnects.add(task)
        task.add_done_callback(self._pending_disconnects.discard)

    @staticmethod
    async def _safe_disconnect(client: Optional[TelegramClient]) -> None:
        if client is None:
            return
        try:
            if client.is_connected():
                await client.disconnect()
        except Exception:  # pragma: no cover - defensive
            pass

    # ------------------------------------------------------------------
    # status helpers
    # ------------------------------------------------------------------

    async def is_connected(self, user_id: int) -> bool:
        doc = await self._repos.get_session(user_id)
        return doc is not None

    async def get_masked_phone(self, user_id: int) -> str:
        doc = await self._repos.get_session(user_id)
        if doc:
            return str(doc.get("masked_phone", ""))
        user = await self._repos.get_user(user_id)
        return str((user or {}).get("masked_phone", ""))

    # ------------------------------------------------------------------
    # work client (sessions used for channel operations)
    # ------------------------------------------------------------------

    async def get_client(self, user_id: int) -> TelegramClient:
        """Return a connected Telethon client for the user's own account.

        Raises LoginRequiredError / SessionInvalidError; the caller renders
        a clear message and never falls back to another user's client.
        """
        async with self._lock(user_id):
            if self._shutting_down:
                # Shutdown is in progress: never create a fresh client now,
                # it would leak an aiohttp connector nobody can close.
                raise SessionInvalidError("shutting down")
            client = self._clients.get(user_id)
            if client is not None and client.is_connected():
                return client

            doc = await self._repos.get_session(user_id)
            if doc is None:
                raise LoginRequiredError()

            try:
                session_string = self._cipher.decrypt(str(doc["encrypted_session"]))
            except InvalidToken:
                logger.error(
                    "Session decryption failed for user %s (wrong SESSION_ENCRYPTION_KEY?).",
                    user_id,
                )
                await self._purge_session(user_id)
                raise SessionInvalidError()

            client = self._new_client(StringSession(session_string))
            try:
                await client.connect()
                me = await client.get_me()
            except (te_errors.AuthKeyUnregisteredError, te_errors.AuthKeyDuplicatedError):
                await self._safe_disconnect(client)
                await self._purge_session(user_id)
                raise SessionInvalidError()
            except (ConnectionError, OSError, asyncio.TimeoutError) as exc:
                await self._safe_disconnect(client)
                raise SessionInvalidError(f"connection failed: {exc}") from exc

            if me is None:
                await self._safe_disconnect(client)
                await self._purge_session(user_id)
                raise SessionInvalidError()

            self._clients[user_id] = client
            self._trim_clients()
            return client

    async def _purge_session(self, user_id: int) -> None:
        await self._repos.delete_session(user_id)
        await self._repos.set_disconnected(user_id)
        self._clients.pop(user_id, None)
        self._login_clients.pop(user_id, None)

    # ------------------------------------------------------------------
    # login flow
    # ------------------------------------------------------------------

    async def start_login(self, user_id: int) -> TelegramClient:
        """Create a fresh client used to request the login code.

        Prevents duplicate simultaneous login attempts for the same user.
        """
        async with self._lock(user_id):
            if self._shutting_down:
                raise DuplicateLoginError()
            if user_id in self._login_clients:
                raise DuplicateLoginError()
            if await self.is_connected(user_id):
                raise DuplicateLoginError()
            client = self._new_client(StringSession())
            await client.connect()
            self._login_clients[user_id] = client
            return client

    def get_login_client(self, user_id: int) -> Optional[TelegramClient]:
        return self._login_clients.get(user_id)

    async def finish_login(self, user_id: int, phone: str, client: TelegramClient) -> str:
        """Persist the authenticated session (encrypted) and promote the
        live client. Returns the masked phone for display."""
        me = await client.get_me()
        if me is None:
            raise SessionInvalidError()
        session_string = client.session.save()  # type: ignore[union-attr]
        encrypted = self._cipher.encrypt(session_string)
        masked = mask_phone(phone or str(getattr(me, "phone", "") or ""))
        await self._repos.save_session(user_id, encrypted, masked, int(me.id))
        await self._repos.set_connected(user_id, masked, int(me.id))

        # Promote the login client into the work pool (same loop, already
        # authenticated), and clear pending login state everywhere.
        self._login_clients.pop(user_id, None)
        old = self._clients.get(user_id)
        if old is not None:
            self._spawn_disconnect(old)
        self._clients[user_id] = client
        self._trim_clients()
        await self._repos.delete_pending_login(user_id)
        logger.info("User %s connected account %s.", user_id, masked)
        return masked

    async def cancel_login(self, user_id: int) -> None:
        client = self._login_clients.pop(user_id, None)
        await self._safe_disconnect(client)
        await self._repos.delete_pending_login(user_id)

    # ------------------------------------------------------------------
    # logout
    # ------------------------------------------------------------------

    async def logout(self, user_id: int) -> None:
        """Revoke the Telegram authorization where possible, delete the
        encrypted session and clear every login artifact of THIS user only."""
        client = self._clients.pop(user_id, None) or self._login_clients.pop(user_id, None)
        doc = await self._repos.get_session(user_id)
        if client is None and doc is not None:
            # Try to build a client just to revoke the authorization.
            try:
                session_string = self._cipher.decrypt(str(doc["encrypted_session"]))
                client = self._new_client(StringSession(session_string))
                await asyncio.wait_for(client.connect(), timeout=15)
            except Exception:
                client = None

        if client is not None:
            try:
                # log_out() revokes the authorization on Telegram's side.
                await asyncio.wait_for(client.log_out(), timeout=20)
            except Exception as exc:
                logger.info("Revocation for user %s failed (still removing locally): %s",
                            user_id, type(exc).__name__)
            await self._safe_disconnect(client)

        await self._repos.delete_session(user_id)
        await self._repos.delete_pending_login(user_id)
        await self._repos.set_disconnected(user_id)
        logger.info("User %s disconnected their account.", user_id)

    # ------------------------------------------------------------------
    # shutdown
    # ------------------------------------------------------------------

    async def shutdown_all(self) -> None:
        """Idempotent, exception-isolated teardown of every Telethon client.

        Guarantees:
        - Calling it twice is safe (the _shutting_down flag + cleared dicts
          make the second call a cheap no-op).
        - A disconnect failure for ONE client never prevents the others
          from disconnecting (each is awaited in its own try/except).
        - Fire-and-forget disconnects spawned earlier by _trim_clients /
          finish_login / _purge_session are awaited here too, so no
          "Task was destroyed but it is pending" or unclosed-connector
          warnings survive into Heroku shutdown.
        - Encrypted session STRINGS in MongoDB are never touched: we only
          disconnect the live network clients. The next boot reconnects
          from the persisted, still-encrypted records.
        """
        self._shutting_down = True
        all_clients = list(self._clients.values()) + list(self._login_clients.values())
        for client in all_clients:
            try:
                await self._safe_disconnect(client)
            except Exception:  # pragma: no cover - defensive, _safe_disconnect already guards
                pass
        self._clients.clear()
        self._login_clients.clear()
        # Settle any background disconnects we spawned earlier.
        pending = list(self._pending_disconnects)
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        self._pending_disconnects.clear()
        logger.info("All Telethon clients disconnected.")


def channel_display(entity: object) -> str:
    """Canonical display id for a resolved peer (e.g. -100123456789)."""
    try:
        return str(te_utils.get_peer_id(entity))  # type: ignore[arg-type]
    except Exception:
        return str(getattr(entity, "id", "?"))
