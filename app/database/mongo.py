"""Async MongoDB connection manager (MongoDB Atlas via motor/pymongo)."""
from __future__ import annotations

import asyncio
import logging
from datetime import timezone
from typing import Optional

from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorDatabase

logger = logging.getLogger(__name__)


class Database:
    """Owns the single AsyncIOMotorClient and exposes the collections."""

    def __init__(self, uri: str, db_name: str) -> None:
        self._uri = uri
        self._db_name = db_name
        self._client: Optional[AsyncIOMotorClient] = None
        self._db: Optional[AsyncIOMotorDatabase] = None

    @property
    def db(self) -> AsyncIOMotorDatabase:
        if self._db is None:
            raise RuntimeError("Database.connect() must be awaited first.")
        return self._db

    @property
    def users(self):
        return self.db["users"]

    @property
    def sessions(self):
        return self.db["telegram_sessions"]

    @property
    def pending_logins(self):
        return self.db["pending_logins"]

    @property
    def jobs(self):
        return self.db["replacement_jobs"]

    @property
    def history(self):
        return self.db["replacement_history"]

    async def connect(self, *, retries: int = 3, timeout_ms: int = 10000) -> None:
        """Connect with a ping retry loop so a slow Atlas cold start does not
        crash the dyno immediately."""
        from pymongo.errors import PyMongoError

        last_error: Optional[Exception] = None
        for attempt in range(1, retries + 1):
            try:
                self._client = AsyncIOMotorClient(
                    self._uri,
                    serverSelectionTimeoutMS=timeout_ms,
                    appname="SWAGGYReplaceBot",
                    # Return all stored datetimes as timezone-aware UTC. Without
                    # this, motor/pymongo strips tzinfo on read, producing naive
                    # datetimes that crash on subtraction against our aware
                    # utcnow() (jobs/manager._precheck: "can't subtract
                    # offset-naive and offset-aware datetimes"). Legacy naive
                    # documents written before this flag are additionally coerced
                    # by app.utils.helpers.to_utc_aware at every consumption site.
                    tz_aware=True,
                    tzinfo=timezone.utc,
                )
                await self._client.admin.command("ping")
                self._db = self._client[self._db_name]
                logger.info("MongoDB connected (db=%s).", self._db_name)
                return
            except PyMongoError as exc:
                last_error = exc
                logger.warning(
                    "MongoDB connection attempt %d/%d failed: %s", attempt, retries, exc
                )
                if self._client is not None:
                    self._client.close()
                    self._client = None
                if attempt < retries:
                    await asyncio.sleep(2 * attempt)
        raise RuntimeError(f"Could not connect to MongoDB: {last_error}") from last_error

    async def setup_indexes(self) -> None:
        """Create all indexes, including the TTL index for pending logins."""
        await self.users.create_index("user_id", unique=True)
        await self.sessions.create_index("user_id", unique=True)
        await self.pending_logins.create_index("user_id", unique=True)
        # TTL: documents disappear automatically once expires_at passes.
        await self.pending_logins.create_index("expires_at", expireAfterSeconds=0)
        await self.jobs.create_index("job_id", unique=True)
        await self.jobs.create_index([("user_id", 1), ("created_at", -1)])
        await self.jobs.create_index("status")
        await self.history.create_index([("user_id", 1), ("completed_at", -1)])

    async def close(self) -> None:
        """Idempotent graceful close of the motor client.

        ``close()`` is non-async in motor (it just signals the background
        thread pool to stop), so we call it defensively and always clear the
        references afterwards. A second call is a safe no-op. We never
        delete stored user session documents here: those live in the
        ``telegram_sessions`` collection and survive the dyno restart; only
        the in-memory client handle is released.
        """
        if self._client is None:
            return
        try:
            self._client.close()
        except Exception:  # pragma: no cover - defensive
            pass
        finally:
            self._client = None
            self._db = None
            logger.info("MongoDB connection closed.")
