"""Cross-platform duplicate work detection preserving every platform-specific source record.

Identifies when the same Korean comic/webtoon appears across multiple platforms (e.g.
KakaoPage + Naver Series + MrBlue + Kakao Webtoon) using:
1. Shared Kakao ecosystem series IDs (`kakao_page` <-> `kakao_webtoon`).
2. Exact normalized original Korean title & edition-tag-stripped Korean title.
3. Alternative titles overlap.
4. Original author corroboration boost.
5. Blocked RapidFuzz similarity matching for cross-platform title variations.

Never discards any source listing: assigns a unified `work_id` to confirmed matches and
records uncertain matches separately for manual review in `cross_platform_duplicates.csv`.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Optional

from rapidfuzz import fuzz

from src.core.config import DeduplicationConfig
from src.database.models import CrossPlatformMatch, PlatformTitle
from src.utils.normalization import (
    clean_whitespace,
    normalize_basic,
    normalize_strict,
    normalize_without_edition,
    strip_edition_tags,
)

_AUTHOR_SPLIT_RE = re.compile(r"[,/·ㆍ|()\[\]]+")


def _author_tokens(authors: str) -> set[str]:
    if not authors:
        return set()
    cleaned = clean_whitespace(authors).replace("(원작)", " ").replace("원작", " ")
    tokens: set[str] = set()
    for part in _AUTHOR_SPLIT_RE.split(cleaned):
        tok = normalize_strict(part)
        if len(tok) >= 2:
            tokens.add(tok)
    return tokens


def _shared_authors(a: PlatformTitle, b: PlatformTitle) -> set[str]:
    ta = _author_tokens(a.authors)
    tb = _author_tokens(b.authors)
    if not ta or not tb:
        return set()
    return ta & tb


def _deterministic_work_id(seed_keys: list[str]) -> str:
    digest = hashlib.sha1("|".join(sorted(seed_keys)).encode("utf-8")).hexdigest()[:10].upper()
    return f"W-{digest}"


class _UnionFind:
    def __init__(self, n: int) -> None:
        self.parent = list(range(n))

    def find(self, x: int) -> int:
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            if ra < rb:
                self.parent[rb] = ra
            else:
                self.parent[ra] = rb


@dataclass
class DeduplicationOutcome:
    titles: list[PlatformTitle]
    confirmed_matches: list[CrossPlatformMatch] = field(default_factory=list)
    uncertain_matches: list[CrossPlatformMatch] = field(default_factory=list)
    unified_work_count: int = 0
    work_members: dict[str, list[PlatformTitle]] = field(default_factory=dict)

    @property
    def all_matches(self) -> list[CrossPlatformMatch]:
        return self.confirmed_matches + self.uncertain_matches


class CrossPlatformDeduplicator:
    """Detects duplicate works across distinct platforms while preserving all source listings."""

    def __init__(self, config: Optional[DeduplicationConfig] = None) -> None:
        self.config = config or DeduplicationConfig()

    def _pair_score(self, a: PlatformTitle, b: PlatformTitle) -> tuple[float, str]:
        """Compute cross-platform similarity score (0..100) and human-readable reason."""
        # 1. Exact shared Kakao ecosystem series_id (kakao_page <-> kakao_webtoon migrated hub)
        if (
            {a.platform, b.platform} == {"kakao_page", "kakao_webtoon"}
            and a.platform_title_id == b.platform_title_id
        ):
            return 100.0, "Identical Kakao series_id across KakaoPage & Kakao Webtoon hub"

        a_raw = normalize_basic(a.korean_title)
        b_raw = normalize_basic(b.korean_title)
        if a_raw and a_raw == b_raw:
            return 100.0, "Exact Korean title match"

        a_ed = normalize_without_edition(a.korean_title)
        b_ed = normalize_without_edition(b.korean_title)
        overlap_auth = _shared_authors(a, b)

        if a_ed and a_ed == b_ed:
            if overlap_auth:
                return 99.0, f"Exact normalized/edition-stripped Korean title + author overlap ({', '.join(sorted(overlap_auth)[:3])})"
            # Guard ultra-short 1-2 char titles without author overlap from blindly colliding
            if len(a_ed) <= 2 and a.authors and b.authors and not overlap_auth:
                return 86.0, "Short 2-char Korean title match with differing authors (manual review)"
            return 96.5, "Exact normalized/edition-stripped Korean title match"

        # 2. Alternative title exact overlap
        a_alts = {normalize_without_edition(t) for t in a.alternative_titles if normalize_without_edition(t)}
        b_alts = {normalize_without_edition(t) for t in b.alternative_titles if normalize_without_edition(t)}
        a_all = a_alts | ({a_ed} if a_ed else set())
        b_all = b_alts | ({b_ed} if b_ed else set())
        if a_all & b_all:
            return 96.0, "Alternative title exact match"

        # 3. Fuzzy similarity on edition-stripped Korean titles
        sa = strip_edition_tags(a.korean_title)
        sb = strip_edition_tags(b.korean_title)
        if not sa or not sb:
            return 0.0, ""
        na, nb = normalize_strict(sa), normalize_strict(sb)
        if not na or not nb:
            return 0.0, ""

        ba = normalize_basic(sa)
        bb = normalize_basic(sb)
        shorter_b, longer_b = (ba, bb) if len(ba) <= len(bb) else (bb, ba)
        shorter_n = normalize_strict(shorter_b)
        len_ratio = min(len(na), len(nb)) / max(len(na), len(nb))

        is_prefix_variant = (
            len(shorter_n) >= 4
            and len_ratio >= 0.35
            and longer_b.startswith(shorter_b)
            and len(longer_b) > len(shorter_b)
            and longer_b[len(shorter_b)] in " :-–—/·ㆍ("
        )

        if len_ratio < 0.55 and not is_prefix_variant:
            return 0.0, ""

        ratio = float(fuzz.ratio(na, nb))
        tok_sort = float(fuzz.token_sort_ratio(ba, bb))
        base_score = round((0.65 * ratio) + (0.35 * tok_sort), 2)

        if is_prefix_variant:
            # Word-boundary subtitle/spin-off variant (e.g. "절대군림" vs "절대군림 외전편"):
            # always surface in the Uncertain manual review queue rather than silently merging or missing.
            review_cap = max(self.config.uncertain_review_threshold, self.config.auto_merge_threshold - 2.0)
            prefix_score = min(review_cap, max(base_score, 82.0 + (4.0 if overlap_auth else 0.0)))
            return (
                round(prefix_score, 2),
                f"Prefix/subtitle title variant across platforms (base={base_score:.1f}%, manual review)",
            )

        if overlap_auth and base_score >= 70.0:
            boosted = min(98.0, round(base_score + self.config.author_boost, 2))
            return (
                boosted,
                f"Fuzzy title match ({base_score:.1f}%) corroborated by author overlap ({', '.join(sorted(overlap_auth)[:3])})",
            )

        if base_score >= self.config.uncertain_review_threshold:
            return base_score, f"Fuzzy Korean title similarity ({base_score:.1f}%) across platforms"

        return 0.0, ""

    def deduplicate(self, titles: list[PlatformTitle]) -> DeduplicationOutcome:
        """Assign unified `work_id`s across platforms without deleting any source PlatformTitle."""
        n = len(titles)
        if n == 0:
            return DeduplicationOutcome(titles=[])

        uf = _UnionFind(n)
        pair_records: list[tuple[int, int, float, str, str]] = []
        seen_pairs: set[tuple[int, int]] = set()

        def _evaluate_pair(i: int, j: int) -> None:
            if i == j:
                return
            lo, hi = (i, j) if i < j else (j, i)
            if (lo, hi) in seen_pairs:
                return
            if titles[lo].platform == titles[hi].platform:
                # Only cross-platform comparison creates cross-platform duplicates
                return
            seen_pairs.add((lo, hi))
            score, reason = self._pair_score(titles[lo], titles[hi])
            if score >= self.config.auto_merge_threshold:
                uf.union(lo, hi)
                pair_records.append((lo, hi, score, "Confirmed", reason))
            elif score >= self.config.uncertain_review_threshold:
                pair_records.append((lo, hi, score, "Uncertain", reason))

        # Index 1: Exact normalized edition-stripped Korean title (O(N) exact bucket)
        by_norm: dict[str, list[int]] = {}
        # Index 2: Shared Kakao series_id bucket (kakao_page <-> kakao_webtoon)
        by_kakao_sid: dict[str, list[int]] = {}
        # Index 3: Fast fuzzy candidate blocking by first 2 normalized chars + author tokens
        by_prefix: dict[str, list[int]] = {}
        by_author: dict[str, list[int]] = {}

        for idx, t in enumerate(titles):
            norm = normalize_without_edition(t.korean_title)
            if norm:
                by_norm.setdefault(norm, []).append(idx)
                if len(norm) >= 2:
                    by_prefix.setdefault(norm[:2], []).append(idx)
                if len(norm) >= 4:
                    by_prefix.setdefault(norm[-2:], []).append(idx)
            for alt in t.alternative_titles:
                an = normalize_without_edition(alt)
                if an:
                    by_norm.setdefault(an, []).append(idx)
            if t.platform in ("kakao_page", "kakao_webtoon"):
                by_kakao_sid.setdefault(t.platform_title_id, []).append(idx)
            for tok in _author_tokens(t.authors):
                by_author.setdefault(tok, []).append(idx)

        # Evaluate exact title & Kakao ID buckets first
        for bucket in list(by_norm.values()) + list(by_kakao_sid.values()):
            if len(bucket) < 2:
                continue
            for a_idx in range(len(bucket)):
                for b_idx in range(a_idx + 1, len(bucket)):
                    _evaluate_pair(bucket[a_idx], bucket[b_idx])

        # Evaluate blocked fuzzy candidate buckets (bounded per bucket to stay fast at scale)
        for bucket in list(by_prefix.values()) + list(by_author.values()):
            if len(bucket) < 2 or len(bucket) > 150:
                continue
            for a_idx in range(len(bucket)):
                for b_idx in range(a_idx + 1, len(bucket)):
                    _evaluate_pair(bucket[a_idx], bucket[b_idx])

        # Build deterministic unified work_ids per connected component
        comp_indices: dict[int, list[int]] = {}
        for idx in range(n):
            comp_indices.setdefault(uf.find(idx), []).append(idx)

        work_members: dict[str, list[PlatformTitle]] = {}
        for root, members in comp_indices.items():
            wid = _deterministic_work_id([titles[i].global_key for i in members])
            m_list = [titles[i] for i in members]
            for t in m_list:
                t.work_id = wid
            work_members[wid] = m_list

        confirmed: list[CrossPlatformMatch] = []
        uncertain: list[CrossPlatformMatch] = []
        for lo, hi, score, status, reason in pair_records:
            ta, tb = titles[lo], titles[hi]
            match_obj = CrossPlatformMatch(
                work_id=ta.work_id if status == "Confirmed" else f"REVIEW:{ta.work_id}|{tb.work_id}",
                platform_a=ta.platform,
                title_id_a=ta.platform_title_id,
                title_a=ta.korean_title,
                url_a=ta.title_url,
                authors_a=ta.authors,
                platform_b=tb.platform,
                title_id_b=tb.platform_title_id,
                title_b=tb.korean_title,
                url_b=tb.title_url,
                authors_b=tb.authors,
                similarity_score=score,
                match_status=status,
                match_reason=reason,
            )
            if status == "Confirmed":
                confirmed.append(match_obj)
            else:
                uncertain.append(match_obj)

        confirmed.sort(key=lambda m: (-m.similarity_score, m.title_a))
        uncertain.sort(key=lambda m: (-m.similarity_score, m.title_a))

        return DeduplicationOutcome(
            titles=titles,
            confirmed_matches=confirmed,
            uncertain_matches=uncertain,
            unified_work_count=len(work_members),
            work_members=work_members,
        )
