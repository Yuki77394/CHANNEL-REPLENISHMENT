"""Shared test doubles for handler-level tests.

No network access, no real Telegram, no MongoDB: every collaborator the
handlers touch (repos, sessions, jobs, bot, callback/message objects) is a
recording fake, so tests can assert on exact navigation and data effects.
"""
from __future__ import annotations

import uuid
from datetime import timedelta
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

from telethon import errors as te_errors

from app.config import Config
from app.handlers.common import Deps
from app.monitoring.activity import ActivityLogger
from app.sessions.manager import LoginRequiredError
from app.utils.helpers import to_utc_aware, utcnow
from app.workflow.states import WorkflowManager


def make_config(**overrides: Any) -> Config:
    defaults: Dict[str, Any] = dict(
        BOT_TOKEN="test-token",
        API_ID=1,
        API_HASH="test-hash",
        MONGO_URI="mongodb://localhost/test",
        SESSION_ENCRYPTION_KEY="test-key",
        PENDING_LOGIN_TTL_SECONDS=600,
        CALLBACK_COOLDOWN_SECONDS=0.0,
        JOB_START_COOLDOWN_SECONDS=0,
    )
    defaults.update(overrides)
    return Config(**defaults)


# ----------------------------------------------------------------------
# repositories
# ----------------------------------------------------------------------

class FakeRepos:
    """In-memory repositories that record every document they store."""

    def __init__(self) -> None:
        self.users: Dict[int, dict] = {}
        self.sessions: Dict[int, dict] = {}
        self.pending_logins: Dict[int, dict] = {}
        self.written: List[dict] = []  # every doc ever stored (leak checks)
        # Owner overview counters (/stats); tests can overwrite entries.
        self.stats_data: Dict[str, int] = {
            "users": 0,
            "users_connected": 0,
            "jobs_total": 0,
            "jobs_completed": 0,
            "jobs_failed": 0,
            "jobs_active": 0,
        }

    async def upsert_user(self, user_id: int, first_name: str, username: str) -> None:
        self.users[user_id] = {"user_id": user_id, "first_name": first_name,
                               "username": username}
        self.written.append(dict(self.users[user_id]))

    async def get_user(self, user_id: int):
        return self.users.get(user_id)

    async def set_connected(self, user_id: int, masked_phone: str, tg_user_id: int) -> None:
        doc = {"user_id": user_id, "connected": True, "masked_phone": masked_phone,
               "tg_user_id": tg_user_id}
        self.users.setdefault(user_id, {}).update(doc)
        self.written.append(dict(doc))

    async def set_disconnected(self, user_id: int) -> None:
        if user_id in self.users:
            self.users[user_id]["connected"] = False

    async def save_session(self, user_id: int, encrypted_session: str,
                           masked_phone: str, tg_user_id: int) -> None:
        doc = {"user_id": user_id, "encrypted_session": encrypted_session,
               "masked_phone": masked_phone, "tg_user_id": tg_user_id}
        self.sessions[user_id] = doc
        self.written.append(dict(doc))

    async def get_session(self, user_id: int):
        return self.sessions.get(user_id)

    async def delete_session(self, user_id: int) -> None:
        self.sessions.pop(user_id, None)

    async def save_pending_login(self, user_id: int, phone: str,
                                 phone_code_hash: str, step: str, ttl_seconds: int,
                                 delivery: str = "app") -> None:
        now = utcnow()
        doc = {
            "user_id": user_id,
            "phone": phone,
            "phone_code_hash": phone_code_hash,
            "step": step,
            "delivery": delivery,
            "created_at": now,
            "expires_at": now + timedelta(seconds=ttl_seconds),
        }
        self.pending_logins[user_id] = doc
        self.written.append(dict(doc))

    async def get_pending_login(self, user_id: int):
        doc = self.pending_logins.get(user_id)
        if doc is None:
            return None
        expires_at = doc.get("expires_at")
        # Mirror the real repositories.get_pending_login: coerce legacy naive
        # timestamps to UTC-aware before comparing against the aware utcnow()
        # so mixed naive/aware datetimes never raise TypeError.
        if expires_at is not None and to_utc_aware(expires_at) < utcnow():
            await self.delete_pending_login(user_id)
            return None
        return doc

    async def update_pending_login_step(self, user_id: int, step: str) -> None:
        if user_id in self.pending_logins:
            self.pending_logins[user_id]["step"] = step

    async def delete_pending_login(self, user_id: int) -> None:
        self.pending_logins.pop(user_id, None)

    async def stats(self) -> Dict[str, int]:
        # Aggregate counters only - mirrors the real Repositories.stats().
        data = dict(self.stats_data)
        data["users"] = data.get("users", 0) or len(self.users)
        data["users_connected"] = data.get("users_connected", 0) or sum(
            1 for doc in self.users.values() if doc.get("connected")
        )
        return data


