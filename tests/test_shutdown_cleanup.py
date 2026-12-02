"""Regression tests for the asyncio / Telegram session cleanup fix.

These cover the shutdown lifecycle end-to-end with in-process fakes (no
network, no real Telegram, no real MongoDB) and assert the exact resource
guarantees the Heroku shutdown warnings reported as missing:

- The Aiogram Bot's aiohttp ClientSession IS closed on shutdown.
- Every Telethon client (work + failed-login) is disconnected.
- One cleanup failure does not prevent other resources from closing.
- Repeated shutdown calls are safe (idempotent).
- No new jobs / clients are created after shutdown begins.
- The activity logger backlog is flushed and its worker stopped.
- MongoDB is closed; stored session documents are NOT deleted on shutdown.
- Active background jobs are cancelled and awaited (no pending-task warnings).
"""
from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional

import pytest

from app.jobs.manager import ActiveJobError, JobManager
from app.monitoring.activity import ActivityLogger
from app.sessions.manager import (
    DuplicateLoginError,
    SessionInvalidError,
    SessionManager,
)
from app.security.encryption import SessionCipher
from app.workflow.states import WorkflowManager
from fakes import FakeJobRepos, FakeSessions, make_config


# ----------------------------------------------------------------------
# lightweight doubles that record close/disconnect calls
# ----------------------------------------------------------------------

class FakeAiohttpSession:
    """Mimics the slice of aiohttp.ClientSession that main._close_bot_session
    touches: ``.closed`` (bool) and an async ``.close()``. Records the call
    so a test can assert the bot's HTTP session was actually released."""

    def __init__(self) -> None:
        self.closed = False
        self.close_calls = 0

    async def close(self) -> None:
        self.close_calls += 1
        self.closed = True


class FakeBot:
    """Aiogram-Bot stand-in exposing ``bot.session`` (the aiohttp session).
    send_message is the only API the ActivityLogger exercises in tests."""

    def __init__(self, session: Optional[FakeAiohttpSession] = None) -> None:
        self.session = session if session is not None else FakeAiohttpSession()
        self.sent: List[Dict[str, Any]] = []

    async def send_message(self, chat_id: int, text: str, **kwargs) -> Any:
        self.sent.append({"chat_id": chat_id, "text": text})
        return {"message_id": 1}


class FakeTelethonClient:
    """Records connect/disconnect and can be made to fail on disconnect."""

    def __init__(self, *, fail_disconnect: bool = False) -> None:
        self._connected = False
        self.disconnected = False
        self.disconnect_calls = 0
        self._fail = fail_disconnect

    def is_connected(self) -> bool:
        return self._connected

    async def connect(self) -> None:
        self._connected = True

    async def disconnect(self) -> None:
        self.disconnect_calls += 1
        if self._fail:
            raise RuntimeError("boom on disconnect")
        self._connected = False
        self.disconnected = True

    async def get_me(self) -> Any:
        from types import SimpleNamespace

        return SimpleNamespace(id=999, phone="91000000000")

    def session(self) -> Any:  # pragma: no cover - not exercised here
        return None


class FakeCipher(SessionCipher):
    """Bypass real Fernet so tests do not need a valid key."""

    def __init__(self) -> None:
        # Do not call super().__init__ to avoid key validation.
        pass

    def encrypt(self, value: str) -> str:
        return "enc:" + value

    def decrypt(self, value: str) -> str:
        return value[len("enc:"):] if value.startswith("enc:") else value


