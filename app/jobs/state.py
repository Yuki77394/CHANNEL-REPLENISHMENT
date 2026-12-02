"""Pure job-state helpers (unit testable, no framework imports)."""
from __future__ import annotations

from typing import Dict, Iterable, Set

ACTIVE_STATUSES: Set[str] = {"scanning", "running"}
PENDING_STATUSES: Set[str] = ACTIVE_STATUSES | {"awaiting_confirmation"}


def blocks_new_job(statuses: Iterable[str]) -> bool:
    """A user with any pending/active job cannot start another one."""
    return bool(set(statuses) & PENDING_STATUSES)


def skipped_total(scanned: int, updated: int, failed: int) -> int:
    """Spec arithmetic: scanned = updated + skipped + failed."""
    return max(0, int(scanned) - int(updated) - int(failed))


def percent(processed: int, total: int) -> int:
    if total <= 0:
        return 0
    return max(0, min(100, int(round(processed / total * 100))))


def merge_counters(scan: Dict[str, int], replace: Dict[str, int]) -> Dict[str, int]:
    """Combine scan-phase and replace-phase counters for the final report."""
    return {
        "scanned": int(scan.get("scanned", 0)),
        "matched": int(scan.get("matched", 0)),
        "unsupported": int(scan.get("unsupported", 0)),
        "processed": int(replace.get("processed", 0)),
        "updated": int(replace.get("updated", 0)),
        "skipped": int(replace.get("skipped", 0)),
        "failed": int(replace.get("failed", 0)),
    }


def skipped_breakdown(scan: Dict[str, int], replace: Dict[str, int]) -> Dict[str, int]:
    """Where did the non-updated posts go? Used by the final report."""
    scanned = int(scan.get("scanned", 0))
    matched = int(scan.get("matched", 0))
    unsupported = int(scan.get("unsupported", 0))
    processed = int(replace.get("processed", 0))
    updated = int(replace.get("updated", 0))
    replace_skipped = int(replace.get("skipped", 0))
    failed = int(replace.get("failed", 0))
    no_match = max(0, scanned - unsupported - matched)
    return {
        "no_match": no_match,
        "unsupported": unsupported,
        "unavailable": max(0, matched - processed),
        "no_change": replace_skipped,
        "failed": failed,
        "updated": updated,
        "_processed_consistency": max(0, updated + failed - processed),
    }
