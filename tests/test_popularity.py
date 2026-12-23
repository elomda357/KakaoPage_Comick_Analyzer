"""Unit tests for Korean and numeric view-count parsing."""

import pytest

from src.kakao.popularity import format_korean_views, parse_view_count


@pytest.mark.parametrize(
    ("raw_input", "expected_int"),
    [
        ("1만", 10_000),
        ("2.5만", 25_000),
        ("10만", 100_000),
        ("1천", 1_000),
        ("3.2천", 3_200),
        ("100만", 1_000_000),
        ("12.5만", 125_000),
        ("1.5억", 150_000_000),
        ("1억 2,500만", 125_000_000),
        ("2만 5천", 25_000),
        ("  1,234,567  ", 1_234_567),
        ("조회수 57.4만", 574_000),
        ("13.056 million", 13_056_000),
        ("208K", 208_000),
        ("1.2M", 1_200_000),
        (797075299, 797_075_299),
        (0, 0),
        (4567.0, 4_567),
    ],
)
def test_parse_view_count_valid(raw_input, expected_int):
    raw_str, parsed = parse_view_count(raw_input)
    assert parsed == expected_int
    assert raw_str is not None


@pytest.mark.parametrize(
    "missing_input",
    [None, "", "   ", "-", "--", "N/A", "없음", "비공개", -50, float("nan"), float("inf"), True, False, "unknown text"],
)
def test_parse_view_count_missing_never_fabricated(missing_input):
    _raw, parsed = parse_view_count(missing_input)
    assert parsed is None


def test_parse_view_count_preserves_original_string():
    raw, val = parse_view_count("12.5만")
    assert raw == "12.5만"
    assert val == 125_000


def test_format_korean_views():
    assert format_korean_views(None) == ""
    assert format_korean_views(750) == "750"
    assert format_korean_views(125_000) == "12.5만"
    assert format_korean_views(797_075_299) == "7.97억"
