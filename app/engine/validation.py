"""Pair validation before a scan/job is started.

The parser already enforces syntax and duplicates while adding pairs; this
module performs the final consistency check when the user presses DONE,
including detection of conflicting / overlapping replacement pairs.

Detecting conflicts does not disable the deterministic engine: overlapping
matches are always resolved deterministically (longest match wins, then pair
order). Conflicts are surfaced so the user can make an informed choice.
"""
from __future__ import annotations

from typing import List, Tuple

from app.engine.parser import ParseIssue, Pair


def validate_pairs(pairs: List[Pair], *, max_value_length: int = 512) -> Tuple[
    List[ParseIssue], List[ParseIssue]
]:
    """Validate a full pair set.

    Returns (errors, warnings). Empty OLD/NEW values and duplicate OLD values
    are hard errors; identical OLD/NEW pairs and overlapping OLD values are
    warnings shown on the review screen.
    """
    errors: List[ParseIssue] = []
    warnings: List[ParseIssue] = []

    for index, pair in enumerate(pairs):
        if not pair.old.strip():
            errors.append(ParseIssue("empty_old", detail=f"pair {index + 1}", ref=index))
        if not pair.new.strip():
            errors.append(ParseIssue("empty_new", detail=f"pair {index + 1}", ref=index))
        if len(pair.old) > max_value_length or len(pair.new) > max_value_length:
            errors.append(ParseIssue("value_too_long", detail=f"pair {index + 1}", ref=index))
        if pair.old.strip() and pair.new.strip() and pair.key == pair.new.strip().casefold():
            warnings.append(ParseIssue("identical_values", detail=f"pair {index + 1}", ref=index))

    # Duplicate OLD values (case-insensitive) block the job.
    seen: dict = {}
    for index, pair in enumerate(pairs):
        if pair.key in seen:
            errors.append(
                ParseIssue(
                    "duplicate_old",
                    detail=f"pair {index + 1}",
                    ref=seen[pair.key],
                )
            )
        else:
            seen[pair.key] = index

    # Overlapping OLD values: one OLD being a substring of another. The engine
    # resolves these deterministically, so they are warnings, not errors.
    reported: set = set()
    for i, a in enumerate(pairs):
        for j, b in enumerate(pairs):
            if i == j or not a.old or not b.old:
                continue
            if len(a.key) < len(b.key) and a.key in b.key and (i, j) not in reported:
                reported.add((i, j))
                warnings.append(
                    ParseIssue(
                        "overlapping_olds",
                        detail=f"pair {i + 1} / {j + 1}",
                        ref=j,
                    )
                )

    return errors, warnings
