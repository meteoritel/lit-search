"""Models domain module."""

from __future__ import annotations

import datetime as _dt
import urllib.request
from dataclasses import asdict, dataclass, field, fields
from http.client import HTTPException
from pathlib import Path
from typing import Any, Iterable

from ._version import __version__

DEFAULT_UI_PORT = 18421


@dataclass
class Config:
    api_keys: dict[str, str] = field(default_factory=dict)
    mailto: str | None = None
    output_dir: Path | None = None
    default_sources: list[str] | None = None
    presets: dict[str, dict] = field(default_factory=dict)
    config_path: Path | None = None
    origins: dict[str, str] = field(default_factory=dict)
    ui_port: int = DEFAULT_UI_PORT


API_OPENALEX = "https://api.openalex.org"

API_CROSSREF = "https://api.crossref.org"

API_EUROPEPMC = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"

MAX_PER_PAGE = 100

CROSSREF_PAGE_SIZE = 100

CROSSREF_MAX_ROWS = 1000

ABSTRACT_BATCH_SIZE = 10

POLITE_DELAY = 0.5

USER_AGENT = f"litsearch/{__version__}"

DEFAULT_LIMIT = 25

DEFAULT_SORT = "citations"

DEFAULT_FETCH_SORT = "relevance"

DEFAULT_MERGE_POLICY = "title"

SCHEMA_VERSION = 1

SNAPSHOT_SCHEMA_VERSION = 1

RENDER_SUFFIXES = (".md", ".csv", ".json")

OPENALEX_SELECT = (
    "id,doi,title,publication_year,publication_date,cited_by_count,"
    "primary_location,authorships,abstract_inverted_index,open_access,type,"
    "relevance_score,language,best_oa_location"
)

RETRY_STATUS = frozenset({429, 500, 502, 503, 504})

TITLE_MERGE_MIN_CHARS = 15

TRANSPORT_ERRORS = (
    urllib.error.URLError,
    HTTPException,
    TimeoutError,
    OSError,
)

EXIT_OK = 0

EXIT_ARGS = 2

EXIT_CONFIG = 3

EXIT_NET = 4

EXIT_OUTPUT = 5

DOI_PREFIXES = (
    "https://doi.org/",
    "http://doi.org/",
    "https://dx.doi.org/",
    "http://dx.doi.org/",
    "doi:",
)

CROSSREF_TYPE_MAP = {
    "article": "journal-article",
    "preprint": "posted-content",
}

CROSSREF_SUPPORTED_TYPES = frozenset(
    {
        "book",
        "book-chapter",
        "book-part",
        "book-section",
        "book-series",
        "book-set",
        "book-track",
        "component",
        "database",
        "dataset",
        "dissertation",
        "edited-book",
        "grant",
        "journal",
        "journal-article",
        "journal-issue",
        "journal-volume",
        "monograph",
        "other",
        "peer-review",
        "posted-content",
        "proceedings",
        "proceedings-article",
        "proceedings-series",
        "reference-book",
        "reference-entry",
        "report",
        "report-component",
        "report-series",
        "standard",
    }
)

UNSUPPORTED_FLAG_LABELS = {
    "institution": "--institution",
    "oa_only": "--oa-only",
    "raw_filter": "--oa-filter",
    "work_type": "--type",
    "fetch_sort": "--fetch-sort",
    "author": "--author OpenAlex ID",
}

FETCH_SORT_CHOICES = ("relevance", "citations", "year")

SORT_CHOICES = (*FETCH_SORT_CHOICES, "rrf", "bm25", "hybrid")

RRF_K = 60

BM25_K1 = 1.2

BM25_B = 0.75

TITLE_WEIGHT = 2.0

ANCILLARY_FACTOR = 0.5

FETCH_SORT_OPENALEX = {
    "citations": "cited_by_count:desc",
    "year": "publication_date:desc",
}

FETCH_SORT_CROSSREF = {
    "relevance": "score",
    "citations": "is-referenced-by-count",
    "year": "published",
}


class LitsearchError(Exception):
    """所有可预期错误的基类，由 main() 映射为退出码。"""


class UsageError(LitsearchError):
    """参数组合非法 → 退出码 2。"""


