"""Screening domain module."""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
import math
import re
import unicodedata
from collections import Counter
from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path
from typing import Any, Iterable

from .config import normalize_options, validate_plan, validate_selection
from .http import _redact_credentials, _reject_json_constant
from .merge import norm_doi
from .models import (
    FETCH_SORT_CHOICES,
    RECORD_FIELDS,
    SCHEMA_VERSION,
    SNAPSHOT_SCHEMA_VERSION,
    SORT_CHOICES,
    Candidate,
    Diagnostic,
    EnrichmentStats,
    FilterStats,
    MergeStats,
    QueryExecution,
    QueryPlan,
    Record,
    Report,
    ScreeningRules,
    UsageError,
)
from .providers import PROVIDERS
from .ranking import (
    _compile_term,
    _field_hits,
    _group_indices,
    _is_ancillary,
    _normalize_concepts,
    _rank_and_limit,
    _ranking_groups,
    _split_field_term,
    _term_hits,
    _text_fields,
    _theme_filter,
    _validate_term_groups,
)

_RECORD_TEXT_FIELDS = (
    "doi",
    "title",
    "publication_date",
    "venue",
    "work_type",
    "abstract",
    "open_access_pdf",
    "language",
    "landing_page_url",
    "pdf_url",
    "oa_url",
    "abstract_source",
)
_RECORD_LIST_FIELDS = ("authors", "sources", "doi_aliases", "merge_reasons", "related_dois")
_CAPTURE_COUNT_FIELDS = ("remote_total", "fetched_count", "mapped_count", "returned_count")


@dataclass(slots=True)
class Snapshot:
    records: list[Candidate]
    snapshot_id: str
    plan: QueryPlan | None
    queries: list[dict[str, Any]]
    merge_stats: MergeStats
    diagnostics: list[Diagnostic]
    parent_snapshot_id: str | None = None
    legacy_coverage: dict[str, Any] | None = None
    generated: str = field(default_factory=lambda: _dt.date.today().isoformat())
    abstract_cache: dict[str, str | None] = field(default_factory=dict)

    enrichment: EnrichmentStats = field(default_factory=EnrichmentStats, compare=False)

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> Snapshot:
        return _load_snapshot(payload)[0]

    @property
    def content_version(self) -> str:
        return self.to_dict()["content_version"]

    def screen(self, rules: ScreeningRules | None = None) -> ScreeningResult:
        return _screen_snapshot(self, rules if rules is not None else ScreeningRules())

    def details(
        self,
        rec_ids: list[str],
        *,
        rules: ScreeningRules | None = None,
        page_size: int = 8,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        return self.screen(rules).details(rec_ids, page_size, cursor)

    def enrichment_targets(
        self, rec_ids: list[str], rules: ScreeningRules | None, *, only_bucket_b: bool
    ) -> dict[str, Record]:
        selected = _select_candidates(self, rec_ids)
        rules, plan = _screening_plan(self, rules if rules is not None else ScreeningRules())
        groups = _ranking_groups(plan)
        group_count = len(groups) if _usable_groups(groups) else 0
        targets = {}
        for item in selected:
            record = item.record
            if record.abstract or not norm_doi(record.doi) or not _passes_facets(record, rules):
                continue
            # 缺摘要时，现有的排除命中只能来自标题。摘要规则留给下一次筛选。
            if rules.exclude:
                texts = _text_fields(record)
                if any(_field_hits(term, texts) for term in rules.exclude):
                    continue
            matched = _concept_indices(record, groups) if group_count else []
            if not only_bucket_b or _review_bucket(record, len(matched), group_count)[0] == "B":
                targets[item.rec_id] = replace(record)
        return targets

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "snapshot_schema_version": SNAPSHOT_SCHEMA_VERSION,
            "snapshot_id": self.snapshot_id,
            "parent_snapshot_id": self.parent_snapshot_id,
            "generated": self.generated,
            "plan": _saved_options(self.plan) if self.plan else None,
            "queries": self.queries,
            "merge_stats": asdict(self.merge_stats),
            "diagnostics": [asdict(diagnostic) for diagnostic in self.diagnostics],
            "legacy_coverage": self.legacy_coverage,
            "records": [{"rec_id": item.rec_id, **asdict(item.record)} for item in self.records],
        }
        if self.abstract_cache:
            payload["abstract_cache"] = dict(self.abstract_cache)
        return {**payload, "content_version": _payload_hash(payload)}


def _saved_options(options: QueryPlan | ScreeningRules) -> dict[str, Any]:
    values = asdict(options)
    for key in ("local_text", "has_abstract", "only_a"):
        if not values[key]:
            del values[key]
    return values


