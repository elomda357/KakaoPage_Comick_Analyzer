"""Text normalization, Unicode cleanup, and KakaoPage edition-tag helpers."""

from __future__ import annotations

import re
import unicodedata
from typing import Iterable

# Common edition / format markers appended to KakaoPage titles
_EDITION_BRACKET_PATTERNS = [
    r"\[[^\]]*(?:완전판|개정판|단행본|연재|완결|웹툰|컬러판|스크롤|무삭제|19세|15세|외전|특별판|리마스터|합본|체험판|선공개|독점|오리지널|초판|개정|애장판|소장판|e북|전자책)[^\]]*\]",
    r"\([^\)]*(?:완전판|개정판|단행본|연재|완결|웹툰|컬러판|스크롤|무삭제|19세|15세|외전|특별판|리마스터|합본|체험판|선공개|독점|오리지널|Book Version|Comic|Webtoon|Novel|Official|Uncensored|Mature)[^\)]*\)",
]
_COMPILED_EDITION_PATTERNS = [re.compile(p, re.IGNORECASE) for p in _EDITION_BRACKET_PATTERNS]

# Punctuation & symbols removed in deep normalization (preserving Korean Hangul, Hanja, Kana, Latin, digits)
_NON_ALNUM_PATTERN = re.compile(r"[^\w\uAC00-\uD7A3\u3131-\u318E\u3040-\u30FF\u4E00-\u9FFF]+", re.UNICODE)
_WHITESPACE_PATTERN = re.compile(r"\s+")
_KOREAN_CHAR_PATTERN = re.compile(r"[\uAC00-\uD7A3\u3131-\u318E]")
_QUOTE_BRACKET_TRIM_PATTERN = re.compile(r"^[\s\"'‘’“”《》〈〉『』「」<>]+|[\s\"'‘’“”《》〈〉『』「」<>]+$")


def clean_whitespace(text: str) -> str:
    """Apply Unicode NFKC normalization and collapse internal whitespace."""
    if not text:
        return ""
    normalized = unicodedata.normalize("NFKC", text)
    return _WHITESPACE_PATTERN.sub(" ", normalized).strip()


def strip_edition_tags(title: str) -> str:
    """Remove KakaoPage/Comick edition markers like [19세 완전판], [단행본], [개정판]."""
    cleaned = clean_whitespace(title)
    if not cleaned:
        return ""
    prev = None
    while prev != cleaned:
        prev = cleaned
        for pattern in _COMPILED_EDITION_PATTERNS:
            cleaned = pattern.sub(" ", cleaned)
        cleaned = clean_whitespace(cleaned)
    cleaned = _QUOTE_BRACKET_TRIM_PATTERN.sub("", cleaned).strip()
    return cleaned or clean_whitespace(title)


def normalize_basic(title: str) -> str:
    """Case-fold and normalize spaces/hyphens while retaining word boundaries."""
    cleaned = clean_whitespace(title).lower()
    cleaned = cleaned.replace("·", " ").replace("ㆍ", " ").replace("–", "-").replace("—", "-")
    cleaned = cleaned.replace("-", " ").replace("_", " ")
    cleaned = _WHITESPACE_PATTERN.sub(" ", cleaned).strip()
    return cleaned


def normalize_strict(title: str) -> str:
    """Deep normalization stripping spaces, hyphens, underscores, and all punctuation."""
    cleaned = clean_whitespace(title).lower()
    cleaned = _NON_ALNUM_PATTERN.sub("", cleaned)
    cleaned = cleaned.replace("_", "")
    return cleaned


def normalize_without_edition(title: str) -> str:
    """Deep normalization after stripping edition tags."""
    return normalize_strict(strip_edition_tags(title))


def extract_primary_subtitle_head(title: str) -> str:
    """If a title contains a clear subtitle separator (e.g. 'Title : Subtitle'), return the main head."""
    base = strip_edition_tags(title)
    for sep in (" : ", ": ", " - ", " – ", " — ", " ~ "):
        if sep in base:
            head = base.split(sep, 1)[0].strip()
            if len(head) >= 3:
                return head
    return base


def contains_korean(text: str) -> bool:
    return bool(text and _KOREAN_CHAR_PATTERN.search(text))


def build_search_queries(korean_title: str, alternative_titles: Iterable[str] = ()) -> list[str]:
    """Generate ordered, deduplicated search queries for a KakaoPage title."""
    candidates: list[str] = []

    def _add(q: str) -> None:
        q_clean = clean_whitespace(q)
        if q_clean and q_clean not in candidates:
            candidates.append(q_clean)

    raw = clean_whitespace(korean_title)
    stripped = strip_edition_tags(raw)

    # Prefer edition-stripped Korean title first if edition brackets existed (e.g. [19세 완전판]),
    # because Comick usually indexes the canonical title, then fall back to raw title.
    if stripped and stripped != raw:
        _add(stripped)
        _add(raw)
    else:
        _add(raw)

    head = extract_primary_subtitle_head(stripped or raw)
    if head and head != stripped and head != raw and len(head) >= 4:
        _add(head)

    for alt in alternative_titles:
        _add(alt)

    return candidates