# ----------------------------------------------------------------------
# telethon login client + session manager
# ----------------------------------------------------------------------

class FakeLoginClient:
    """Telethon-like login client with scripted sign_in outcomes."""

    def __init__(self, sign_in_script: Optional[List[str]] = None,
                 send_code_behavior: str = "ok",
                 delivery: str = "app",
                 code_length: Optional[int] = 5) -> None:
        self.code_requests: List[str] = []
        self.sign_in_calls: List[Dict[str, Any]] = []
        self.sign_in_script = list(sign_in_script or [])
        self.send_code_behavior = send_code_behavior
        # The delivery method the fake Telegram "chose"; mirrored on the
        # returned SentCode so login_diag.classify_delivery can read it.
        self.delivery = delivery
        self.code_length = code_length
        self.resend_calls: List[str] = []
        self.resend_behavior: str = "ok"
        self.disconnected = False

    def _sent_code(self):
        # Build a SentCode-like object whose .type is an instance of a class
        # with a recognizable __name__ so login_diag.classify_delivery maps it
        # via type(code_type).__name__.
        type_name = {
            "app": "SentCodeTypeApp",
            "sms": "SentCodeTypeSms",
            "call": "SentCodeTypeCall",
            "flash_call": "SentCodeTypeFlashCall",
            "missed_call": "SentCodeTypeMissedCall",
            "fragment": "SentCodeTypeFragmentSms",
            "email": "SentCodeTypeEmailCode",
            "email_setup": "SentCodeTypeSetUpEmailRequired",
        }.get(self.delivery, "SentCodeTypeApp")
        code_type_cls = type(type_name, (), {"length": self.code_length})
        code_type = code_type_cls()
        return SimpleNamespace(
            phone_code_hash=f"HASH-{self.code_requests[-1] if self.code_requests else 'X'}",
            type=code_type,
            next_type=None,
            timeout=None,
        )

    async def send_code_request(self, phone: str):
        self.code_requests.append(phone)
        if self.send_code_behavior == "flood":
            raise te_errors.FloodWaitError(request=None, capture=7)
        if self.send_code_behavior == "authkey":
            raise te_errors.AuthKeyUnregisteredError(request=None)
        if self.send_code_behavior == "apiid":
            raise te_errors.ApiIdInvalidError(request=None)
        if self.send_code_behavior == "conn":
            raise ConnectionError("network down")
        if self.send_code_behavior == "phone_invalid":
            raise te_errors.PhoneNumberInvalidError(request=None)
        if self.send_code_behavior == "no_hash":
            return SimpleNamespace(phone_code_hash="", type=None, next_type=None, timeout=None)
        return self._sent_code()

    async def __call__(self, request):
        # Telethon client is callable: client(request) runs the TL function.
        # We only model auth.ResendCodeRequest here.
        self.resend_calls.append(type(request).__name__)
        if self.resend_behavior == "flood":
            raise te_errors.FloodWaitError(request=None, capture=7)
        if self.resend_behavior == "expired":
            raise te_errors.PhoneCodeExpiredError(request=None)
        if self.resend_behavior == "authkey":
            raise te_errors.AuthKeyUnregisteredError(request=None)
        return self._sent_code()

    async def sign_in(self, phone: str = None, code: str = None,
                      phone_code_hash: str = None, password: str = None):
        self.sign_in_calls.append({
            "phone": phone, "code": code,
            "phone_code_hash": phone_code_hash, "password": password,
        })
        action = self.sign_in_script.pop(0) if self.sign_in_script else "ok"
        if action == "invalid_code":
            raise te_errors.PhoneCodeInvalidError(request=None)
        if action == "expired_code":
            raise te_errors.PhoneCodeExpiredError(request=None)
        if action == "need_password":
            raise te_errors.SessionPasswordNeededError(request=None)
        if action == "bad_password":
            raise te_errors.PasswordHashInvalidError(request=None)
        return SimpleNamespace(id=4242)

    async def disconnect(self) -> None:
        self.disconnected = True