class ConfigError(LitsearchError):
    """配置缺失或 key 缺失 → 退出码 3。"""


class NetworkError(LitsearchError):
    """网络或远端 API 错误 → 退出码 4。"""


class SearchCancelled(LitsearchError):
    """调用方中止了检索。"""


@dataclass(frozen=True, slots=True)
class SearchProgress:
    stage: str
    source: str | None = None
    query_index: int = 0
    query_count: int = 0
    fetched_count: int = 0


class OutputError(LitsearchError):
    """输出失败；written 保存本次已经提交的文件。"""

    def __init__(self, message: str, written: Iterable[Path] = ()) -> None:
        super().__init__(message)
        self.written = list(written)


@dataclass(slots=True)
class Record:
    """跨源统一记录。缺失字段一律 None / []，绝不使用 "" 或 0。"""

    doi: str | None = None
    title: str | None = None
    year: int | None = None
    publication_date: str | None = None
    venue: str | None = None
    work_type: str | None = None
    citation_count: int | None = None
    abstract: str | None = None
    authors: list[str] = field(default_factory=list)
    is_open_access: bool | None = None
    open_access_pdf: str | None = None
    language: str | None = None
    relevance_score: float | None = None
    source: str = ""
    sources: list[str] = field(default_factory=list)
    source_id: str = ""
    source_ids: dict[str, list[str]] = field(default_factory=dict)
    doi_aliases: list[str] = field(default_factory=list)
    raw_work_types: dict[str, list[str]] = field(default_factory=dict)
    landing_page_url: str | None = None
    pdf_url: str | None = None
    oa_url: str | None = None
    merge_reasons: list[str] = field(default_factory=list)
    related_dois: list[str] = field(default_factory=list)
    abstract_source: str | None = None
    retrieval_hits: list[dict[str, Any]] = field(default_factory=list)
    ranking_score: float | None = None
    ranking_evidence: dict[str, Any] = field(default_factory=dict)


RECORD_FIELDS = tuple(f.name for f in fields(Record))

MERGE_COMBINED_FIELDS = frozenset(
    {
        "sources",
        "source_ids",
        "doi_aliases",
        "raw_work_types",
        "merge_reasons",
        "related_dois",
        "source",
        "source_id",
        "retrieval_hits",
        "ranking_score",
        "ranking_evidence",
    }
)

MERGE_FILL_FIELDS = tuple(name for name in RECORD_FIELDS if name not in MERGE_COMBINED_FIELDS)


@dataclass(slots=True)
class MergeStats:
    total_in: int = 0
    dropped_no_id: int = 0
    no_doi: int = 0
    doi_merged: int = 0
    title_merged: int = 0
    total_out: int = 0
    source_id_merged: int = 0


@dataclass(slots=True)
class FilterStats:
    """相关性过滤的分阶段计数。

    每个 require 组单独统计「只靠这一组能留下多少条」，输入集合相同，所以能直接看出
    是哪个组把结果卡掉了 —— 比只看最终一个数字好排查得多。
    """

    before: int = 0
    excluded: int = 0
    passed_exclude: int = 0
    per_group: list[int] = field(default_factory=list)
    after: int = 0


@dataclass(slots=True)
class Diagnostic:
    code: str
    message: str
    source: str | None = None
    query: str | None = None
    field: str | None = None


@dataclass(slots=True)
class QueryExecution:
    source: str
    query: str
    remote_total: int
    fetched_count: int
    mapped_count: int
    returned_count: int
    stop_reason: str
    filter_execution: dict[str, str] = field(default_factory=dict)


@dataclass(slots=True)
class ProviderResult:
    total: int
    records: list[Record]
    warnings: list[str] = field(default_factory=list)
    fetched_count: int = 0
    mapped_count: int = 0
    stop_reason: str = "exhausted"
    diagnostics: list[Diagnostic] = field(default_factory=list)


