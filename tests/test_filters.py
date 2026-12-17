"""相关性过滤与排序。"""

from __future__ import annotations

import litsearch
from conftest import make_record


def test_split_groups():
    assert litsearch.ranking._split_groups("a,b;c,d") == [["a", "b"], ["c", "d"]]
    assert litsearch.ranking._split_groups("a") == [["a"]]
    assert litsearch.ranking._split_groups("") == []
    assert litsearch.ranking._split_groups(" A , B ; ; C ") == [["a", "b"], ["c"]]


def test_split_or():
    assert litsearch.ranking._split_or("a, b ,c") == ["a", "b", "c"]
    assert litsearch.ranking._split_or("") == []


def filtered_titles(text, require, exclude=()):
    record = make_record(title=text)
    kept, _ = litsearch.ranking.apply_filters([record], require, list(exclude))
    return [item.title for item in kept]


def test_require_is_or_within_group_and_and_across_groups():
    groups = litsearch.ranking._split_groups("amplicon,asv;protist,bacteria")
    assert filtered_titles("Marine amplicon protist study", groups) == ["Marine amplicon protist study"]
    assert filtered_titles("Marine amplicon only", groups) == []
    assert filtered_titles("protist only", groups) == []


def test_require_is_case_insensitive():
    groups = [["protist"]]
    assert filtered_titles("MARINE PROTIST", groups) == ["MARINE PROTIST"]


def test_exclude_beats_require():
    groups = [["protist"]]
    assert filtered_titles("protist review", groups, ["review"]) == []


def test_empty_filters_match_everything():
    assert filtered_titles("anything", []) == ["anything"]


# --------------------------------------------------------------------------- #
# 匹配语义：归一化 + 词首前缀 + '=词' / '*词*' 修饰
# --------------------------------------------------------------------------- #

def test_punctuation_is_normalized_so_phrases_survive_hyphens():
    """标题写作 'Nucleic Acid-Content'，检索词写作 'nucleic acid content'。"""
    text = "High and Low Nucleic Acid-Content Bacteria in Tibetan Ice Cores"
    assert filtered_titles(text, [["nucleic acid content"]]) == [text]
    assert filtered_titles(text, [["nucleic acid"]]) == [text]


def test_word_initial_prefix_rejects_mid_word_hits():
    """'sea' 不再命中 research / disease / increase 这类词中出现的 sea。"""
    assert filtered_titles("Research on disease increase", [["sea"]]) == []
    assert filtered_titles("Sea surface temperature", [["sea"]]) == ["Sea surface temperature"]
    assert filtered_titles("Seawater bacterioplankton", [["sea"]]) == ["Seawater bacterioplankton"]


def test_default_prefix_still_matches_inflected_forms():
    assert filtered_titles("Protists grazing on bacteria", [["protist"]]) == ["Protists grazing on bacteria"]
    assert filtered_titles("Eukaryotic picoplankton", [["eukaryot"]]) == ["Eukaryotic picoplankton"]


def test_equals_prefix_requires_a_whole_word():
    groups = [["=sea"]]
    assert filtered_titles("Sea surface temperature", groups) == ["Sea surface temperature"]
    assert filtered_titles("Seawater bacterioplankton", groups) == []
    assert filtered_titles("Seasonality of the study area", groups) == []


def test_star_wrapped_term_restores_substring_matching():
    """复合词（cyanobacteria）默认不命中，须显式写 '*bacteria*'。"""
    assert filtered_titles("Cyanobacteria blooms", [["bacteria"]]) == []
    assert filtered_titles("Cyanobacteria blooms", [["*bacteria*"]]) == ["Cyanobacteria blooms"]


def test_exclude_uses_the_same_matching_rules():
    assert filtered_titles("A review of protists", [["protist"]], ["review"]) == []
    assert filtered_titles("Previewing protists", [["protist"]], ["review"]) == ["Previewing protists"]