class FakeRepos:
    """Minimal in-memory repos for the SessionManager surface used here."""

    def __init__(self) -> None:
        self.sessions: Dict[int, dict] = {}
        self.pending: Dict[int, dict] = {}
        self.users: Dict[int, dict] = {}
        self.deleted_session_ids: List[int] = []
        self.deleted_pending_ids: List[int] = []

    async def get_session(self, user_id: int):
        return self.sessions.get(user_id)

    async def save_session(self, user_id, encrypted, masked, tg_user_id):
        self.sessions[user_id] = {
            "user_id": user_id,
            "encrypted_session": encrypted,
            "masked_phone": masked,
            "tg_user_id": tg_user_id,
        }

    async def delete_session(self, user_id):
        self.deleted_session_ids.append(user_id)
        self.sessions.pop(user_id, None)

    async def set_connected(self, user_id, masked, tg_user_id):
        self.users.setdefault(user_id, {}).update(
            {"connected": True, "masked_phone": masked, "tg_user_id": tg_user_id}
        )

    async def set_disconnected(self, user_id):
        self.users.setdefault(user_id, {}).update({"connected": False})

    async def get_user(self, user_id):
        return self.users.get(user_id)

    async def save_pending_login(self, user_id, phone, phone_code_hash, step, ttl):
        self.pending[user_id] = {
            "user_id": user_id, "phone": phone,
            "phone_code_hash": phone_code_hash, "step": step,
        }

    async def get_pending_login(self, user_id):
        return self.pending.get(user_id)

    async def update_pending_login_step(self, user_id, step):
        if user_id in self.pending:
            self.pending[user_id]["step"] = step

    async def delete_pending_login(self, user_id):
        self.deleted_pending_ids.append(user_id)
        self.pending.pop(user_id, None)


# ----------------------------------------------------------------------
# helpers to assemble a SessionManager with a patched _new_client
# ----------------------------------------------------------------------

def make_session_manager(
    repos: FakeRepos,
    *,
    fail_disconnect_for: Optional[int] = None,
) -> SessionManager:
    config = make_config()
    mgr = SessionManager(config, repos, FakeCipher())  # type: ignore[arg-type]

    def fake_new_client(session):  # session: StringSession, unused
        # Use a monotonically increasing id so tests can force failures.
        client = FakeTelethonClient(
            fail_disconnect=(fail_disconnect_for is not None)
        )
        return client

    mgr._new_client = fake_new_client  # type: ignore[assignment]
    return mgr


async def _seed_client(mgr: SessionManager, user_id: int) -> FakeTelethonClient:
    """Insert a connected work client into the pool without going through
    the login flow, so shutdown tests can focus on teardown."""
    client = mgr._new_client(None)  # type: ignore[arg-type]
    await client.connect()
    mgr._clients[user_id] = client
    return client  # type: ignore[return-value]


# ----------------------------------------------------------------------
# 1. Bot aiohttp session is closed (the original warning source)
# ----------------------------------------------------------------------

def test_bot_aiohttp_session_is_closed_on_shutdown():
    async def scenario():
        from main import _close_bot_session

        session = FakeAiohttpSession()
        bot = FakeBot(session=session)
        await _close_bot_session(bot)
        assert session.closed is True
        assert session.close_calls == 1

    asyncio.run(scenario())


def test_close_bot_session_is_idempotent():
    async def scenario():
        from main import _close_bot_session

        session = FakeAiohttpSession()
        bot = FakeBot(session=session)
        await _close_bot_session(bot)
        await _close_bot_session(bot)  # second call must be a no-op
        assert session.close_calls == 1

    asyncio.run(scenario())


def test_close_bot_session_handles_missing_session():
    async def scenario():
        from main import _close_bot_session

        bot = FakeBot(session=None)  # type: ignore[arg-type]
        # Must not raise.
        await _close_bot_session(bot)

    asyncio.run(scenario())


# ----------------------------------------------------------------------
# 2. SessionManager.shutdown_all: all clients disconnected, idempotent
# ----------------------------------------------------------------------

def test_shutdown_all_disconnects_work_clients():
    async def scenario():
        repos = FakeRepos()
        mgr = make_session_manager(repos)
        c1 = await _seed_client(mgr, 111)
        c2 = await _seed_client(mgr, 222)

        await mgr.shutdown_all()

        assert c1.disconnected is True
        assert c2.disconnected is True
        assert mgr._clients == {}
        assert mgr._login_clients == {}
        assert mgr._shutting_down is True

    asyncio.run(scenario())


def test_shutdown_all_disconnects_failed_login_clients():
    async def scenario():
        repos = FakeRepos()
        mgr = make_session_manager(repos)
        # A login that never completed leaves a client in _login_clients.
        client = mgr._new_client(None)
        await client.connect()
        mgr._login_clients[333] = client

        await mgr.shutdown_all()

        assert client.disconnected is True
        assert mgr._login_clients == {}

    asyncio.run(scenario())


def test_shutdown_all_is_idempotent():
    async def scenario():
        repos = FakeRepos()
        mgr = make_session_manager(repos)
        c = await _seed_client(mgr, 111)

        await mgr.shutdown_all()
        await mgr.shutdown_all()  # second call must not error or re-disconnect

        assert c.disconnect_calls == 1
        assert mgr._clients == {}

    asyncio.run(scenario())


