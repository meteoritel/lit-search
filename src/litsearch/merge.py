"""Merge domain module."""

from __future__ import annotations

import unicodedata
from dataclasses import asdict, replace
from typing import Any, Callable, Iterable

from .models import (
    DOI_PREFIXES,
    MERGE_FILL_FIELDS,
    TITLE_MERGE_MIN_CHARS,
    MergeStats,
    Record,
    UsageError,
)


def norm_title(title: str | None) -> str | None:
    """标题归一化：小写、去掉所有非字母数字。"""
    normalized = "".join(
        char for char in unicodedata.normalize("NFKC", title or "").casefold() if char.isalnum()
    )
    return normalized or None


def norm_doi(doi: str | None) -> str | None:
    """DOI 归一化：小写、去掉 URL/前缀。"""
    if not doi:
        return None
    cleaned = doi.strip().lower()
    for prefix in DOI_PREFIXES:
        if cleaned.startswith(prefix):
            cleaned = cleaned[len(prefix) :]
            break
    cleaned = cleaned.strip()
    return cleaned or None


def _is_empty(value: Any) -> bool:
    return value is None or value == "" or value == []


def _wins(a: Record, b: Record) -> bool:
    """被引高者胜；平手时 OpenAlex 优先（跨源被引数不可比）。"""
    ca, cb = a.citation_count or 0, b.citation_count or 0
    if ca != cb:
        return ca > cb
    a_oa = "openalex" in a.sources
    b_oa = "openalex" in b.sources
    if a_oa != b_oa:
        return a_oa
    return True


def _merge_pair(a: Record, b: Record, reason: str) -> Record:
    base, other = (a, b) if _wins(a, b) else (b, a)
    out = replace(base)
    out.authors = list(base.authors)
    out.sources = sorted(set(base.sources) | set(other.sources))
    for name in ("source_ids", "raw_work_types"):
        left, right = getattr(base, name), getattr(other, name)
        setattr(
            out,
            name,
            {
                source: sorted(set(left.get(source, [])) | set(right.get(source, [])))
                for source in left.keys() | right.keys()
            },
        )
    for name in ("doi_aliases", "merge_reasons", "related_dois"):
        setattr(out, name, sorted(set(getattr(base, name)) | set(getattr(other, name))))
    out.merge_reasons = sorted(set(out.merge_reasons) | {reason})
    hits: dict[tuple[str, str], dict[str, Any]] = {}
    for hit in [*base.retrieval_hits, *other.retrieval_hits]:
        key = (hit["source"], hit["query"])
        if key not in hits or hit["rank"] < hits[key]["rank"]:
            hits[key] = dict(hit)
    out.retrieval_hits = [hits[key] for key in sorted(hits)]
    for name in MERGE_FILL_FIELDS:
        if _is_empty(getattr(out, name)) and not _is_empty(getattr(other, name)):
            setattr(out, name, getattr(other, name))
    if not out.authors and other.authors:
        out.authors = list(other.authors)
    if base.abstract:
        out.abstract_source = base.abstract_source or base.source or None
    elif other.abstract:
        out.abstract_source = other.abstract_source or other.source or None
    if out.relevance_score is None:
        out.relevance_score = other.relevance_score
    elif other.relevance_score is not None:
        out.relevance_score = max(out.relevance_score, other.relevance_score)
    return out


def _collapse(
    records: Iterable[Record], keyfn: Callable[[Record], str | None], reason: str
) -> list[Record]:
    """按 key 合并；key 为 None 的记录原样保留（不参与合并）。"""
    merged: dict[str, Record] = {}
    order: list[str] = []
    passthrough: list[Record] = []
    for rec in records:
        key = keyfn(rec)
        if key is None:
            passthrough.append(rec)
            continue
        if key in merged:
            merged[key] = _merge_pair(merged[key], rec, reason)
        else:
            merged[key] = rec
            order.append(key)
    return [merged[k] for k in order] + passthrough


def title_merge_key(rec: Record) -> str | None:
    """标题合并用的键。太短的通用标题返回 None，不参与合并、原样保留。"""
    key = norm_title(rec.title)
    if key is None or len(key) < TITLE_MERGE_MIN_CHARS:
        return None
    return key


def _record_with_provenance(record: Record) -> Record:
    copied = Record(**asdict(record))
    if copied.abstract and not copied.abstract_source:
        copied.abstract_source = copied.source or None
    if copied.source and copied.source_id:
        identifiers = copied.source_ids.setdefault(copied.source, [])
        if copied.source_id not in identifiers:
            identifiers.append(copied.source_id)
    doi = norm_doi(copied.doi)
    if doi and doi not in copied.doi_aliases:
        copied.doi_aliases.append(doi)
    return copied


def merge_records(records: list[Record], policy: str = "title") -> tuple[list[Record], MergeStats]:
    """按 DOI、来源身份去重，并按策略处理标题合并或关联。"""
    stats = MergeStats(total_in=len(records))
    if policy not in ("title", "doi"):
        raise UsageError("merge_policy 必须是 title 或 doi")
    kept = [r for r in records if norm_doi(r.doi) or norm_title(r.title) or (r.source and r.source_id)]
    stats.dropped_no_id = len(records) - len(kept)
    stats.no_doi = sum(1 for r in kept if norm_doi(r.doi) is None)

    pool = [_record_with_provenance(r) for r in kept]
    while True:
        before = len(pool)
        pool = _collapse(pool, lambda r: norm_doi(r.doi), "doi")
        stats.doi_merged += before - len(pool)
        mid = len(pool)
        pool = _collapse(
            pool, lambda r: f"{r.source}:{r.source_id}" if r.source and r.source_id else None, "source_id"
        )
        stats.source_id_merged += mid - len(pool)
        if policy == "title":
            mid = len(pool)
            pool = _collapse(pool, title_merge_key, "title")
            stats.title_merged += mid - len(pool)
        if len(pool) == before:
            break
    stats.total_out = len(pool)
    if policy == "doi":
        by_title: dict[str, list[Record]] = {}
        for record in pool:
            key = title_merge_key(record)
            if key:
                by_title.setdefault(key, []).append(record)
        for group in by_title.values():
            if len(group) < 2:
                continue
            aliases = {doi for record in group for doi in record.doi_aliases}
            for record in group:
                record.related_dois = sorted(set(record.related_dois) | (aliases - set(record.doi_aliases)))
    return pool, stats