def test_chinese_terms_fall_back_to_substring():
    assert filtered_titles("海洋细菌的核酸含量", [["海洋"]]) == ["海洋细菌的核酸含量"]
    assert filtered_titles("海洋细菌的核酸含量", [["核酸"]]) == ["海洋细菌的核酸含量"]
    assert filtered_titles("淡水湖泊的细菌", [["海洋"]]) == []


def test_apply_filters_uses_title_and_abstract():
    records = [
        make_record(title="Protist grazing", abstract="marine bacteria"),
        make_record(title="Viral shunt", abstract="coastal waters"),
    ]
    groups = litsearch.ranking._split_groups("protist;bacteria")
    out, _ = litsearch.ranking.apply_filters(records, groups, [])
    assert [r.title for r in out] == ["Protist grazing"]


def test_apply_filters_without_filters_keeps_records_and_stats():
    records = [make_record(title="A")]
    out, stats = litsearch.ranking.apply_filters(records, [], [])
    assert out == records
    assert stats.before == stats.after == 1


def test_apply_filters_reports_per_group_counts_on_the_same_input():
    """每个组都在同一输入集合上单独计数，用来判断是哪一组把结果卡掉的。"""
    records = [
        make_record(title="protist bacteria"),
        make_record(title="protist only"),
        make_record(title="bacteria only"),
        make_record(title="neither"),
    ]
    groups = litsearch.ranking._split_groups("protist;bacteria")
    out, stats = litsearch.ranking.apply_filters(records, groups, [])
    assert [r.title for r in out] == ["protist bacteria"]
    assert stats.before == 4
    assert stats.per_group == [2, 2]     # 各组单独能留 2 条
    assert stats.after == 1              # 取交集后只剩 1 条
    assert stats.passed_exclude == 4


def test_apply_filters_reports_exclude_removals():
    records = [
        make_record(title="protist grazing"),
        make_record(title="protist review"),
    ]
    out, stats = litsearch.ranking.apply_filters(records, [["protist"]], ["review"])
    assert [r.title for r in out] == ["protist grazing"]
    assert stats.excluded == 1
    assert stats.passed_exclude == 1
    assert stats.per_group == [1]        # 排除词先刷掉的，不重复计入组内
    assert stats.after == 1


def test_sort_by_citations():
    low = make_record(title="low", citation_count=1)
    high = make_record(title="high", citation_count=9)
    assert [r.title for r in litsearch.ranking.sort_records([low, high], "citations")] == ["high", "low"]


def test_sort_by_year():
    old = make_record(title="old", year=2001)
    new = make_record(title="new", year=2020)
    assert [r.title for r in litsearch.ranking.sort_records([old, new], "year")] == ["new", "old"]


def test_sort_relevance_puts_unscored_records_last():
    scored = make_record(title="scored", relevance_score=1.0)
    unscored = make_record(title="unscored", relevance_score=None, citation_count=999)
    out = litsearch.ranking.sort_records([unscored, scored], "relevance")
    assert [r.title for r in out] == ["scored", "unscored"]


def test_sort_relevance_orders_unscored_among_themselves_by_citations():
    a = make_record(title="a", relevance_score=None, citation_count=1)
    b = make_record(title="b", relevance_score=None, citation_count=7)
    out = litsearch.ranking.sort_records([a, b], "relevance")
    assert [r.title for r in out] == ["b", "a"]


def test_sort_handles_none_values_without_crashing():
    a = make_record(title="a", citation_count=None, year=None)
    b = make_record(title="b", citation_count=3, year=2020)
    assert [r.title for r in litsearch.ranking.sort_records([a, b], "citations")] == ["b", "a"]
    assert [r.title for r in litsearch.ranking.sort_records([a, b], "year")] == ["b", "a"]


def test_format_authors():
    assert litsearch.render.format_authors([]) == ""
    assert litsearch.render.format_authors(["A"]) == "A"
    assert litsearch.render.format_authors(["A", "B", "C"]) == "A; B; C"
    assert litsearch.render.format_authors(["A", "B", "C", "D"]) == "A et al."
