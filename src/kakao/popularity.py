"""Korean and numeric view-count parsing and normalization for KakaoPage."""

from __future__ import annotations

import math
import re
from decimal import Decimal, InvalidOperation
from typing import Any, Optional

# Unit multipliers ordered cleanly for Korean and English notations
_KOREAN_COMPOUND_PATTERN = re.compile(
    r"(?:(?P<eok>\d+(?:\.\d+)?)\s*억)?"
    r"\s*(?:(?P<man>\d+(?:\.\d+)?)\s*만)?"
    r"\s*(?:(?P<cheon>\d+(?:\.\d+)?)\s*천)?"
    r"\s*(?:(?P<baek>\d+(?:\.\d+)?)\s*백)?"
    r"\s*(?:(?P<rest>\d+(?:\.\d+)?))?$"
)

_ENGLISH_UNIT_PATTERN = re.compile(
    r"^(?P<num>\d+(?:\.\d+)?)\s*(?P<unit>billion|bn|b|million|mil|m|thousand|k)$",
    re.IGNORECASE,
)

_PLAIN_NUMBER_PATTERN = re.compile(r"^\d+(?:\.\d+)?$")

# Strip non-metric labels like "조회수", "views", "회", "+", "명" ONLY around the metric value
_DECORATION_PATTERN = re.compile(r"(?:조회수|조회|views?|회|\+|이상)", re.IGNORECASE)

_ENGLISH_MULTIPLIERS = {
    "k": Decimal("1000"),
    "thousand": Decimal("1000"),
    "m": Decimal("1000000"),
    "mil": Decimal("1000000"),
    "million": Decimal("1000000"),
    "b": Decimal("1000000000"),
    "bn": Decimal("1000000000"),
    "billion": Decimal("1000000000"),
}


def parse_view_count(value: Any) -> tuple[Optional[str], Optional[int]]:
    """Normalize a KakaoPage view count into `(view_count_raw, view_count_int)`.

    Supports:
    - Native integers and floats from KakaoPage BFF JSON (e.g. `797075299`)
    - Korean abbreviated & compound units (`1만`, `2.5만`, `10만`, `1천`, `3.2천`, `100만`, `1.5억`, `1억 2,500만`)
    - English abbreviated units (`13.056 million`, `208K`, `1.2M`)
    - Comma-separated numbers & whitespace (`" 1,234,567 "`)
    - Missing / unavailable / negative / non-numeric values -> `(raw_or_none, None)`

    Never fabricates a numeric view count when unavailable.
    """
    if value is None or isinstance(value, bool):
        return None, None

    if isinstance(value, int):
        if value < 0:
            return str(value), None
        return str(value), value

    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value) or value < 0:
            return str(value), None
        return str(int(round(value))), int(round(value))

    raw_str = str(value).strip()
    if not raw_str or raw_str in {"-", "--", "N/A", "n/a", "null", "None", "없음", "비공개"}:
        return (raw_str if raw_str else None), None

    cleaned = raw_str.replace(",", "").replace("_", "")
    cleaned = _DECORATION_PATTERN.sub("", cleaned).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)

    if not cleaned:
        return raw_str, None

    # Reject negative numbers explicitly
    if cleaned.startswith("-"):
        return raw_str, None

    # 1. Plain integer / decimal number (e.g. "125000")
    if _PLAIN_NUMBER_PATTERN.match(cleaned):
        try:
            num = Decimal(cleaned)
            return raw_str, int(num.to_integral_value())
        except InvalidOperation:
            return raw_str, None

    # 2. English unit notation (e.g. "13.056 million", "25.4K", "1.2M")
    en_match = _ENGLISH_UNIT_PATTERN.match(cleaned)
    if en_match:
        try:
            num = Decimal(en_match.group("num"))
            mult = _ENGLISH_MULTIPLIERS[en_match.group("unit").lower()]
            return raw_str, int((num * mult).to_integral_value())
        except (InvalidOperation, KeyError):
            return raw_str, None

    # 3. Korean unit notation (e.g. "1만", "2.5만", "3.2천", "1.5억", "1억 2500만", "2만 5천")
    if any(u in cleaned for u in ("억", "만", "천", "백")):
        ko_match = _KOREAN_COMPOUND_PATTERN.match(cleaned)
        if ko_match and any(ko_match.group(k) is not None for k in ("eok", "man", "cheon", "baek")):
            try:
                total = Decimal("0")
                if ko_match.group("eok") is not None:
                    total += Decimal(ko_match.group("eok")) * Decimal("100000000")
                if ko_match.group("man") is not None:
                    total += Decimal(ko_match.group("man")) * Decimal("10000")
                if ko_match.group("cheon") is not None:
                    total += Decimal(ko_match.group("cheon")) * Decimal("1000")
                if ko_match.group("baek") is not None:
                    total += Decimal(ko_match.group("baek")) * Decimal("100")
                if ko_match.group("rest") is not None:
                    total += Decimal(ko_match.group("rest"))
                return raw_str, int(total.to_integral_value())
            except InvalidOperation:
                return raw_str, None

    return raw_str, None


def format_korean_views(view_count: Optional[int]) -> str:
    """Format an integer view count in readable KakaoPage Korean shorthand (display helper only)."""
    if view_count is None:
        return ""
    if view_count >= 100_000_000:
        return f"{view_count / 100_000_000:.2f}".rstrip("0").rstrip(".") + "억"
    if view_count >= 10_000:
        return f"{view_count / 10_000:.1f}".rstrip("0").rstrip(".") + "만"
    return f"{view_count:,}"
