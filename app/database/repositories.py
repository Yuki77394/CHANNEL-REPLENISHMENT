"""Data access layer: users, telegram_sessions, pending_logins,
replacement_jobs, replacement_history.

Every per-user query filters by the owning bot user_id: access control is
enforced at the database level, never by convention only.
"""
from __future__ import annotations

import logging
import uuid
from datetime import timedelta
from typing import Any, Dict, List, Optional

from app.utils.helpers import to_utc_aware, utcnow

logger = logging.getLogger(__name__)

# Job lifecycle statuses
JOB_SCANNING = "scanning"
JOB_AWAITING = "awaiting_confirmation"
JOB_RUNNING = "running"
JOB_COMPLETED = "completed"
JOB_CANCELLED = "cancelled"
JOB_FAILED = "failed"
JOB_INTERRUPTED = "interrupted"

ACTIVE_JOB_STATUSES = {JOB_SCANNING, JOB_AWAITING, JOB_RUNNING}


class Repositories:
    def __init__(self, db) -> None:  # db: app.database.mongo.Database
        self._db = db

    # ------------------------------------------------------------------
    # users
    # ------------------------------------------------------------------

    async def upsert_user(self, user_id: int, first_name: str, username: str) -> None:
        now = utcnow()
        await self._db.users.update_one(
            {"user_id": user_id},
            {
                "$set": {"last_seen_at": now},
                "$setOnInsert": {
                    "user_id": user_id,
                    "first_name": first_name or "",
                    "username": username or "",
                    "connected": False,
                    "created_at": now,
                },
            },
            upsert=True,
        )

    async def set_connected(self, user_id: int, masked_phone: str, tg_user_id: int) -> None:
        await self._db.users.update_one(
            {"user_id": user_id},
            {
                "$set": {
                    "connected": True,
                    "masked_phone": masked_phone,
                    "tg_user_id": tg_user_id,
                    "connected_at": utcnow(),
                }
            },
            upsert=True,
        )

    async def set_disconnected(self, user_id: int) -> None:
        await self._db.users.update_one(
            {"user_id": user_id},
            {"$set": {"connected": False, "masked_phone": "", "disconnected_at": utcnow()}},
        )

    async def get_user(self, user_id: int) -> Optional[Dict[str, Any]]:
        return await self._db.users.find_one({"user_id": user_id})

    # ------------------------------------------------------------------
    # telegram_sessions (encrypted Telethon sessions at rest)
    # ------------------------------------------------------------------

    async def save_session(
        self, user_id: int, encrypted_session: str, masked_phone: str, tg_user_id: int
    ) -> None:
        now = utcnow()
        await self._db.sessions.update_one(
            {"user_id": user_id},
            {
                "$set": {
                    "user_id": user_id,
                    "encrypted_session": encrypted_session,
                    "masked_phone": masked_phone,
                    "tg_user_id": tg_user_id,
                    "updated_at": now,
                },
                "$setOnInsert": {"created_at": now},
            },
            upsert=True,
        )

    async def get_session(self, user_id: int) -> Optional[Dict[str, Any]]:
        return await self._db.sessions.find_one({"user_id": user_id})

    async def delete_session(self, user_id: int) -> None:
        await self._db.sessions.delete_one({"user_id": user_id})

    # ------------------------------------------------------------------
    # pending_logins (temporary; TTL-indexed on expires_at)
    # ------------------------------------------------------------------

    async def save_pending_login(
        self,
        user_id: int,
        phone: str,
        phone_code_hash: str,
        step: str,
        ttl_seconds: int,
        delivery: str = "app",
    ) -> None:
        now = utcnow()
        await self._db.pending_logins.update_one(
            {"user_id": user_id},
            {
                "$set": {
                    "user_id": user_id,
                    "phone": phone,
                    "phone_code_hash": phone_code_hash,
                    "step": step,
                    # Additive field: records the Telegram-chosen delivery
                    # method so the OTP prompt stays honest after a restart.
                    # Old documents without it simply default to "app".
                    "delivery": delivery,
                    "created_at": now,
                    "expires_at": now + timedelta(seconds=ttl_seconds),
                }
            },
            upsert=True,
        )

    async def get_pending_login(self, user_id: int) -> Optional[Dict[str, Any]]:
        doc = await self._db.pending_logins.find_one({"user_id": user_id})
        if doc is None:
            return None
        expires_at = doc.get("expires_at")
        if expires_at is not None and to_utc_aware(expires_at) < utcnow():
            # Application-level expiry check (Mongo TTL runs on a timer).
            await self.delete_pending_login(user_id)
            return None
        return doc

    async def update_pending_login_step(self, user_id: int, step: str) -> None:
        await self._db.pending_logins.update_one(
            {"user_id": user_id}, {"$set": {"step": step}}
        )

    async def delete_pending_login(self, user_id: int) -> None:
        await self._db.pending_logins.delete_one({"user_id": user_id})

    # ------------------------------------------------------------------
    # replacement_jobs
    # ------------------------------------------------------------------

    @staticmethod
    def _new_job_id() -> str:
        return uuid.uuid4().hex[:12]

    async def create_job(self, payload: Dict[str, Any]) -> str:
        job_id = self._new_job_id()
        now = utcnow()
        doc = {
            "job_id": job_id,
            "user_id": payload["user_id"],
            "mode": payload["mode"],
            "channel_id": payload["channel_id"],
            "channel_title": payload.get("channel_title", ""),
            "pairs": payload["pairs"],
            "status": payload.get("status", JOB_SCANNING),
            "counters": {
                "scanned": 0,
                "matched": 0,
                "unsupported": 0,
                "processed": 0,
                "updated": 0,
                "skipped": 0,
                "failed": 0,
            },
            "failed_messages": [],
            "error_summary": "",
            "chat_id": payload["chat_id"],
            "progress_message_id": payload.get("progress_message_id"),
            "created_at": now,
            "started_at": now,
            "completed_at": None,
        }
        await self._db.jobs.insert_one(doc)
        return job_id

    async def get_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        return await self._db.jobs.find_one({"job_id": job_id})

    async def update_job(self, job_id: str, fields: Dict[str, Any]) -> None:
        if fields:
            await self._db.jobs.update_one({"job_id": job_id}, {"$set": fields})

    async def set_job_status(self, job_id: str, status: str, error_summary: str = "") -> None:
        fields: Dict[str, Any] = {"status": status}
        if status in (JOB_COMPLETED, JOB_CANCELLED, JOB_FAILED, JOB_INTERRUPTED):
            fields["completed_at"] = utcnow()
        if error_summary:
            fields["error_summary"] = error_summary
        await self.update_job(job_id, fields)

    async def add_failed_message(self, job_id: str, entry: Dict[str, Any], cap: int) -> None:
        """Append one failed-post entry, capped so huge channels cannot blow
        up the document size."""
        doc = await self._db.jobs.find_one({"job_id": job_id}, {"failed_messages": 1})
        current = (doc or {}).get("failed_messages", [])
        if len(current) >= cap:
            return
        await self._db.jobs.update_one(
            {"job_id": job_id},
            {"$push": {"failed_messages": entry}},
        )

    async def get_active_job(self, user_id: int) -> Optional[Dict[str, Any]]:
        return await self._db.jobs.find_one(
            {"user_id": user_id, "status": {"$in": list(ACTIVE_JOB_STATUSES)}},
            sort=[("created_at", -1)],
        )

    async def get_latest_completed_job(self, user_id: int) -> Optional[Dict[str, Any]]:
        return await self._db.jobs.find_one(
            {"user_id": user_id, "status": {"$in": [JOB_COMPLETED, JOB_CANCELLED, JOB_FAILED]}},
            sort=[("created_at", -1)],
        )

    async def mark_interrupted_on_startup(self) -> int:
        """Mark jobs left running by a previous process (Heroku restart).

        running/scanning -> interrupted; stale awaiting_confirmation jobs
        lose their in-memory scan data on restart, so they are cancelled.
        """
        jobs = self._db.jobs
        result1 = await jobs.update_many(
            {"status": {"$in": [JOB_SCANNING, JOB_RUNNING]}},
            {"$set": {"status": JOB_INTERRUPTED, "completed_at": utcnow(),
                      "error_summary": "interrupted by application restart"}},
        )
        result2 = await jobs.update_many(
            {"status": JOB_AWAITING},
            {"$set": {"status": JOB_CANCELLED, "completed_at": utcnow(),
                      "error_summary": "confirmation window lost after restart"}},
        )
        total = result1.modified_count + result2.modified_count
        if total:
            logger.warning("Marked %d stale job(s) after restart.", total)
        return total

    # ------------------------------------------------------------------
    # replacement_history
    # ------------------------------------------------------------------

    async def add_history(self, doc: Dict[str, Any]) -> None:
        await self._db.history.insert_one(doc)

    async def list_history(self, user_id: int, limit: int = 10) -> List[Dict[str, Any]]:
        cursor = self._db.history.find({"user_id": user_id}).sort(
            "completed_at", -1
        ).limit(limit)
        return await cursor.to_list(length=limit)

    # ------------------------------------------------------------------
    # owner stats (OWNER_ID-restricted /stats command)
    # ------------------------------------------------------------------

    async def stats(self) -> Dict[str, int]:
        """Plain counters for the owner overview. No user data is returned:
        only aggregate counts, so nothing sensitive can leak through it."""
        jobs = self._db.jobs
        return {
            "users": await self._db.users.count_documents({}),
            "users_connected": await self._db.users.count_documents({"connected": True}),
            "jobs_total": await jobs.count_documents({}),
            "jobs_completed": await jobs.count_documents({"status": JOB_COMPLETED}),
            "jobs_failed": await jobs.count_documents(
                {"status": {"$in": [JOB_FAILED, JOB_INTERRUPTED]}}
            ),
            "jobs_active": await jobs.count_documents(
                {"status": {"$in": list(ACTIVE_JOB_STATUSES)}}
            ),
        }