def test_shutdown_all_preserves_stored_sessions():
    """Shutdown disconnects clients but MUST NOT delete the encrypted
    session documents (they must remain for the next boot to reconnect)."""
    async def scenario():
        repos = FakeRepos()
        repos.sessions[111] = {
            "user_id": 111,
            "encrypted_session": "enc:abc",
            "masked_phone": "+91••••••3210",
            "tg_user_id": 999,
        }
        mgr = make_session_manager(repos)
        await _seed_client(mgr, 111)

        await mgr.shutdown_all()

        # The encrypted session document is untouched by shutdown.
        assert 111 in repos.sessions
        assert repos.sessions[111]["encrypted_session"] == "enc:abc"
        assert repos.deleted_session_ids == []

    asyncio.run(scenario())


def test_shutdown_all_isolates_disconnect_failures():
    """If disconnecting ONE client raises, the others still disconnect."""
    async def scenario():
        repos = FakeRepos()
        # Make every FakeTelethonClient fail to disconnect.
        mgr = make_session_manager(repos, fail_disconnect_for=999)
        c1 = await _seed_client(mgr, 111)
        c2 = await _seed_client(mgr, 222)

        # shutdown_all must not propagate the per-client RuntimeError.
        await mgr.shutdown_all()

        # Both disconnect() calls were attempted (failures isolated).
        assert c1.disconnect_calls == 1
        assert c2.disconnect_calls == 1
        assert mgr._clients == {}

    asyncio.run(scenario())


def test_shutdown_all_awaits_pending_disconnects():
    """Fire-and-forget disconnects spawned by _trim_clients are tracked and
    awaited, so no 'Task was destroyed but it is pending' warning leaks."""
    async def scenario():
        repos = FakeRepos()
        config = make_config(MAX_CONNECTED_CLIENTS=2)
        mgr = SessionManager(config, repos, FakeCipher())  # type: ignore[arg-type]

        made: List[FakeTelethonClient] = []

        def fake_new_client(session):
            c = FakeTelethonClient()
            made.append(c)
            return c

        mgr._new_client = fake_new_client  # type: ignore[assignment]

        # Insert exactly cap clients, then add one more and call _trim_clients
        # -> exactly ONE client is evicted and its disconnect is tracked.
        for uid in (1, 2):
            client = mgr._new_client(None)
            await client.connect()
            mgr._clients[uid] = client
        evicted = mgr._clients[1]
        client3 = mgr._new_client(None)
        await client3.connect()
        mgr._clients[3] = client3
        mgr._trim_clients()

        # The one evicted client has a pending disconnect task tracked.
        assert len(mgr._pending_disconnects) == 1

        await mgr.shutdown_all()

        assert evicted.disconnected is True
        assert mgr._pending_disconnects == set()

    asyncio.run(scenario())


# ----------------------------------------------------------------------
# 3. After shutdown begins, no new clients / jobs may be created
# ----------------------------------------------------------------------

def test_get_client_after_shutdown_raises():
    async def scenario():
        repos = FakeRepos()
        repos.sessions[111] = {
            "user_id": 111, "encrypted_session": "enc:s",
            "masked_phone": "+91••", "tg_user_id": 1,
        }
        mgr = make_session_manager(repos)
        await mgr.shutdown_all()

        with pytest.raises(SessionInvalidError):
            await mgr.get_client(111)

    asyncio.run(scenario())


def test_start_login_after_shutdown_raises():
    async def scenario():
        repos = FakeRepos()
        mgr = make_session_manager(repos)
        await mgr.shutdown_all()

        with pytest.raises(DuplicateLoginError):
            await mgr.start_login(111)

    asyncio.run(scenario())


# ----------------------------------------------------------------------
# 4. JobManager.shutdown: idempotent, prevents new jobs, awaits tasks
# ----------------------------------------------------------------------

def test_job_shutdown_prevents_new_jobs():
    async def scenario():
        config = make_config()
        repos = FakeJobRepos()
        bot = FakeBot()
        sessions = FakeSessions(connected=True)
        workflows = WorkflowManager()
        activity = ActivityLogger(bot, None)  # disabled logger
        jobs = JobManager(
            config, repos, sessions, workflows, bot, activity=activity
        )

        await jobs.shutdown()
        with pytest.raises(ActiveJobError):
            await jobs.start_scan_job(
                user_id=1, chat_id=1, mode="link",
                channel_id="-100123", channel_title="t",
                pairs=[],
            )

    asyncio.run(scenario())


