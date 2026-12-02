"""Pair validation tests (duplicate/conflict detection before scanning)."""
from __future__ import annotations

from app.engine.parser import Pair
from app.engine.validation import validate_pairs


def test_valid_pairs_pass():
    errors, warnings = validate_pairs([Pair("old.com", "new.com"), Pair("@a", "@b")])
    assert not errors
    assert not warnings


def test_empty_values_are_errors():
    errors, _ = validate_pairs([Pair("", "new"), Pair("old", "")])
    codes = {issue.code for issue in errors}
    assert "empty_old" in codes and "empty_new" in codes


def test_duplicates_are_errors():
    errors, _ = validate_pairs([Pair("same", "x"), Pair("SAME", "y")])
    assert any(issue.code == "duplicate_old" for issue in errors)


def test_identical_values_warn():
    _, warnings = validate_pairs([Pair("same", "same")])
    assert any(issue.code == "identical_values" for issue in warnings)


def test_substring_overlap_warns():
    _, warnings = validate_pairs([Pair("old", "new"), Pair("oldwebsite.com", "site.io")])
    assert any(issue.code == "overlapping_olds" for issue in warnings)


def test_too_long_values_are_errors():
    errors, _ = validate_pairs([Pair("x" * 600, "ok")], max_value_length=512)
    assert any(issue.code == "value_too_long" for issue in errors)
