"""Regression tests for the UTC-aware datetime bug.

The Heroku error was:
    TypeError: can't subtract offset-naive and offset-aware datetimes
in app/jobs/manager.py::_precheck(), at:
    elapsed = (utcnow() - started).total_seconds()

Root cause: ``utcnow()`` returns a timezone-aware datetime, but the motor
client was created without ``tz_aware=True``, so datetimes read back from
MongoDB were timezone-naive. Subtracting them raised. The fix:
1. motor client created with ``tz_aware=True, tzinfo=timezone.utc``;
2. ``to_utc_aware()`` coerces any legacy naive timestamp to UTC-aware at the
   consumption sites (_precheck, get_pending_login) without shifting the
   wall-clock value.

These tests cover: naive datetime, aware UTC datetime, legacy MongoDB
timestamps, cooldown calculation, scan precheck, and datetime comparisons.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from app.utils.helpers import to_utc_aware, utcnow


# ----------------------------------------------------------------------
# 1. to_utc_aware: naive datetime
# ----------------------------------------------------------------------

def test_to_utc_aware_stamps_naive_as_utc_without_shifting():
    naive = datetime(2026, 1, 1, 12, 0, 0)
    aware = to_utc_aware(naive)
    assert aware.tzinfo is not None
    assert aware.utcoffset() == timedelta(0)
    # The wall-clock value must be preserved exactly (no shift).
    assert aware.replace(tzinfo=None) == naive


def test_to_utc_aware_keeps_aware_utc_unchanged():
    aware = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    out = to_utc_aware(aware)
    assert out == aware
    assert out.tzinfo is not None


def test_to_utc_aware_normalizes_non_utc_aware_to_utc():
    # An aware datetime in a non-UTC zone must be normalized to UTC, which
    # shifts the wall-clock to the equivalent UTC instant.
    tz_plus5 = timezone(timedelta(hours=5))
    local = datetime(2026, 1, 1, 12, 0, 0, tzinfo=tz_plus5)  # == 07:00 UTC
    out = to_utc_aware(local)
    assert out.utcoffset() == timedelta(0)
    assert out == datetime(2026, 1, 1, 7, 0, 0, tzinfo=timezone.utc)


def test_to_utc_aware_none_returns_none():
    assert to_utc_aware(None) is None


# ----------------------------------------------------------------------
# 2. Legacy MongoDB timestamps (naive) subtract cleanly with aware utcnow
# ----------------------------------------------------------------------

def test_legacy_naive_timestamp_subtracts_against_aware_utcnow():
    """The exact Heroku failure: a legacy naive 'started' subtracted against
    an aware utcnow() must no longer raise."""
    legacy_started_naive = datetime(2026, 1, 1, 0, 0, 0)  # naive, as motor did
    started = to_utc_aware(legacy_started_naive)
    now = utcnow()  # aware
    elapsed = (now - started).total_seconds()
    assert elapsed > 0  # no TypeError; the subtraction works


def test_aware_started_subtracts_against_aware_utcnow():
    aware_started = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
    started = to_utc_aware(aware_started)
    now = utcnow()
    elapsed = (now - started).total_seconds()
    assert elapsed > 0


# ----------------------------------------------------------------------
# 3. Cooldown calculation remains accurate (no behavior change)
# ----------------------------------------------------------------------

def test_cooldown_calculation_unchanged_with_legacy_naive():
    """The cooldown math must produce the same result whether 'started' is
    naive (legacy) or aware (new writes) - the coercion must not shift it."""
    cooldown = 15.0
    # Started 10 seconds ago.
    started_aware = utcnow() - timedelta(seconds=10)
    # The same instant as a naive legacy timestamp (motor pre-tz_aware).
    started_naive = started_aware.replace(tzinfo=None)

    elapsed_aware = (utcnow() - to_utc_aware(started_aware)).total_seconds()
    elapsed_naive = (utcnow() - to_utc_aware(started_naive)).total_seconds()

    # Both must be ~10s; the naive path must not be off by the local UTC
    # offset (which would happen if we wrongly used astimezone on naive).
    assert abs(elapsed_aware - elapsed_naive) < 1.0
    assert 9.0 < elapsed_naive < 11.0
    # Within cooldown -> not yet allowed.
    assert elapsed_naive < cooldown


def test_cooldown_elapsed_allows_start():
    cooldown = 15.0
    started = to_utc_aware(utcnow() - timedelta(seconds=cooldown + 5))
    elapsed = (utcnow() - started).total_seconds()
    assert elapsed >= cooldown  # allowed


# ----------------------------------------------------------------------
# 4. _precheck cooldown behavior (end-to-end, in-memory repos)
# ----------------------------------------------------------------------

from app.config import Config
from app.jobs.manager import JobCooldownError, ActiveJobError
from fakes import FakeRepos


def _make_job_doc(user_id, *, created_at, status="completed"):
    """A completed job record as it would be read back from MongoDB."""
    return {
        "job_id": "j1",
        "user_id": user_id,
        "status": status,
        "created_at": created_at,
    }


class LegacyRepos(FakeRepos):
    """FakeRepos variant that returns a scripted 'latest completed job' so
    _precheck's cooldown branch can be exercised with a chosen created_at."""

    def __init__(self, latest=None, active=None):
        super().__init__()
        self._latest = latest
        self._active = active

    async def get_active_job(self, user_id):
        return self._active

    async def get_latest_completed_job(self, user_id):
        return self._latest


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _make_manager(repos):
    """Build a JobManager with the minimum deps _precheck needs."""
    from app.jobs.manager import JobManager
    from fakes import make_config

    cfg = make_config(JOB_START_COOLDOWN_SECONDS=15)

    class _Sessions:
        pass

    class _Wf:
        pass

    class _Bot:
        pass

    from app.monitoring.activity import ActivityLogger

    return JobManager(
        cfg, repos, _Sessions(), _Wf(), _Bot(),
        activity=ActivityLogger(_Bot(), None),
    )