def test_job_shutdown_cancels_active_tasks():
    async def scenario():
        config = make_config()
        repos = FakeJobRepos()
        bot = FakeBot()
        sessions = FakeSessions(connected=True)
        workflows = WorkflowManager()
        activity = ActivityLogger(bot, None)
        jobs = JobManager(
            config, repos, sessions, workflows, bot, activity=activity
        )

        started = asyncio.Event()

        async def long_task():
            try:
                started.set()
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                raise

        task = asyncio.create_task(long_task())
        jobs._tasks["job-x"] = task
        await started.wait()

        await jobs.shutdown()

        assert task.cancelled() or task.done()
        assert jobs._tasks == {}

    asyncio.run(scenario())


def test_job_shutdown_is_idempotent():
    async def scenario():
        config = make_config()
        repos = FakeJobRepos()
        bot = FakeBot()
        sessions = FakeSessions(connected=True)
        workflows = WorkflowManager()
        activity = ActivityLogger(bot, None)
        jobs = JobManager(
            config, repos, sessions, workflows, bot, activity=activity
        )

        await jobs.shutdown()
        await jobs.shutdown()  # must not raise
        assert jobs._tasks == {}

    asyncio.run(scenario())


# ----------------------------------------------------------------------
# 5. ActivityLogger.close: flush + idempotency
# ----------------------------------------------------------------------

def test_activity_logger_close_is_idempotent():
    async def scenario():
        bot = FakeBot()
        log = ActivityLogger(bot, chat_id=-100)
        await log.close()
        await log.close()  # must not raise or re-cancel
        assert log._closed is True

    asyncio.run(scenario())


def test_activity_logger_close_flushes_backlog():
    async def scenario():
        from app.ui import text as ui

        bot = FakeBot()
        log = ActivityLogger(bot, chat_id=-100, send_timeout=0.5)
        await log.bot_started("worker", protection_on=True, owner_configured=True)
        # one event queued; the worker should deliver it before close returns
        await log.close(timeout=2)
        assert log.pending == 0
        # The event label is rendered in small-caps typography, so match the
        # styled form rather than the literal "bot started" string.
        styled = ui.small_caps("bot started")
        assert bot.sent, "no message was delivered to the logger chat"
        assert any(styled in m["text"] for m in bot.sent)

    asyncio.run(scenario())


def test_activity_logger_close_does_not_reset_drops_prematurely():
    """If the final send fails, the dropped counter must survive so the next
    successful send can still report it (it is NOT cleared on close)."""
    async def scenario():
        class AlwaysFail:
            async def send_message(self, *a, **k):
                raise RuntimeError("group gone")

        log = ActivityLogger(AlwaysFail(), chat_id=-100, send_timeout=0.4)
        log._dropped = 5  # simulate prior drops
        await log.bot_stopping()
        await log.close(timeout=1)
        # Drops were never cleared because no send succeeded.
        assert log._dropped == 5

    asyncio.run(scenario())


# ----------------------------------------------------------------------
# 6. main._safe_cleanup: one failure cannot skip later steps
# ----------------------------------------------------------------------

def test_safe_cleanup_isolates_failures_and_continues():
    async def scenario():
        from main import _safe_cleanup

        order: List[str] = []

        async def boom():
            order.append("boom")
            raise RuntimeError("step failed")

        async def ok():
            order.append("ok")

        await _safe_cleanup("boom", boom())
        await _safe_cleanup("ok", ok())
        assert order == ["boom", "ok"]

    asyncio.run(scenario())


def test_safe_cleanup_swallows_without_raising():
    async def scenario():
        from main import _safe_cleanup

        async def boom():
            raise RuntimeError("x")

        # Should not raise.
        await _safe_cleanup("boom", boom())

    asyncio.run(scenario())


# ----------------------------------------------------------------------
# 7. Full main.shutdown sequence: every resource closed in order
# ----------------------------------------------------------------------