def _view_json(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n"


def _payload_hash(payload: dict[str, Any]) -> str:
    # 允许 JSON 对象的键以不同顺序写入。
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _json_count(value: Any) -> bool:
    return type(value) is int and 0 <= value < 2**63


def _json_score(value: Any) -> bool:
    return value is None or type(value) is int or (type(value) is float and math.isfinite(value))


def _strings(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _snapshot_record(row: dict[str, Any], index: int) -> Record:
    if not isinstance(row, dict):
        raise UsageError(f"JSON 候选 {index} 必须是对象")
    required = {"title", "abstract", "relevance_score", "citation_count", "year", "sources", "source_id"}
    if required.difference(row):
        raise UsageError(f"JSON 候选 {index} 缺少记录或排序依赖字段")
    values = {name: row[name] for name in RECORD_FIELDS if name in row}
    invalid = [
        name
        for name in _RECORD_TEXT_FIELDS
        if values.get(name) is not None and not isinstance(values[name], str)
    ]
    for name in _RECORD_LIST_FIELDS:
        if name in values and not _strings(values[name]):
            invalid.append(name)
    for name in ("year", "citation_count"):
        if values[name] is not None and type(values[name]) is not int:
            invalid.append(name)
    for name in ("relevance_score", "ranking_score"):
        if not _json_score(values.get(name)):
            invalid.append(name)
    for name in ("source", "source_id"):
        if name in values and not isinstance(values[name], str):
            invalid.append(name)
    for name in ("raw_work_types", "source_ids"):
        if name in values and (
            not isinstance(values[name], dict)
            or any(not _strings(items) for items in values[name].values())
        ):
            invalid.append(name)
    if "ranking_evidence" in values and not isinstance(values["ranking_evidence"], dict):
        invalid.append("ranking_evidence")
    if values.get("is_open_access") is not None and type(values["is_open_access"]) is not bool:
        invalid.append("is_open_access")
    hits = values.get("retrieval_hits", [])
    if not isinstance(hits, list) or any(
        not isinstance(hit, dict)
        or any(not isinstance(hit.get(name), str) or not hit[name] for name in ("source", "query"))
        or not _json_count(hit.get("rank"))
        or hit["rank"] < 1
        or not _json_score(hit.get("score"))
        for hit in hits
    ):
        invalid.append("retrieval_hits")
    if invalid:
        raise UsageError(f"JSON 候选 {index} 的字段无效：{', '.join(invalid)}")
    return Record(**values)


def _snapshot_diagnostics(values: Any) -> list[Diagnostic]:
    if not isinstance(values, list):
        raise UsageError("JSON diagnostics 必须是数组")
    diagnostics = []
    for entry in values:
        if (
            not isinstance(entry, dict)
            or any(not isinstance(entry.get(key), str) for key in ("code", "message"))
            or any(
                entry.get(key) is not None and not isinstance(entry[key], str)
                for key in ("source", "query", "field")
            )
        ):
            raise UsageError("JSON diagnostics 含无效诊断")
        diagnostics.append(
            Diagnostic(
                entry["code"],
                _redact_credentials(entry["message"]),
                entry.get("source"),
                entry.get("query"),
                entry.get("field"),
            )
        )
    return diagnostics


def _result_plan(filters: dict) -> QueryPlan:
    # schema v1 的来源编译语句只用于追溯，不能作为原始查询词参与排序。
    options = {
        f.name: filters[f.name] for f in fields(QueryPlan) if f.name in filters and f.name != "queries"
    }
    options.setdefault("sources", [])
    options["raw_filter"] = filters.get("oa_filter")
    return normalize_options(QueryPlan(queries=[], **options))


def _legacy_coverage(filters: Any, stats: Any, truncated: Any) -> dict[str, Any]:
    if not isinstance(filters, dict):
        raise UsageError("旧结果的 filters 必须是对象")
    _result_plan(filters)
    if (
        not isinstance(stats, dict)
        or any(not _json_count(stats.get(key)) for key in ("before", "excluded", "passed_exclude", "after"))
        or not isinstance(stats.get("per_group"), list)
        or any(not _json_count(count) for count in stats["per_group"])
        or not _json_count(truncated)
    ):
        raise UsageError("旧结果的 filter_stats 或 truncated 无效")
    return {"filters": filters, "filter_stats": stats, "truncated": truncated}


def _load_snapshot(payload: dict[str, Any]) -> tuple[Snapshot, str | None]:
    if not isinstance(payload, dict):
        raise UsageError("输入 JSON 的顶层必须是对象")
    native = "snapshot_schema_version" in payload
    version_key = "snapshot_schema_version" if native else "schema_version"
    version = SNAPSHOT_SCHEMA_VERSION if native else SCHEMA_VERSION
    if type(payload.get(version_key)) is not int or payload[version_key] != version:
        raise UsageError(f"不支持的 {version_key}，支持版本 {version}")
    rows = payload.get("records" if native else "results")
    queries = payload.get("queries")
    stats = payload.get("merge_stats")
    if not isinstance(rows, list):
        raise UsageError("输入 JSON 缺少 records 或 results 数组")
    if not isinstance(queries, list) or any(
        not isinstance(entry, dict)
        or any(key in entry and not _json_count(entry[key]) for key in _CAPTURE_COUNT_FIELDS[1:])
        or (
            "remote_total" in entry
            and (type(entry["remote_total"]) is not int or entry["remote_total"] < 0)
        )
        or ("stop_reason" in entry and not isinstance(entry["stop_reason"], str))
        for entry in queries
    ):
        raise UsageError("JSON queries 含无效执行统计")
    detailed = all("source" in entry and "query" in entry for entry in queries)
    for entry in queries:
        if detailed:
            if (
                not all(isinstance(entry.get(key), str) for key in ("source", "query", "stop_reason"))
                or not all(_json_count(entry.get(key)) for key in _CAPTURE_COUNT_FIELDS)
                or not isinstance(entry.get("filter_execution", {}), dict)
            ):
                raise UsageError("JSON queries 缺少查询或执行统计")
        elif not isinstance(entry.get("label"), str) or not _json_count(entry.get("total_count")):
            raise UsageError("JSON queries 缺少标签或总数")
    if not isinstance(stats, dict) or not all(
        _json_count(stats.get(key))
        for key in ("total_in", "dropped_no_id", "no_doi", "doi_merged", "title_merged", "total_out")
    ):
        raise UsageError("JSON merge_stats 含无效合并统计")
    if not _json_count(stats.get("source_id_merged", 0)):
        raise UsageError("JSON merge_stats.source_id_merged 无效")
    merge = MergeStats(**{item.name: stats[item.name] for item in fields(MergeStats) if item.name in stats})
    diagnostics = _snapshot_diagnostics(payload.get("diagnostics"))
    generated = payload.get("generated")
    if not isinstance(generated, str):
        raise UsageError("JSON generated 必须是字符串")
    try:
        raw_version = _payload_hash(
            {key: value for key, value in payload.items() if key != "content_version"}
        )
    except (ValueError, TypeError, RecursionError) as exc:
        raise UsageError("输入 JSON 含无效数据") from exc
    plan = None
    parent = None
    cache: dict[str, str | None] = {}
    if native:
        snapshot_id = payload.get("snapshot_id")
        parent = payload.get("parent_snapshot_id")
        if not isinstance(snapshot_id, str) or not re.fullmatch(r"[0-9a-f]{32,64}", snapshot_id):
            raise UsageError("快照身份无效")
        if parent is not None and (
            not isinstance(parent, str) or not re.fullmatch(r"[0-9a-f]{32,64}", parent)
        ):
            raise UsageError("父快照身份无效")
        if payload.get("content_version") != raw_version:
            raise UsageError("快照内容版本与文件内容不一致")
        raw_cache = payload.get("abstract_cache", {})
        if not isinstance(raw_cache, dict) or any(
            not isinstance(doi, str)
            or not doi
            or doi != doi.strip().lower()
            or (abstract is not None and (not isinstance(abstract, str) or not abstract.strip()))
            for doi, abstract in raw_cache.items()
        ):
            raise UsageError("快照 abstract_cache 含无效 DOI 或摘要")
        cache = dict(raw_cache)
        original = payload.get("legacy_coverage")
        legacy = (
            _legacy_coverage(
                original.get("filters"), original.get("filter_stats"), original.get("truncated")
            )
            if isinstance(original, dict)
            else None
        )
        if legacy is None:
            saved_plan = payload.get("plan")
            if not isinstance(saved_plan, dict) or not {"queries", "sources"} <= saved_plan.keys():
                raise UsageError("快照缺少抓取计划")
            plan = validate_plan(
                QueryPlan(
                    **{
                        item.name: saved_plan[item.name]
                        for item in fields(QueryPlan)
                        if item.name in saved_plan
                    }
                )
            )
    else:
        if not _json_count(payload.get("count")) or payload["count"] != len(rows):
            raise UsageError("旧结果的 count 与 results 数量不一致")
        snapshot_id = raw_version
        legacy = _legacy_coverage(
            payload.get("filters"), payload.get("filter_stats"), payload.get("truncated")
        )
    entries = []
    seen: set[str] = set()
    for index, row in enumerate(rows, 1):
        record = _snapshot_record(row, index)
        rec_id = row.get("rec_id") if native else f"r{index}"
        if (
            not isinstance(rec_id, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", rec_id)
            or rec_id in seen
        ):
            raise UsageError(f"快照候选 {index} 的 rec_id 无效或重复")
        seen.add(rec_id)
        entries.append(Candidate(rec_id, record))
    snapshot = Snapshot(
        entries, snapshot_id, plan, queries, merge, diagnostics, parent, legacy, generated, cache
    )
    return snapshot, raw_version if native else None


def _read_snapshot(path: Path) -> tuple[Snapshot, str | None]:
    try:
        with path.open(encoding="utf-8-sig") as stream:
            payload = json.load(stream, parse_constant=_reject_json_constant)
    except (OSError, ValueError, RecursionError) as exc:
        raise UsageError(f"无法读取候选 JSON {path}：{exc}") from exc
    return _load_snapshot(payload)


def _select_candidates(snapshot: Snapshot, rec_ids: list[str]) -> list[Candidate]:
    if not _strings(rec_ids) or not rec_ids or len(set(rec_ids)) != len(rec_ids):
        raise UsageError("需要一个或多个互不重复的记录 ID")
    candidates = {item.rec_id: item for item in snapshot.records}
    for rec_id in rec_ids:
        if rec_id not in candidates:
            raise UsageError(f"快照中没有记录 ID {rec_id!r}")
    return [candidates[rec_id] for rec_id in rec_ids]


def _facet_value(value: str | None) -> str | None:
    normalized = unicodedata.normalize("NFKC", value or "").casefold()
    return " ".join(normalized.split()) or None


def _facet_label(value: str | None) -> str | None:
    normalized = _facet_value(value)
    return "@Unknown" if normalized == "@unknown" else normalized


def _facet_selector(value: str) -> str | None:
    return "@unknown" if value == "@unknown" else _facet_label(value)


def _passes_facets(record: Record, rules: ScreeningRules) -> bool:
    if rules.work_types and (_facet_label(record.work_type) or "@unknown") not in rules.work_types:
        return False
    if rules.journals and (_facet_label(record.venue) or "@unknown") not in rules.journals:
        return False
    return rules.ancillary == "any" or _is_ancillary(record) == (rules.ancillary == "only")


def _concept_indices(record: Record, groups: list[list[str]]) -> list[int]:
    texts = _text_fields(record)

    def matches_term(term: str) -> bool:
        scope, value = _split_field_term(term)
        if scope == "any":
            return _term_hits(value, texts["title"]) or _term_hits(value, texts["abstract"])
        return _term_hits(value, texts[scope])

    return _group_indices(groups, matches_term)


REVIEW_BUCKETS = ("A", "B", "C")


def _review_bucket(record: Record, matched_count: int, group_count: int) -> tuple[str, list[str]]:
    if _is_ancillary(record):
        return "C", ["ancillary"]
    if group_count and matched_count == group_count and record.abstract:
        return "A", ["all_groups_matched", "abstract_available"]
    reasons = []
    if matched_count:
        reasons.append("group_matched")
    if len({(hit["source"], hit["query"]) for hit in record.retrieval_hits}) >= 2:
        reasons.append("multiple_retrieval_lists")
    if any(hit["rank"] <= 10 for hit in record.retrieval_hits):
        reasons.append("top_10")
    return ("B", reasons) if reasons else ("C", ["no_priority_signal"])


def matches_selection(
    record: Record, selection: QueryPlan | ScreeningRules, groups: list[list[str]]
) -> bool:
    if selection.has_abstract and not record.abstract:
        return False
    if selection.only_a:
        matched = _concept_indices(record, groups)
        if _review_bucket(record, len(matched), len(groups))[0] != "A":
            return False
    if selection.local_text:
        text = selection.local_text.casefold()
        fields = (record.title, record.abstract, record.venue, record.doi, *record.authors)
        return any(text in field.casefold() for field in fields if field)
    return True


def _abstract_status(record: Record, cache: dict[str, str | None]) -> str:
    if record.abstract:
        return "available"
    doi = norm_doi(record.doi)
    if doi is None:
        return "no_doi"
    if doi not in cache:
        return "pending"
    return "cached" if cache[doi] else "not_found"


def _screening_plan(snapshot: Snapshot, rules: ScreeningRules) -> tuple[ScreeningRules, QueryPlan]:
    validate_selection(rules)
    _validate_term_groups(rules.require, "require")
    if not _strings(rules.exclude):
        raise UsageError("exclude 必须是字符串数组")
    if rules.sort not in SORT_CHOICES:
        raise UsageError(f"sort 必须是 {', '.join(SORT_CHOICES)}")
    if rules.ancillary not in ("any", "only", "exclude"):
        raise UsageError("ancillary 必须是 any、only 或 exclude")
    if rules.max_results is not None and (not _json_count(rules.max_results) or rules.max_results < 1):
        raise UsageError("max_results 必须是正整数")
    facets: dict[str, list[str]] = {}
    for name in ("work_types", "journals"):
        value = getattr(rules, name)
        if not _strings(value) or any(not _facet_value(item) for item in value):
            raise UsageError(f"{name} 必须是非空字符串数组")
        facets[name] = sorted({item for item in map(_facet_selector, value) if item is not None})
    if rules.concepts is not None:
        _validate_term_groups(rules.concepts, "concepts")
        concepts = rules.concepts
    elif snapshot.plan:
        concepts = snapshot.plan.concepts
    else:
        concepts = (
            snapshot.legacy_coverage["filters"].get("concepts", []) if snapshot.legacy_coverage else []
        )
    concepts = _normalize_concepts(concepts)
    rules = replace(
        rules,
        concepts=concepts,
        work_types=facets["work_types"],
        journals=facets["journals"],
        require=[list(group) for group in rules.require],
        exclude=list(rules.exclude),
    )
    return rules, QueryPlan(
        snapshot.plan.queries if snapshot.plan else [],
        [],
        require=rules.require,
        exclude=rules.exclude,
        concepts=concepts,
        sort=rules.sort,
        max_results=rules.max_results,
    )


def _usable_groups(groups: list[list[str]]) -> bool:
    return any(_compile_term(_split_field_term(term)[1]) for group in groups for term in group)


def _screen_snapshot(
    snapshot: Snapshot, rules: ScreeningRules, content_version: str | None = None
) -> ScreeningResult:
    normalized, plan = _screening_plan(snapshot, rules)
    return _screen_candidates(snapshot, normalized, plan, content_version)


def _screen_candidates(
    snapshot: Snapshot, rules: ScreeningRules, plan: QueryPlan, content_version: str | None
) -> ScreeningResult:
    ranks_available = bool(snapshot.records) and all(
        item.record.retrieval_hits for item in snapshot.records
    )
    if rules.sort in ("rrf", "hybrid") and snapshot.records and not ranks_available:
        raise UsageError("逐查询排名证据不完整，请选 --sort bm25 或 citations/year/relevance")
    groups = _ranking_groups(plan)
    faceted = [
        item
        for item in snapshot.records
        if _passes_facets(item.record, rules) and matches_selection(item.record, rules, groups)
    ]
    themes = _theme_filter(
        [item.record for item in faceted],
        rules.require,
        rules.exclude,
    )
    passed = [faceted[position] for position in themes.passed_require]
    filtered = [item.record for item in passed]
    ranked, truncated = _rank_and_limit(filtered, plan)
    candidates = []
    for index, record in ranked:
        if plan.sort in FETCH_SORT_CHOICES and (
            record.ranking_score is not None or record.ranking_evidence
        ):
            record = replace(record, ranking_score=None, ranking_evidence={})
        candidates.append(Candidate(passed[index].rec_id, record))
    groups_usable = _usable_groups(groups)
    return ScreeningResult(
        snapshot,
        rules,
        groups,
        groups_usable,
        filtered,
        themes.stats,
        themes.abstract_missing,
        themes.abstract_missing_failed_require,
        ranks_available,
        candidates,
        truncated,
        content_version or snapshot.content_version,
        [faceted[position] for position in themes.passed_exclude],
    )


DIGEST_MAX_BYTES = 16 * 1024

DETAILS_MAX_BYTES = 24 * 1024

DIGEST_MAX_RECORDS = 20

DETAILS_MAX_RECORDS = 8


def _bounded_text(value: str | None, max_bytes: int) -> tuple[str | None, bool]:
    if value is None:
        return None, False
    upper = min(len(value), max_bytes)
    if len(json.dumps(value[:upper], ensure_ascii=False).encode("utf-8")) - 2 <= max_bytes:
        return value[:upper], upper < len(value)
    lower = 0
    while lower < upper:
        middle = (lower + upper + 1) // 2
        if len(json.dumps(value[:middle], ensure_ascii=False).encode("utf-8")) - 2 <= max_bytes:
            lower = middle
        else:
            upper = middle - 1
    return value[:lower], True


def _facet_counts(values: Iterable[str | None]) -> dict[str, Any]:
    counts = Counter(values)
    unknown = counts.pop(None, 0)
    leading = sorted(counts.items(), key=lambda item: (-item[1], item[0] or ""))[:8]
    return {
        "top": [
            {"value": label, "count": count, "truncated": short}
            for value, count in leading
            for label, short in [_bounded_text(value, 96)]
        ],
        "unknown": unknown,
        "other": counts.total() - sum(count for _, count in leading),
    }


def _view_size(payload: dict[str, Any]) -> int:
    return len(_view_json(payload).encode("utf-8"))


def _page_position(signature: str, cursor: str | None) -> tuple[int, int]:
    if cursor is None:
        return 0, 0
    match = re.fullmatch(r"([0-9a-f]{64})\.([0-9]{1,18})\.([0-9]{1,18})", cursor)
    if match is None or match[1] != signature:
        raise UsageError("续页 cursor 无效或对应其他快照、筛选规则或视图")
    return int(match[2]), int(match[3])


def _page_limit(page_size: int, maximum: int) -> None:
    if type(page_size) is not int or not 1 <= page_size <= maximum:
        raise UsageError(f"page_size 必须在 1 到 {maximum} 之间")


@dataclass(slots=True)
class ScreeningResult:
    snapshot: Snapshot
    rules: ScreeningRules
    groups: list[list[str]]
    groups_usable: bool
    filtered: list[Record]
    filter_stats: FilterStats
    abstract_missing: int
    abstract_missing_failed_require: int
    ranks_available: bool
    ranked: list[Candidate]
    truncated: int
    content_version: str
    review_candidates: list[Candidate]

    @property
    def count(self) -> int:
        return len(self.ranked) - self.truncated

    @property
    def records(self) -> list[Candidate]:
        return self.ranked[: self.count]

    def report(self) -> Report:
        snapshot = self.snapshot
        base = snapshot.plan
        if base is None:
            assert snapshot.legacy_coverage is not None
            base = _result_plan(snapshot.legacy_coverage["filters"])
        rules = self.rules
        plan = replace(
            base,
            sort=rules.sort,
            require=rules.require,
            exclude=rules.exclude,
            concepts=rules.concepts or [],
            max_results=rules.max_results,
            local_text=rules.local_text,
            has_abstract=rules.has_abstract,
            only_a=rules.only_a,
            enrich_abstracts=0,
        )
        executions = []
        totals = []
        if all("source" in entry and "query" in entry for entry in snapshot.queries):
            for entry in snapshot.queries:
                execution = QueryExecution(
                    **{f.name: entry[f.name] for f in fields(QueryExecution) if f.name in entry}
                )
                totals.append((f"{execution.source} · {execution.query}", execution.remote_total))
                executions.append(execution)
        else:
            totals = [(entry["label"], entry["total_count"]) for entry in snapshot.queries]
        return Report(
            plan,
            totals,
            snapshot.merge_stats,
            self.filter_stats,
            self.truncated,
            queries=executions,
            diagnostics=snapshot.diagnostics,
            enrichment=snapshot.enrichment,
        )

    def _head(self, view: str) -> dict[str, Any]:
        return {
            "view": view,
            "snapshot_id": self.snapshot.snapshot_id,
            "content_version": self.content_version,
            "rules_version": self.rules_version,
        }

    @property
    def rules_version(self) -> str:
        return _payload_hash(_saved_options(self.rules))

    def _review_bucket(self, record: Record, matched_count: int) -> tuple[str, list[str]]:
        return _review_bucket(record, matched_count, len(self.groups) if self.groups_usable else 0)

    def review(self, record: Record) -> tuple[str, list[str], str]:
        matched = _concept_indices(record, self.groups) if self.groups_usable else []
        bucket, reasons = self._review_bucket(record, len(matched))
        return bucket, reasons, _abstract_status(record, self.snapshot.abstract_cache)

    def _triage_counts(self) -> dict[str, int | str]:
        counts = dict.fromkeys((*REVIEW_BUCKETS, "enrichment_eligible"), 0)
        for item in self.review_candidates:
            bucket, _, status = self.review(item.record)
            counts[bucket] += 1
            if bucket == "B" and status in ("pending", "cached"):
                counts["enrichment_eligible"] += 1
        return {"collection": "passed_exclude", **counts}

    def manifest(self) -> dict[str, Any]:
        snapshot = self.snapshot
        queries = snapshot.queries
        original = snapshot.legacy_coverage
        coverage: dict[str, Any] = {
            "kind": "legacy_result" if original is not None else "snapshot",
            "retrieval_hits_available": self.ranks_available,
            "parent_snapshot_id": snapshot.parent_snapshot_id,
        }
        if original is not None:
            stats = original["filter_stats"]
            coverage["original_filter_stats"] = {
                **{name: stats[name] for name in ("before", "excluded", "passed_exclude", "after")},
                "group_count": len(stats["per_group"]),
                "per_group": stats["per_group"][:20],
            }
            coverage["original_truncated"] = original["truncated"]
        counts = {
            key.removesuffix("_count"): (
                sum(entry[key] for entry in queries) if all(key in entry for entry in queries) else None
            )
            for key in _CAPTURE_COUNT_FIELDS[1:]
        }
        if not queries and original is not None:
            counts = dict.fromkeys(counts)
        counts.update(
            merge_input=snapshot.merge_stats.total_in,
            candidates=len(snapshot.records),
            passed_facets=self.filter_stats.before,
            passed_exclude=self.filter_stats.passed_exclude,
            passed_require=self.filter_stats.after,
            shown=self.count,
            truncated=self.truncated,
        )
        stop = Counter(query.get("stop_reason") for query in queries)
        stop_reasons = {reason: stop.pop(reason, 0) for reason in ("limit", "scan_budget", "exhausted")}
        stop_reasons["unknown"] = stop.total()

        source_missing = {
            source: {"candidates": 0, "abstract_missing": 0} for source in (*PROVIDERS, "other")
        }
        for item in snapshot.records:
            sources = {source if source in PROVIDERS else "other" for source in item.record.sources}
            for source in sources:
                source_missing[source]["candidates"] += 1
                source_missing[source]["abstract_missing"] += not item.record.abstract
        abstract_by_source = {
            source: values for source, values in source_missing.items() if values["candidates"]
        }
        concepts = dict.fromkeys(("unavailable", "none", "partial", "full"), 0)
        by_group = [0] * min(len(self.groups), 20)
        for record in self.filtered:
            matched = _concept_indices(record, self.groups) if self.groups_usable else []
            for index in matched:
                if index <= len(by_group):
                    by_group[index - 1] += 1
            if not self.groups_usable:
                concepts["unavailable"] += 1
            elif not matched:
                concepts["none"] += 1
            else:
                concepts["full" if len(matched) == len(self.groups) else "partial"] += 1
        ancillary = sum(_is_ancillary(record) for record in self.filtered)
        return {
            **self._head("manifest"),
            "coverage": coverage,
            "counts": counts,
            "merge_stats": asdict(snapshot.merge_stats),
            "windows": {"query_count": len(queries), "stop_reasons": stop_reasons},
            "require": {
                "group_count": len(self.filter_stats.per_group),
                "per_group": self.filter_stats.per_group[:20],
                "denominator": self.filter_stats.passed_exclude,
                "abstract_missing": self.abstract_missing,
                "abstract_missing_failed_require": self.abstract_missing_failed_require,
            },
            "facets": {
                "collection": "passed_require",
                "years": _facet_counts(str(r.year) if r.year is not None else None for r in self.filtered),
                "types": _facet_counts(_facet_label(r.work_type) for r in self.filtered),
                "journals": _facet_counts(_facet_label(r.venue) for r in self.filtered),
                "ancillary": {"yes": ancillary, "no": len(self.filtered) - ancillary},
                "concepts": {"group_count": len(self.groups), "per_group": by_group, **concepts},
            },
            "abstract_by_source": {"collection": "snapshot", "sources": abstract_by_source},
            "triage": self._triage_counts(),
            "diagnostics": _facet_counts(d.code for d in snapshot.diagnostics),
        }

    def _evidence(self, record: Record, ranked: Record | None) -> dict[str, Any]:
        matched = _concept_indices(record, self.groups) if self.groups_usable else []
        uses_ranked_score = self.rules.sort in ("rrf", "bm25", "hybrid")
        return {
            "ranking_score": ranked.ranking_score if ranked is not None and uses_ranked_score else None,
            "relevance_score": record.relevance_score if self.rules.sort == "relevance" else None,
            "matched_groups": matched[:64],
            "matched_group_count": len(matched),
            "concept_coverage": len(matched) / len(self.groups) if self.groups_usable else None,
            "abstract_missing": not record.abstract,
            "ancillary": _is_ancillary(record),
        }

    def _cursor_signature(
        self, view: str, ids: list[str] | None = None, *, bucket: str | None = None
    ) -> str:
        return _payload_hash(
            {
                "snapshot": self.content_version,
                "rules": self.rules_version,
                "view": view,
                "ids": ids,
                **({"bucket": bucket} if bucket is not None else {}),
            }
        )

    def _bucket_records(self, bucket: str) -> list[Candidate]:
        plan = QueryPlan([], [], concepts=self.groups, sort=self.rules.sort)
        by_rank, _ = _rank_and_limit([item.record for item in self.review_candidates], plan)
        candidates = []
        for index, record in by_rank:
            matched = _concept_indices(record, self.groups) if self.groups_usable else []
            if self._review_bucket(record, len(matched))[0] == bucket:
                candidates.append(Candidate(self.review_candidates[index].rec_id, record))
        return candidates

    def digest(
        self, page_size: int = DIGEST_MAX_RECORDS, cursor: str | None = None, *, bucket: str | None = None
    ) -> dict[str, Any]:
        _page_limit(page_size, DIGEST_MAX_RECORDS)
        if bucket is not None and bucket not in REVIEW_BUCKETS:
            raise UsageError("bucket 必须是 A、B 或 C")
        signature = self._cursor_signature("digest", bucket=bucket)
        index, offset = _page_position(signature, cursor)
        candidates = self.ranked if bucket is None else self._bucket_records(bucket)
        size = self.count if bucket is None else len(candidates)
        if offset or (cursor is not None and index >= size):
            raise UsageError("Digest 续页位置超出结果范围")
        output: list[dict[str, Any]] = []
        page = {**self._head("digest"), "records": output, "next_cursor": None}
        if bucket is not None:
            page["bucket"] = bucket
        for position in range(index, min(index + page_size, size)):
            item = candidates[position]
            record = item.record
            row = _record_brief(item)
            evidence = self._evidence(record, record)
            review_bucket, reasons = self._review_bucket(record, evidence["matched_group_count"])
            status = _abstract_status(record, self.snapshot.abstract_cache)
            row.update(
                citation_count=record.citation_count,
                **evidence,
                bucket=review_bucket,
                bucket_reasons=reasons,
                enrichment_status=status,
                enrichment_eligible=review_bucket == "B" and status in ("pending", "cached"),
            )
            output.append(row)
            page["next_cursor"] = f"{signature}.{position + 1}.0" if position + 1 < size else None
            if _view_size(page) > DIGEST_MAX_BYTES:
                output.pop()
                page["next_cursor"] = f"{signature}.{position}.0"
                break
        return page

    def details(
        self, rec_ids: list[str], page_size: int = DETAILS_MAX_RECORDS, cursor: str | None = None
    ) -> dict[str, Any]:
        _page_limit(page_size, DETAILS_MAX_RECORDS)
        candidates = _select_candidates(self.snapshot, rec_ids)
        ranked = {item.rec_id: item.record for item in self.ranked}
        signature = self._cursor_signature("details", rec_ids)
        index, offset = _page_position(signature, cursor)
        if index >= len(rec_ids):
            raise UsageError("详情续页位置超出 ID 范围")
        output: list[dict[str, Any]] = []
        page = {**self._head("details"), "records": output, "next_cursor": None}
        for position in range(index, min(index + page_size, len(rec_ids))):
            item = candidates[position]
            record = item.record
            abstract = record.abstract or ""
            if offset and offset >= len(abstract):
                raise UsageError("详情续页位置超出摘要范围")
            row = _record_brief(item, details=True)
            row["ranking_evidence"] = self._evidence(record, ranked.get(item.rec_id))
            row.update(
                abstract_start=offset, abstract_length=len(abstract), abstract=None, abstract_end=offset
            )
            output.append(row)
            page["next_cursor"] = f"{signature}.{position + 1}.0" if position + 1 < len(rec_ids) else None
            if len(abstract) - offset <= DETAILS_MAX_BYTES:
                row.update(
                    abstract=abstract[offset:] if record.abstract is not None else None,
                    abstract_end=len(abstract),
                )
                if _view_size(page) <= DETAILS_MAX_BYTES:
                    offset = 0
                    continue
            if len(output) > 1:
                output.pop()
                page["next_cursor"] = f"{signature}.{position}.{offset}"
                break
            # 每个字符至少占一字节。二分查找可在预算内序列化的最长摘要片段。
            lower, upper = offset + 1, min(len(abstract) - 1, offset + DETAILS_MAX_BYTES)
            while lower <= upper:
                middle = (lower + upper) // 2
                row.update(abstract=abstract[offset:middle], abstract_end=middle)
                page["next_cursor"] = f"{signature}.{position}.{middle}"
                if _view_size(page) <= DETAILS_MAX_BYTES:
                    lower = middle + 1
                else:
                    upper = middle - 1
            row.update(abstract=abstract[offset:upper], abstract_end=upper)
            page["next_cursor"] = f"{signature}.{position}.{upper}"
            break
        return page


def _record_brief(item: Candidate, *, details: bool = False) -> dict[str, Any]:
    record = item.record
    widths = {"title": 640, "venue": 240, "work_type": 96}
    if details:
        widths.update(doi=512, abstract_source=96)
    row: dict[str, Any] = {"rec_id": item.rec_id, "year": record.year}
    truncated = []
    for key, width in widths.items():
        row[key], short = _bounded_text(getattr(record, key), width)
        if short:
            truncated.append(key)
    if truncated:
        row["truncated_fields"] = truncated
    return row