class FakeSessions:
    def __init__(self, connected: bool = False,
                 login_client: Optional[FakeLoginClient] = None,
                 repos: Optional[FakeRepos] = None) -> None:
        self.connected = connected
        self._login_client = login_client
        self.repos = repos  # mirrors SessionManager's pending-login cleanup
        self.started_logins = 0
        self.cancel_logins = 0
        self.finished: List[tuple] = []

    async def is_connected(self, user_id: int) -> bool:
        return self.connected

    async def get_masked_phone(self, user_id: int) -> str:
        return "+91••••••3210" if self.connected else ""

    def get_login_client(self, user_id: int):
        return self._login_client

    async def start_login(self, user_id: int) -> FakeLoginClient:
        self.started_logins += 1
        if self._login_client is None:
            self._login_client = FakeLoginClient()
        return self._login_client

    async def cancel_login(self, user_id: int) -> None:
        self.cancel_logins += 1
        if self._login_client is not None:
            await self._login_client.disconnect()
        self._login_client = None

    async def get_client(self, user_id: int):
        # Mirrors the real SessionManager: no stored session -> clear error.
        raise LoginRequiredError()

    async def finish_login(self, user_id: int, phone: str, client) -> str:
        self.finished.append((user_id, phone, client))
        self.connected = True
        if self.repos is not None:  # real SessionManager clears the pending
            await self.repos.delete_pending_login(user_id)
        return "+91••••••3210"


# ----------------------------------------------------------------------
# jobs
# ----------------------------------------------------------------------

class FakeJobs:
    def __init__(self, active: Optional[dict] = None,
                 start_error: Optional[Exception] = None) -> None:
        self.active = active
        self._start_error = start_error
        self.cancel_awaiting_calls = 0
        self.scan_starts = 0
        self.requested_cancels: List[str] = []

    async def get_active_job(self, user_id: int):
        return self.active

    async def cancel_awaiting(self, user_id: int) -> None:
        self.cancel_awaiting_calls += 1
        if self.active is not None and \
                self.active.get("status") == "awaiting_confirmation":
            self.active = None

    def request_cancel(self, job_id: str) -> None:
        self.requested_cancels.append(job_id)

    async def start_scan_job(self, user_id: int, chat_id: int, **kwargs) -> str:
        if self._start_error is not None:
            error, self._start_error = self._start_error, None
            raise error
        self.scan_starts += 1
        return f"job{self.scan_starts}"


# ----------------------------------------------------------------------
# bot + update objects
# ----------------------------------------------------------------------

