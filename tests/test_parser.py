"""Bulk pair parser tests: multi-pair messages, errors, duplicates, limits."""
from __future__ import annotations

from app.engine.parser import parse_pairs_message


def test_single_pair():
    report = parse_pairs_message("OLD: https://a.com/1\nNEW: https://b.com/1")
    assert report.added_count == 1
    assert report.pairs[0].old == "https://a.com/1"
    assert report.pairs[0].new == "https://b.com/1"
    assert not report.errors


def test_multiple_pairs_one_message():
    text = (
        "OLD: https://oldsite1.com/register?code=111\n"
        "NEW: https://newsite1.com/register?code=222\n"
        "\n"
        "OLD: https://oldsite2.com/register?code=333\n"
        "NEW: https://newsite2.com/register?code=444\n"
        "\n"
        "OLD: https://oldsite3.com/register?code=555\n"
        "NEW: https://newsite3.com/register?code=666"
    )
    report = parse_pairs_message(text)
    assert report.added_count == 3
    assert len(report.pairs) == 3
    assert not report.errors


def test_case_insensitive_prefixes_and_fullwidth_colon():
    text = "old: A\nNEW: B\n\nOld ：  C\nnew: D"
    report = parse_pairs_message(text)
    assert report.added_count == 2
    assert not report.errors


def test_missing_new_is_reported():
    report = parse_pairs_message("OLD: X")
    assert report.added_count == 0
    assert any(issue.code == "missing_new" for issue in report.errors)


def test_second_old_without_new():
    report = parse_pairs_message("OLD: X\nOLD: Y\nNEW: Z")
    assert report.added_count == 1
    assert any(issue.code == "missing_new" for issue in report.errors)
    assert report.pairs[0].old == "Y"


def test_orphan_new():
    report = parse_pairs_message("NEW: only-new")
    assert report.added_count == 0
    assert any(issue.code == "orphan_new" for issue in report.errors)


def test_empty_values_rejected():
    report = parse_pairs_message("OLD: \nNEW: X\n\nOLD: A\nNEW: ")
    assert report.added_count == 0
    codes = {issue.code for issue in report.errors}
    assert "empty_old" in codes and "empty_new" in codes


def test_separator_lines_ignored():
    text = "OLD: A\nNEW: B\n----\n====\nOLD: C\nNEW: D"
    report = parse_pairs_message(text)
    assert report.added_count == 2
    assert not report.errors


def test_unexpected_line_reported():
    text = "OLD: A\nNEW: B\njust a stray line\nOLD: C\nNEW: D"
    report = parse_pairs_message(text)
    assert report.added_count == 2
    assert any(issue.code == "unexpected_line" for issue in report.errors)


def test_duplicate_old_within_message():
    text = "OLD: A\nNEW: B\n\nOLD: a\nNEW: C"
    report = parse_pairs_message(text)
    assert report.added_count == 1
    assert report.pairs[0].new == "B"  # first pair wins, duplicate rejected
    assert any(issue.code == "duplicate_old" for issue in report.errors)


def test_duplicate_against_existing_pairs():
    existing = parse_pairs_message("OLD: A\nNEW: B").pairs
    report = parse_pairs_message("OLD: a\nNEW: C", existing_pairs=existing)
    assert report.added_count == 0
    assert len(report.pairs) == 1
    assert any(issue.code == "duplicate_old" for issue in report.errors)


def test_values_preserved_exactly():
    url = "https://OLD.com/Path?Q=1&lang=en#FRAG"
    text = f"OLD: {url}\nNEW:  https://new.com/x  "
    report = parse_pairs_message(text)
    assert report.pairs[0].old == url
    assert report.pairs[0].new == "https://new.com/x"  # outer paste whitespace stripped


def test_pair_limit_per_message():
    text = "".join(f"OLD: K{i}\nNEW: V{i}\n" for i in range(60))
    report = parse_pairs_message(text, max_pairs_per_message=50, max_total_pairs=100)
    assert report.added_count == 50
    assert any(issue.code == "message_pair_limit" for issue in report.errors)


def test_total_pair_limit():
    existing = parse_pairs_message(
        "".join(f"OLD: E{i}\nNEW: W{i}\n" for i in range(95)),
        max_pairs_per_message=100,
    ).pairs
    text = "".join(f"OLD: N{i}\nNEW: M{i}\n" for i in range(10))
    report = parse_pairs_message(text, existing_pairs=existing, max_total_pairs=100)
    assert report.added_count == 5
    assert any(issue.code == "pair_limit" for issue in report.errors)


def test_value_too_long():
    report = parse_pairs_message(
        f"OLD: {'x' * 600}\nNEW: y", max_value_length=512
    )
    assert report.added_count == 0
    assert any(issue.code == "value_too_long" for issue in report.errors)


def test_identical_values_warns_but_is_added():
    report = parse_pairs_message("OLD: same\nNEW: same")
    assert report.added_count == 1
    assert any(issue.code == "identical_values" for issue in report.warnings)