def test_precheck_passes_when_no_prior_job():
    repos = LegacyRepos(latest=None, active=None)
    mgr = _make_manager(repos)
    _run(mgr._precheck(111))  # no exception


def test_precheck_raises_cooldown_with_legacy_naive_created_at():
    """The reported Heroku crash: a legacy naive created_at. After the fix
    _precheck must raise JobCooldownError (the intended cooldown), NOT
    TypeError."""
    repos = LegacyRepos(
        latest=_make_job_doc(111, created_at=datetime.utcnow() - timedelta(seconds=3)),
        active=None,
    )
    mgr = _make_manager(repos)
    with pytest.raises(JobCooldownError) as exc_info:
        _run(mgr._precheck(111))
    # The remaining cooldown is roughly (15 - 3) seconds.
    assert 10 <= exc_info.value.seconds <= 13


def test_precheck_raises_cooldown_with_aware_created_at():
    repos = LegacyRepos(
        latest=_make_job_doc(111, created_at=utcnow() - timedelta(seconds=3)),
        active=None,
    )
    mgr = _make_manager(repos)
    with pytest.raises(JobCooldownError):
        _run(mgr._precheck(111))


def test_precheck_passes_when_cooldown_elapsed_with_legacy_naive():
    repos = LegacyRepos(
        latest=_make_job_doc(111, created_at=datetime.utcnow() - timedelta(seconds=30)),
        active=None,
    )
    mgr = _make_manager(repos)
    _run(mgr._precheck(111))  # cooldown elapsed -> no exception


def test_precheck_active_job_takes_precedence():
    repos = LegacyRepos(
        latest=None,
        active=_make_job_doc(111, created_at=utcnow(), status="running"),
    )
    mgr = _make_manager(repos)
    with pytest.raises(ActiveJobError):
        _run(mgr._precheck(111))


# ----------------------------------------------------------------------
# 5. get_pending_login expiry comparison (naive legacy expires_at)
# ----------------------------------------------------------------------

def test_get_pending_login_expires_naive_legacy_without_error():
    """get_pending_login compares expires_at < utcnow(). A legacy naive
    expires_at must not raise TypeError."""
    repos = LegacyRepos()
    # Insert a pending login whose expires_at is naive and in the past.
    repos.pending_logins[111] = {
        "user_id": 111,
        "phone": "+919876543210",
        "phone_code_hash": "h",
        "step": "otp",
        "delivery": "app",
        "created_at": datetime.utcnow() - timedelta(seconds=700),
        "expires_at": datetime.utcnow() - timedelta(seconds=60),  # naive, expired
    }
    doc = _run(repos.get_pending_login(111))
    assert doc is None  # expired -> cleared
    assert 111 not in repos.pending_logins


def test_get_pending_login_naive_not_yet_expired_returns_doc():
    repos = LegacyRepos()
    repos.pending_logins[111] = {
        "user_id": 111,
        "phone": "+919876543210",
        "phone_code_hash": "h",
        "step": "otp",
        "delivery": "app",
        "created_at": datetime.utcnow(),
        "expires_at": datetime.utcnow() + timedelta(seconds=300),  # naive, future
    }
    doc = _run(repos.get_pending_login(111))
    assert doc is not None
    assert doc["user_id"] == 111


def test_get_pending_login_aware_expires_handled():
    repos = LegacyRepos()
    repos.pending_logins[111] = {
        "user_id": 111,
        "phone": "+919876543210",
        "phone_code_hash": "h",
        "step": "otp",
        "delivery": "app",
        "created_at": utcnow() - timedelta(seconds=700),
        "expires_at": utcnow() - timedelta(seconds=60),  # aware, expired
    }
    doc = _run(repos.get_pending_login(111))
    assert doc is None


# ----------------------------------------------------------------------
# 6. Datetime comparisons across the project (mixed naive/aware safety)
# ----------------------------------------------------------------------

def test_mixed_naive_aware_comparison_via_coercion():
    """Any code that subtracts a Mongo datetime against utcnow() must go
    through to_utc_aware; verify the pattern resolves the mixed case."""
    naive_past = datetime(2026, 1, 1, 0, 0, 0)
    aware_now = utcnow()
    # Without coercion this raises; with it, it works.
    elapsed = (aware_now - to_utc_aware(naive_past)).total_seconds()
    assert elapsed > 0