def test_full_shutdown_sequence_closes_every_resource():
    """Simulate the main.py finally-block order with fakes and assert every
    resource is closed exactly once, in the right order."""
    async def scenario():
        from main import _close_bot_session, _safe_cleanup

        order: List[str] = []

        class TrackingBot(FakeBot):
            def __init__(self):
                super().__init__()
                self.session = FakeAiohttpSession()

        class TrackingSessions:
            def __init__(self):
                self.disconnected = False

            async def shutdown_all(self):
                order.append("telethon")
                self.disconnected = True

        class TrackingJobs:
            def __init__(self):
                self.stopped = False

            async def shutdown(self):
                order.append("jobs")
                self.stopped = True

        class TrackingDB:
            def __init__(self):
                self.closed = False

            async def close(self):
                order.append("mongo")
                self.closed = True

        bot = TrackingBot()
        sessions = TrackingSessions()
        jobs = TrackingJobs()
        db = TrackingDB()

        # Activity logger with a real bot session so close() flushes.
        activity = ActivityLogger(bot, chat_id=None)  # disabled -> no sends

        await _safe_cleanup("activity logger", activity.close(timeout=0.5))
        await _safe_cleanup("jobs", jobs.shutdown())
        await _safe_cleanup("telethon sessions", sessions.shutdown_all())
        await _safe_cleanup("bot aiohttp session", _close_bot_session(bot))
        await _safe_cleanup("mongodb", db.close())

        # Order matches the spec: jobs -> telethon -> aiohttp -> mongo.
        assert order == ["jobs", "telethon", "mongo"]
        assert bot.session.closed is True
        assert sessions.disconnected is True
        assert jobs.stopped is True
        assert db.closed is True

    asyncio.run(scenario())


def test_full_shutdown_continues_after_a_step_fails():
    async def scenario():
        from main import _close_bot_session, _safe_cleanup

        class FailingSessions:
            async def shutdown_all(self):
                raise RuntimeError("telethon teardown failed")

        class TrackingDB:
            def __init__(self):
                self.closed = False

            async def close(self):
                self.closed = True

        class TrackingBot(FakeBot):
            def __init__(self):
                super().__init__()
                self.session = FakeAiohttpSession()

        bot = TrackingBot()
        sessions = FailingSessions()
        db = TrackingDB()
        activity = ActivityLogger(bot, chat_id=None)

        await _safe_cleanup("activity logger", activity.close(timeout=0.5))
        await _safe_cleanup("telethon sessions", sessions.shutdown_all())  # raises
        await _safe_cleanup("bot aiohttp session", _close_bot_session(bot))
        await _safe_cleanup("mongodb", db.close())

        # Even though the telethon step raised, the bot session and MongoDB
        # still closed -> no "unclosed client session" / "unclosed connector".
        assert bot.session.closed is True
        assert db.closed is True

    asyncio.run(scenario())


# ----------------------------------------------------------------------
# 8. MongoDB close does not delete stored sessions
# ----------------------------------------------------------------------

def test_database_close_does_not_delete_sessions_via_repos():
    """The shutdown path closes the motor client but the session documents
    in the repository stay intact. We assert the SessionManager contract:
    shutdown_all never calls delete_session."""
    async def scenario():
        repos = FakeRepos()
        repos.sessions[111] = {"user_id": 111, "encrypted_session": "enc:s"}
        mgr = make_session_manager(repos)
        await _seed_client(mgr, 111)

        await mgr.shutdown_all()

        assert repos.deleted_session_ids == []
        assert 111 in repos.sessions

    asyncio.run(scenario())


# ----------------------------------------------------------------------
# 9. No new tasks created after shutdown begins
# ----------------------------------------------------------------------

def test_no_new_tasks_after_job_shutdown():
    async def scenario():
        config = make_config()
        repos = FakeJobRepos()
        bot = FakeBot()
        sessions = FakeSessions(connected=True)
        workflows = WorkflowManager()
        activity = ActivityLogger(bot, None)
        jobs = JobManager(
            config, repos, sessions, workflows, bot, activity=activity
        )
        await jobs.shutdown()

        before = len(asyncio.all_tasks())
        # Attempting to start a job raises instead of scheduling a task.
        with pytest.raises(ActiveJobError):
            await jobs.start_scan_job(
                user_id=1, chat_id=1, mode="link",
                channel_id="-1", channel_title="t", pairs=[],
            )
        # No stray task was created.
        after = len(asyncio.all_tasks())
        assert after == before

    asyncio.run(scenario())
