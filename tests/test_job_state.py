"""Job-state helpers: statuses, report arithmetic, counter merging."""
from __future__ import annotations

from app.jobs.state import (
    ACTIVE_STATUSES,
    PENDING_STATUSES,
    blocks_new_job,
    merge_counters,
    percent,
    skipped_total,
)


def test_active_statuses_block_new_jobs():
    assert blocks_new_job(["scanning"])
    assert blocks_new_job(["running"])
    assert blocks_new_job(["awaiting_confirmation"])
    assert not blocks_new_job(["completed"])
    assert not blocks_new_job(["cancelled", "failed", "interrupted"])
    assert not blocks_new_job([])


def test_pending_statuses_superset():
    assert PENDING_STATUSES == ACTIVE_STATUSES | {"awaiting_confirmation"}


def test_skipped_total_matches_spec_arithmetic():
    # Spec example: scanned 1250, updated 320, failed 20 -> skipped 910
    assert skipped_total(1250, 320, 20) == 910
    assert skipped_total(0, 0, 0) == 0
    assert skipped_total(10, 15, 0) == 0  # defensive: never negative


def test_percent_bounds():
    assert percent(0, 100) == 0
    assert percent(50, 100) == 50
    assert percent(450, 1250) == 36
    assert percent(10, 0) == 0
    assert percent(200, 100) == 100


def test_merge_counters():
    merged = merge_counters(
        {"scanned": 1250, "matched": 340, "unsupported": 12},
        {"processed": 340, "updated": 320, "skipped": 10, "failed": 10},
    )
    assert merged == {
        "scanned": 1250,
        "matched": 340,
        "unsupported": 12,
        "processed": 340,
        "updated": 320,
        "skipped": 10,
        "failed": 10,
    }
