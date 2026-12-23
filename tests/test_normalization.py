"""Unit tests for Unicode normalization, edition-tag stripping, and query building."""

from src.utils.normalization import (
    build_search_queries,
    contains_korean,
    extract_primary_subtitle_head,
    normalize_basic,
    normalize_strict,
    strip_edition_tags,
)


def test_strip_edition_tags():
    assert strip_edition_tags("아이는 갖고 싶어 [19세 완전판]") == "아이는 갖고 싶어"
    assert strip_edition_tags("나 혼자만 레벨업 [단행본]") == "나 혼자만 레벨업"
    assert strip_edition_tags("초인X [개정판] [스크롤]") == "초인X"
    assert strip_edition_tags("항룡유회 (연재)") == "항룡유회"
    assert strip_edition_tags("Omniscient Reader's Viewpoint (Book Version)") == "Omniscient Reader's Viewpoint"


def test_normalization_unicode_and_punctuation():
    assert normalize_strict("Solo Leveling: Ragnarok!") == "sololevelingragnarok"
    assert normalize_strict("나 혼자만 레벨업") == normalize_strict("나혼자만레벨업")
    assert normalize_basic("전독시 · 외전") == "전독시 외전"
    assert normalize_strict("ＡＢＣ－１２３") == "abc123"  # NFKC fullwidth -> ASCII


def test_subtitle_head_and_queries():
    assert extract_primary_subtitle_head("전생검신 : 무한의 길") == "전생검신"
    queries = build_search_queries("아이는 갖고 싶어 [19세 완전판]", ["I Want a Baby"])
    assert queries[0] == "아이는 갖고 싶어"
    assert "아이는 갖고 싶어 [19세 완전판]" in queries
    assert "I Want a Baby" in queries
    assert contains_korean("나 혼자만 레벨업")
    assert not contains_korean("Solo Leveling")
