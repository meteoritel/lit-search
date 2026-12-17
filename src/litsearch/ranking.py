"""Ranking domain module."""

from __future__ import annotations

import functools
import math
import re
from dataclasses import dataclass, replace
from typing import Any, Callable

from .merge import norm_doi, norm_title
from .models import (
    ANCILLARY_FACTOR,
    BM25_B,
    BM25_K1,
    RRF_K,
    TITLE_WEIGHT,
    FilterStats,
    QueryPlan,
    Record,
    UsageError,
)


def _validate_term_groups(groups: Any, name: str) -> None:
    if not isinstance(groups, list) or any(
        not isinstance(group, list)
        or not group
        or any(not isinstance(term, str) or not term.strip() for term in group)
        for group in groups
    ):
        raise UsageError(f"{name} 必须是非空字符串组的数组")


def _normalize_concepts(groups: list[list[str]]) -> list[list[str]]:
    return [
        list(group)
        for group in dict.fromkeys(tuple(dict.fromkeys(term.strip() for term in group)) for group in groups)
    ]


def _split_groups(spec: str) -> list[list[str]]:
    """'a1,a2;a3,a4' -> [['a1','a2'], ['a3','a4']]。"""
    groups: list[list[str]] = []
    for group in spec.split(";"):
        terms = [t.strip().lower() for t in group.split(",") if t.strip()]
        if terms:
            groups.append(terms)
    return groups


def _split_or(spec: str) -> list[str]:
    return [t.strip().lower() for t in spec.split(",") if t.strip()]


_WORD_SPLIT_RE = re.compile(r"\W+", re.UNICODE)


def _normalize_text(text: str) -> str:
    return _WORD_SPLIT_RE.sub(" ", text.lower()).strip()


@functools.lru_cache(maxsize=2048)
def _compile_term(term: str) -> re.Pattern[str] | None:
    """把单个检索词编译成匹配模式。

    - 不加修饰：词首前缀匹配。'protist' 命中 protists，'sea' 不命中
      research / disease / increase（这些 'sea' 出现在词中而非词首）。
    - '=词'   ：整词（或整短语）精确匹配。短词、易混词用这个，如 '=sea'
      只命中独立的 sea，不命中 seasonality / seawater。
    - '*词*'  ：任意位置子串匹配。生物学的复合词
      （cyanobacteria、bacterioplankton）需要它。
    - 含非 ASCII（中文等无空格文本）：退回子串匹配。
    """
    raw = term.strip().lower()
    if not raw:
        return None
    if not raw.isascii():
        return re.compile(re.escape(raw))
    if raw.startswith("*") and raw.endswith("*") and len(raw) > 2:
        body = _normalize_text(raw.strip("*"))
        return re.compile(re.escape(body)) if body else None
    exact = raw.startswith("=")
    if exact:
        raw = raw[1:]
    body = _normalize_text(raw)
    if not body:
        return None
    return re.compile(r"(?<!\w)" + re.escape(body) + (r"(?!\w)" if exact else r"\w*"))


def _term_hits(term: str, normalized: str) -> bool:
    pattern = _compile_term(term)
    return pattern is not None and pattern.search(normalized) is not None


def _record_text(rec: Record) -> str:
    return f"{rec.title or ''} {rec.abstract or ''}"


def _split_field_term(term: str) -> tuple[str, str]:
    scope, separator, body = term.partition(":")
    return (scope, body) if separator and scope in {"title", "abstract"} else ("any", term)


def _text_fields(record: Record) -> dict[str, str]:
    return {
        "title": _normalize_text(record.title or ""),
        "abstract": _normalize_text(record.abstract or ""),
        "any": _normalize_text(_record_text(record)),
    }


def _field_hits(term: str, texts: dict[str, str]) -> bool:
    scope, body = _split_field_term(term)
    return _term_hits(body, texts[scope])


def _group_indices(groups: list[list[str]], matches_term: Callable[[str], bool]) -> list[int]:
    return [index for index, group in enumerate(groups, 1) if any(matches_term(term) for term in group)]


@dataclass(slots=True)
class _ThemeFilterResult:
    passed_require: list[int]
    passed_exclude: list[int]
    stats: FilterStats
    abstract_missing: int
    abstract_missing_failed_require: int


def _theme_filter(
    records: list[Record], require_groups: list[list[str]], exclude_terms: list[str]
) -> _ThemeFilterResult:
    stats = FilterStats(before=len(records), per_group=[0] * len(require_groups))
    if not require_groups and not exclude_terms:
        stats.passed_exclude = stats.after = len(records)
        positions = list(range(len(records)))
        return _ThemeFilterResult(positions, positions, stats, sum(not r.abstract for r in records), 0)
    passed = []
    passed_exclude = []
    missing = missing_failed = 0
    for position, record in enumerate(records):
        text = _text_fields(record)
        if any(_field_hits(term, text) for term in exclude_terms):
            stats.excluded += 1
            continue
        passed_exclude.append(position)
        missing += not record.abstract
        groups = _group_indices(require_groups, lambda term: _field_hits(term, text))
        for index in groups:
            stats.per_group[index - 1] += 1
        if len(groups) == len(require_groups):
            passed.append(position)
        else:
            missing_failed += not record.abstract
    stats.after = len(passed)
    stats.passed_exclude = len(passed_exclude)
    return _ThemeFilterResult(passed, passed_exclude, stats, missing, missing_failed)


def apply_filters(
    records: list[Record], require_groups: list[list[str]], exclude_terms: list[str]
) -> tuple[list[Record], FilterStats]:
    """在排除规则后的同一集合上计算各 require 组的独立保留量。"""
    result = _theme_filter(records, require_groups, exclude_terms)
    return [records[position] for position in result.passed_require], result.stats