class FakeBot:
    def __init__(self) -> None:
        self.sent: List[SimpleNamespace] = []
        self.deleted: List[tuple] = []

    async def send_message(self, chat_id: int, text: str,
                           reply_markup=None, **kwargs):
        self.sent.append(SimpleNamespace(chat_id=chat_id, text=text,
                                         reply_markup=reply_markup))
        return SimpleNamespace(message_id=1000 + len(self.sent))

    async def delete_message(self, chat_id: int, message_id: int) -> bool:
        self.deleted.append((chat_id, message_id))
        return True


class FakeBotMessage:
    def __init__(self, message_id: int = 10, chat_id: int = 100) -> None:
        self.message_id = message_id
        self.chat = SimpleNamespace(id=chat_id, type="private")
        self.edits: List[Dict[str, Any]] = []

    async def edit_text(self, text: str, reply_markup=None, **kwargs) -> bool:
        self.edits.append({"text": text, "reply_markup": reply_markup})
        return True


class FakeCallback:
    """Duck-typed CallbackQuery: .data, .from_user, .message.edit_text."""

    def __init__(self, data: str, user_id: int = 111, chat_id: int = 100) -> None:
        self.data = data
        self.from_user = SimpleNamespace(id=user_id, is_bot=False,
                                         first_name="Tester")
        self.message = FakeBotMessage(chat_id=chat_id)


class FakeUserMessage:
    """Duck-typed private-chat Message with an .answer recorder."""

    def __init__(self, text: str, user_id: int = 111, chat_id: int = 100,
                 message_id: int = 55) -> None:
        self.text = text
        self.from_user = SimpleNamespace(id=user_id, is_bot=False,
                                         first_name="Tester")
        self.chat = SimpleNamespace(id=chat_id, type="private")
        self.message_id = message_id
        self.replies: List[Dict[str, Any]] = []

    async def answer(self, text: str, reply_markup=None, **kwargs) -> bool:
        self.replies.append({"text": text, "reply_markup": reply_markup})
        return True


# ----------------------------------------------------------------------
# deps assembly
# ----------------------------------------------------------------------

def make_deps(*, sessions: Optional[FakeSessions] = None,
              jobs: Optional[FakeJobs] = None,
              repos: Optional[FakeRepos] = None,
              connected: bool = True,
              activity: Optional[ActivityLogger] = None) -> Deps:
    repos = repos or FakeRepos()
    return Deps(
        config=make_config(),
        repos=repos,
        sessions=sessions or FakeSessions(connected=connected, repos=repos),
        jobs=jobs or FakeJobs(),
        workflows=WorkflowManager(),
        bot=FakeBot(),
        activity=activity,
    )


# ----------------------------------------------------------------------
# job repositories (minimal, for JobManager logger-isolation tests)
# ----------------------------------------------------------------------

class FakeJobRepos:
    """In-memory replacement_jobs store covering the JobManager surface."""

    def __init__(self) -> None:
        self.jobs: Dict[str, dict] = {}

    async def create_job(self, payload: Dict[str, Any]) -> str:
        job_id = uuid.uuid4().hex[:12]
        self.jobs[job_id] = {
            **payload,
            "job_id": job_id,
            "status": payload.get("status", "scanning"),
            "counters": {},
            "failed_messages": [],
        }
        return job_id

    async def get_job(self, job_id: str):
        return self.jobs.get(job_id)

    async def update_job(self, job_id: str, fields: Dict[str, Any]) -> None:
        self.jobs.setdefault(job_id, {}).update(fields)

    async def set_job_status(self, job_id: str, status: str,
                             error_summary: str = "") -> None:
        job = self.jobs.setdefault(job_id, {})
        job["status"] = status
        if error_summary:
            job["error_summary"] = error_summary

    async def get_active_job(self, user_id: int):
        return None

    async def get_latest_completed_job(self, user_id: int):
        return None

    async def add_failed_message(self, job_id: str, entry: dict, cap: int) -> None:
        self.jobs.setdefault(job_id, {}).setdefault("failed_messages", []).append(entry)

    async def mark_interrupted_on_startup(self) -> int:
        return 0