@dataclass(slots=True)
class QueryPlan:
    """统一检索意图，由检索入口校验和规范化。"""

    queries: list[str]
    sources: list[str]
    year: str | None = None
    limit: int = DEFAULT_LIMIT
    min_citations: int | None = None
    author: str | None = None
    institution: str | None = None
    journal_issn: str | None = None
    work_type: str | None = None
    oa_only: bool | None = None
    language: str | None = None
    raw_filter: str | None = None
    require: list[list[str]] = field(default_factory=list)
    exclude: list[str] = field(default_factory=list)
    sort: str = DEFAULT_SORT
    fetch_sort: str = DEFAULT_FETCH_SORT
    max_results: int | None = None
    title: str | None = None
    strict_filters: bool = False
    merge_policy: str = DEFAULT_MERGE_POLICY
    enrich_abstracts: int = 0
    concepts: list[list[str]] = field(default_factory=list)
    local_text: str = ""
    has_abstract: bool = False
    only_a: bool = False


@dataclass(slots=True)
class EnrichmentStats:
    requested: int = 0
    cache_hits: int = 0
    filled: int = 0
    not_found: int = 0
    budget_skipped: int = 0


@dataclass(slots=True)
class Report:
    plan: QueryPlan
    totals: list[tuple[str, int]]
    stats: MergeStats
    filters: FilterStats = field(default_factory=FilterStats)
    truncated: int = 0
    queries: list[QueryExecution] = field(default_factory=list)
    diagnostics: list[Diagnostic] = field(default_factory=list)
    generated: str = field(default_factory=lambda: _dt.date.today().isoformat())
    enrichment: EnrichmentStats = field(default_factory=EnrichmentStats)


@dataclass(slots=True)
class SearchResult:
    records: list[Record]
    report: Report

    @property
    def count(self) -> int:
        return len(self.records)

    @property
    def version(self) -> str:
        return __version__

    def to_dict(self) -> dict[str, Any]:
        return _result_payload(self.report, self.records)


@dataclass(slots=True)
class Candidate:
    rec_id: str
    record: Record


@dataclass(slots=True)
class ScreeningRules:
    require: list[list[str]] = field(default_factory=list)
    exclude: list[str] = field(default_factory=list)
    concepts: list[list[str]] | None = None
    sort: str = DEFAULT_SORT
    max_results: int | None = None
    work_types: list[str] = field(default_factory=list)
    journals: list[str] = field(default_factory=list)
    ancillary: str = "any"
    local_text: str = ""
    has_abstract: bool = False
    only_a: bool = False


def selection_payload(plan: QueryPlan | ScreeningRules) -> dict[str, Any]:
    # 默认筛选保持 schema v1 快照及游标的内容指纹。
    return {
        key: getattr(plan, key) for key in ("local_text", "has_abstract", "only_a") if getattr(plan, key)
    }


def _result_payload(report: Report, records: list[Record]) -> dict[str, Any]:
    plan = report.plan
    payload: dict[str, Any] = {
        "version": __version__,
        "schema_version": SCHEMA_VERSION,
        "generated": report.generated,
        "queries": [{"label": label, "total_count": total} for label, total in report.totals],
        "filters": {
            "year": plan.year,
            "limit": plan.limit,
            "max_results": plan.max_results,
            "min_citations": plan.min_citations,
            "author": plan.author,
            "institution": plan.institution,
            "journal_issn": plan.journal_issn,
            "work_type": plan.work_type,
            "oa_only": plan.oa_only,
            "language": plan.language,
            "oa_filter": plan.raw_filter,
            "require": plan.require,
            "exclude": plan.exclude,
            "sources": plan.sources,
            "sort": plan.sort,
            "fetch_sort": plan.fetch_sort,
            "merge_policy": plan.merge_policy,
            "strict_filters": plan.strict_filters,
            "enrich_abstracts": plan.enrich_abstracts,
            "concepts": plan.concepts,
            **selection_payload(plan),
        },
        "merge_stats": asdict(report.stats),
        "enrichment": asdict(report.enrichment),
        "filter_stats": {
            "before": report.filters.before,
            "excluded": report.filters.excluded,
            "passed_exclude": report.filters.passed_exclude,
            "per_group": report.filters.per_group,
            "after": report.filters.after,
        },
        "truncated": report.truncated,
        "count": len(records),
        "results": [asdict(rec) for rec in records],
        "diagnostics": [asdict(d) for d in report.diagnostics],
    }
    for legacy, execution in zip(payload["queries"], report.queries):
        legacy.update(asdict(execution))
    return payload