def _is_ancillary(record: Record) -> bool:
    title = _normalize_text(record.title or "")
    return title.startswith(
        (
            "supplementary material",
            "reply on rc",
            "faculty opinions recommendation",
            "comment on ",
        )
    )


def _sort_key(sort: str) -> Callable[[Record], tuple]:
    if sort == "year":
        return lambda r: (r.year or 0, r.citation_count or 0)
    if sort == "relevance":
        # 缺少来源相关分的记录排到后段，内部按被引。
        def key(r: Record) -> tuple:
            if r.relevance_score is not None:
                return (1, r.relevance_score)
            return (0, r.citation_count or 0)

        return key
    return lambda r: (r.citation_count or 0, r.year or 0)


def sort_records(records: list[Record], sort: str) -> list[Record]:
    return sorted(records, key=_sort_key(sort), reverse=True)


def _ranking_groups(plan: QueryPlan) -> list[list[str]]:
    if plan.concepts:
        return plan.concepts
    if plan.require:
        return plan.require
    stopwords = {"and", "or", "not", "the", "of", "in", "for", "on", "a", "an", "with"}
    terms = dict.fromkeys(_normalize_text(" ".join(plan.queries)).split())
    return [[term] for term in terms if term not in stopwords]


def _lexical_scores(records: list[Record], groups: list[list[str]]) -> tuple[list[float], list[dict]]:
    texts = [_text_fields(record) for record in records]
    lengths = [{field: len(text[field].split()) for field in ("title", "abstract")} for text in texts]
    averages = {
        field: sum(length[field] for length in lengths) / len(records) or 1.0
        for field in ("title", "abstract")
    }
    scores = [0.0] * len(records)
    evidence: list[dict] = [{"matched_groups": []} for _ in records]
    for group in groups:
        group_scores = [0.0] * len(records)
        matched: list[dict[str, list[str]]] = [{} for _ in records]
        for term in dict.fromkeys(group):
            scope, body = _split_field_term(term)
            pattern = _compile_term(body)
            if pattern is None:
                continue
            term_fields = (scope,) if scope != "any" else ("title", "abstract")
            frequencies = [
                {field: len(pattern.findall(text[field])) for field in term_fields} for text in texts
            ]
            df = sum(any(counts.values()) for counts in frequencies)
            idf = math.log1p((len(records) - df + 0.5) / (df + 0.5))
            for index, counts in enumerate(frequencies):
                score = 0.0
                for field_name, count in counts.items():
                    if not count:
                        continue
                    normalization = 1 - BM25_B + BM25_B * lengths[index][field_name] / averages[field_name]
                    weight = TITLE_WEIGHT if field_name == "title" else 1.0
                    score += weight * idf * count * (BM25_K1 + 1) / (count + BM25_K1 * normalization)
                    matched[index].setdefault(field_name, []).append(term)
                group_scores[index] = max(group_scores[index], score)
        for index, score in enumerate(group_scores):
            scores[index] += score
            if matched[index]:
                evidence[index]["matched_groups"].append(matched[index])
    return scores, evidence


def _ranked_records(records: list[Record], plan: QueryPlan) -> list[tuple[int, Record]]:
    if not records or plan.sort not in {"rrf", "bm25", "hybrid"}:
        basic_key = _sort_key(plan.sort)
        return sorted(enumerate(records), key=lambda item: basic_key(item[1]), reverse=True)
    groups = _ranking_groups(plan)
    lexical, evidence = _lexical_scores(records, groups)
    rrf = []
    for record in records:
        ranks: dict[tuple[str, str], int] = {}
        for hit in record.retrieval_hits:
            key = (hit["source"], hit["query"])
            ranks[key] = min(ranks.get(key, hit["rank"]), hit["rank"])
        rrf.append(sum(1 / (RRF_K + rank) for rank in ranks.values()))
    scores = rrf if plan.sort == "rrf" else lexical
    if plan.sort == "hybrid":
        scores = [0.0] * len(records)
        for values in (rrf, lexical):
            # 并列值共享名次，避免输入顺序产生额外相关性证据。
            rank_by_score = {
                value: index + 1 for index, value in enumerate(sorted(set(values), reverse=True))
            }
            for index, value in enumerate(values):
                if value > 0:
                    scores[index] += 1 / (RRF_K + rank_by_score[value])
    ranked = []
    for index, record in enumerate(records):
        flags = ["ancillary"] if _is_ancillary(record) else []
        details = {
            **evidence[index],
            "rrf": rrf[index],
            "bm25": lexical[index],
            "abstract_missing": not bool(record.abstract),
            "record_flags": flags,
        }
        coverage = len(evidence[index]["matched_groups"]) / len(groups) if groups else 1.0
        details["concept_coverage"] = coverage
        score = scores[index] if plan.sort == "rrf" else scores[index] * coverage
        score = score * ANCILLARY_FACTOR if flags else score
        ranked.append((index, replace(record, ranking_score=score, ranking_evidence=details)))

    def ranking_key(item: tuple[int, Record]) -> tuple:
        record = item[1]
        return (
            -(record.ranking_score or 0),
            -(record.citation_count or 0),
            norm_doi(record.doi) or record.source_id or norm_title(record.title) or "",
        )

    return sorted(ranked, key=ranking_key)


def _rank_and_limit(records: list[Record], plan: QueryPlan) -> tuple[list[tuple[int, Record]], int]:
    ordered = _ranked_records(records, plan)
    if plan.max_results is None:
        return ordered, 0
    return ordered, max(0, len(ordered) - plan.max_results)


def _add_retrieval_hit(record: Record, query: str, rank: int) -> None:
    record.retrieval_hits.append(
        {"source": record.source, "query": query, "rank": rank, "score": record.relevance_score}
    )
