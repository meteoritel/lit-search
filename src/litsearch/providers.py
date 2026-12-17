"""Providers domain module."""

from __future__ import annotations

import functools
import html
import math
import os
import re
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from typing import Any, Callable

from .http import Http, RetryPolicy, decode_json, request_with_backoff
from .merge import norm_doi
from .models import (
    API_CROSSREF,
    API_EUROPEPMC,
    API_OPENALEX,
    CROSSREF_MAX_ROWS,
    CROSSREF_PAGE_SIZE,
    CROSSREF_SUPPORTED_TYPES,
    CROSSREF_TYPE_MAP,
    FETCH_SORT_CROSSREF,
    FETCH_SORT_OPENALEX,
    MAX_PER_PAGE,
    OPENALEX_SELECT,
    UNSUPPORTED_FLAG_LABELS,
    Config,
    Diagnostic,
    NetworkError,
    ProviderResult,
    QueryPlan,
    Record,
)
from .ranking import _add_retrieval_hit


class _PlainTextParser(HTMLParser):
    _blocks = frozenset(
        {
            "p",
            "div",
            "br",
            "sec",
            "title",
            "list",
            "list-item",
            "abstract",
            "section",
            "h1",
            "h2",
            "h3",
            "h4",
            "h5",
            "h6",
            "ul",
            "ol",
            "li",
            "table",
            "tr",
            "td",
            "th",
        }
    )
    _inline = frozenset(
        {
            "i",
            "b",
            "em",
            "strong",
            "sub",
            "sup",
            "italic",
            "bold",
            "roman",
            "sc",
            "span",
            "a",
            "xref",
            "ext-link",
            "underline",
        }
    )

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        name = tag.removeprefix("jats:")
        if name in self._blocks:
            self.parts.append(" ")
        elif name not in self._inline:
            self.parts.append(self.get_starttag_text() or f"<{tag}>")

    def handle_endtag(self, tag: str) -> None:
        name = tag.removeprefix("jats:")
        if name in self._blocks:
            self.parts.append(" ")
        elif name not in self._inline:
            self.parts.append(f"</{tag}>")


def reconstruct_abstract(inv_idx: dict | None) -> str | None:
    """OpenAlex 摘要为倒排索引 {word: [positions]}，重建为正常语序文本。"""
    if not inv_idx:
        return None
    slots: list[tuple[int, str]] = []
    for word, positions in inv_idx.items():
        for p in positions:
            slots.append((p, word))
    slots.sort()
    text = " ".join(w for _, w in slots).strip()
    return text or None


def strip_jats(text: str | None) -> str | None:
    """解一层编码标签并提取已知 HTML/JATS 标签文本；保留科学比较符。"""
    if not text:
        return None
    parser = _PlainTextParser()
    parser.feed(html.unescape(text))
    parser.close()
    plain = "".join(parser.parts)
    plain = re.sub(r"\s+", " ", plain).strip()
    return plain or None


def _response_page(payload: dict, source: str) -> tuple[dict, list[dict]]:
    block_name, items_name, count_name = (
        ("meta", "results", "count") if source == "openalex" else ("message", "items", "total-results")
    )
    block = payload.get(block_name)
    if not isinstance(block, dict):
        raise NetworkError(f"{source}: 响应缺少有效的 {block_name}")
    count = block.get(count_name)
    items = payload.get(items_name) if source == "openalex" else block.get(items_name)
    if type(count) is not int or count < 0:
        raise NetworkError(f"{source}: {count_name} 必须是非负整数")
    if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
        raise NetworkError(f"{source}: {items_name} 必须是 object 数组")
    return block, items


def _epmc_page(payload: dict) -> list[dict]:
    count = payload.get("hitCount")
    block = payload.get("resultList")
    if type(count) is not int or count < 0 or not isinstance(block, dict):
        raise NetworkError("europepmc: 响应缺少有效的 hitCount/resultList")
    items = block.get("result")
    if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
        raise NetworkError("europepmc: result 必须是 object 数组")
    return items


def _epmc_url(query: str, parameters: dict[str, str]) -> str:
    return (
        API_EUROPEPMC
        + "?"
        + urllib.parse.urlencode(
            {
                "query": query,
                "format": "json",
                "resultType": "core",
                **parameters,
            }
        )
    )


def _map_record(mapper: Callable[[dict], Record | None], item: dict, source: str) -> Record | None:
    if source == "crossref":
        for key in ("title", "container-title"):
            value = item.get(key)
            if value is not None and (
                not isinstance(value, list) or any(not isinstance(v, str) for v in value)
            ):
                raise NetworkError(f"{source}: {key} 必须是字符串数组或 null")
    if source == "openalex" and item.get("abstract_inverted_index") is not None:
        inverted = item["abstract_inverted_index"]
        if not isinstance(inverted, dict) or any(
            not isinstance(positions, list) or any(type(p) is not int or p < 0 for p in positions)
            for positions in inverted.values()
        ):
            raise NetworkError(f"{source}: 摘要倒排位置必须是非负整数数组")
    try:
        record = mapper(item)
    except (TypeError, ValueError, AttributeError, KeyError) as exc:
        raise NetworkError(f"{source}: 文献字段结构错误（{type(exc).__name__}）") from exc
    if record is None:
        return None
    for key in ("year", "citation_count"):
        value = getattr(record, key)
        if value is not None and type(value) is not int:
            raise NetworkError(f"{source}: {key} 必须是整数或 null")
    for key in (
        "doi",
        "title",
        "publication_date",
        "venue",
        "work_type",
        "abstract",
        "language",
        "open_access_pdf",
        "landing_page_url",
        "pdf_url",
        "oa_url",
    ):
        value = getattr(record, key)
        if value is not None and not isinstance(value, str):
            raise NetworkError(f"{source}: {key} 必须是字符串或 null")
    if record.is_open_access is not None and type(record.is_open_access) is not bool:
        raise NetworkError(f"{source}: is_open_access 必须是布尔值或 null")
    if record.relevance_score is not None and type(record.relevance_score) not in (int, float):
        raise NetworkError(f"{source}: relevance_score 必须是数值或 null")
    if type(record.relevance_score) is float and not math.isfinite(record.relevance_score):
        raise NetworkError(f"{source}: relevance_score 必须是有限数值")
    if not isinstance(record.source_id, str):
        raise NetworkError(f"{source}: source_id 必须是字符串")
    return record


class Provider:
    name = ""
    env_key = ""
    requires_api_key = False
    key_help = ""

    def compile_query(self, query: str, plan: QueryPlan) -> str:
        return query

    def filter_execution(self, plan: QueryPlan) -> dict[str, str]:
        return {
            key: "remote"
            for key in (
                "year",
                "min_citations",
                "author",
                "institution",
                "journal_issn",
                "work_type",
                "oa_only",
                "language",
                "raw_filter",
            )
            if getattr(plan, key)
        }

    def diagnostics(self, plan: QueryPlan, query: str) -> list[Diagnostic]:
        return []

    def search(
        self,
        query: str,
        plan: QueryPlan,
        http: Http,
        policy: RetryPolicy,
        cfg: "Config",
        *,
        on_page: Callable[[int], None] | None = None,
    ) -> ProviderResult:
        raise NotImplementedError


def _extract_openalex_id(value: str | None, prefix: str) -> str | None:
    text = (value or "").strip()
    match = re.fullmatch(rf"(?:https?://openalex\.org/)?({prefix}\d+)", text, re.IGNORECASE)
    return match.group(1).upper() if match else None


class OpenAlexProvider(Provider):
    name = "openalex"
    env_key = "OPENALEX_API_KEY"
    requires_api_key = True
    key_help = (
        "本工具使用 OpenAlex 检索时要求提供 API key。\n"
        "  申请：https://openalex.org/settings/api\n"
        "  设置（任选其一）：\n"
        + (
            '    1) 环境变量   setx OPENALEX_API_KEY "你的key"   （重开终端生效）\n'
            "    2) 用户级配置 %APPDATA%\\litsearch\\config.toml  ->  "
            if os.name == "nt"
            else '    1) 环境变量   export OPENALEX_API_KEY="你的key"\n'
            "    2) 用户级配置 ~/.config/litsearch/config.toml  ->  "
        )
        + '[api_keys] 下写 openalex = "你的key"\n'
        "    3) 项目级     ./.env  ->  OPENALEX_API_KEY=你的key\n"
        "  免 key 试用：追加 --source crossref 或 --source europepmc"
    )
    STRUCTURED_FILTER_KEYS: dict[str, set[str]] = {
        "year": {"from_publication_date", "to_publication_date", "publication_year"},
        "min_citations": {"cited_by_count"},
        "author": {"authorships.author.id", "raw_author_name.search"},
        "institution": {"institutions.id", "institutions.ror", "raw_affiliation_strings.search"},
        "journal_issn": {"primary_location.source.issn"},
        "work_type": {"type"},
        "oa_only": {"is_oa", "open_access.is_oa"},
        "language": {"language"},
    }

    def diagnostics(self, plan: QueryPlan, query: str) -> list[Diagnostic]:
        return [
            Diagnostic("filter_override", message, self.name, query, field_name)
            for field_name, message in self._resolve_filters(plan)[1]
        ]

    def filter_execution(self, plan: QueryPlan) -> dict[str, str]:
        modes = super().filter_execution(plan)
        for field_name, _ in self._resolve_filters(plan)[1]:
            if field_name in modes:
                modes[field_name] = "overridden"
        return modes

    def _structured_filter_entries(self, plan: QueryPlan) -> list[tuple[str, str, str]]:
        entries: list[tuple[str, str, str]] = []
        if plan.year:
            lo, _, hi = plan.year.partition("-")
            hi = hi or lo
            entries.append(("year", "from_publication_date", f"{lo.strip()}-01-01"))
            entries.append(("year", "to_publication_date", f"{hi.strip()}-12-31"))
        # OpenAlex 使用严格大于比较；减一以保持与本地 >= 过滤一致。
        if plan.min_citations:
            entries.append(("min_citations", "cited_by_count", f">{plan.min_citations - 1}"))
        if plan.author:
            value = plan.author.strip()
            author_id = _extract_openalex_id(value, "A")
            if author_id:
                entries.append(("author", "authorships.author.id", author_id))
            else:
                entries.append(("author", "raw_author_name.search", value))
        if plan.institution:
            value = plan.institution.strip()
            ror_match = re.fullmatch(r"https?://ror\.org/(\w+)/?", value, re.IGNORECASE)
            inst_id = _extract_openalex_id(value, "I")
            if ror_match:
                entries.append(("institution", "institutions.ror", ror_match.group(1)))
            elif inst_id:
                entries.append(("institution", "institutions.id", inst_id))
            else:
                entries.append(("institution", "raw_affiliation_strings.search", value))
        if plan.journal_issn:
            entries.append(("journal_issn", "primary_location.source.issn", plan.journal_issn.strip()))
        if plan.work_type:
            entries.append(("work_type", "type", plan.work_type.strip()))
        if plan.oa_only:
            entries.append(("oa_only", "is_oa", "true"))
        if plan.language:
            entries.append(("language", "language", plan.language.strip()))
        return entries

    def structured_filters(self, plan: QueryPlan) -> list[tuple[str, str]]:
        return [(key, value) for _, key, value in self._structured_filter_entries(plan)]

    def _raw_filter_keys(self, raw: str) -> set[str]:
        keys = set()
        for chunk in raw.split(","):
            key = chunk.split(":", 1)[0].strip()
            if key:
                keys.add(key)
        return keys

    def _overridden_by(self, field_name: str, remote_key: str, raw_keys: set[str]) -> str | None:
        if remote_key in raw_keys:
            return remote_key
        if field_name == "year":
            return "publication_year" if "publication_year" in raw_keys else None
        hits = raw_keys & self.STRUCTURED_FILTER_KEYS[field_name]
        return sorted(hits)[0] if hits else None

    def _resolve_filters(self, plan: QueryPlan) -> tuple[str, list[tuple[str, str]]]:
        """结构化 filter 在前，--oa-filter 追加在后；语义同组或同键时 raw 优先并警告。"""
        overrides: dict[str, str] = {}
        raw = (plan.raw_filter or "").strip()
        raw_keys = self._raw_filter_keys(raw) if raw else set()
        parts: list[str] = []
        for field_name, remote_key, value in self._structured_filter_entries(plan):
            raw_hit = self._overridden_by(field_name, remote_key, raw_keys)
            if raw_hit:
                overrides.setdefault(
                    field_name,
                    f"openalex: --oa-filter 中的 {raw_hit} 覆盖了 {field_name} 条件，已忽略后者",
                )
                continue
            parts.append(f"{remote_key}:{value}")
        if raw:
            parts.append(raw)
        return ",".join(parts), list(overrides.items())

    def filter_string(self, plan: QueryPlan) -> tuple[str, list[str]]:
        filter_str, overrides = self._resolve_filters(plan)
        return filter_str, [message for _, message in overrides]

    def build_url(self, query: str, plan: QueryPlan, api_key: str, cursor: str, per_page: int) -> str:
        filter_str, _ = self.filter_string(plan)
        params = {
            "search": query,
            "per_page": str(max(1, min(MAX_PER_PAGE, per_page))),
            "cursor": cursor,
            "select": OPENALEX_SELECT,
        }
        if filter_str:
            params["filter"] = filter_str
        remote_sort = FETCH_SORT_OPENALEX.get(plan.fetch_sort)
        if remote_sort:
            params["sort"] = remote_sort
        if api_key:
            params["api_key"] = api_key
        return f"{API_OPENALEX}/works?{urllib.parse.urlencode(params)}"

    def map_work(self, work: dict) -> Record:
        primary = work.get("primary_location") or {}
        source = primary.get("source") or {}
        oa = work.get("open_access") or {}
        best = work.get("best_oa_location") or {}
        doi = norm_doi(work.get("doi"))
        authors: list[str] = []
        for authorship in work.get("authorships") or []:
            name = ((authorship.get("author") or {}).get("display_name") or "").strip()
            if name:
                authors.append(name)
        return Record(
            doi=doi,
            title=work.get("title"),
            year=work.get("publication_year"),
            publication_date=work.get("publication_date"),
            venue=source.get("display_name"),
            work_type=work.get("type"),
            citation_count=work.get("cited_by_count"),
            abstract=reconstruct_abstract(work.get("abstract_inverted_index")),
            abstract_source=self.name if work.get("abstract_inverted_index") else None,
            authors=authors,
            is_open_access=oa.get("is_oa"),
            open_access_pdf=oa.get("oa_url") or None,
            language=work.get("language"),
            relevance_score=work.get("relevance_score"),
            source=self.name,
            sources=[self.name],
            source_id=work.get("id") or "",
            source_ids={self.name: [work["id"]]} if work.get("id") else {},
            doi_aliases=[doi] if doi else [],
            raw_work_types={self.name: [work["type"]]} if work.get("type") else {},
            landing_page_url=best.get("landing_page_url") or primary.get("landing_page_url"),
            pdf_url=best.get("pdf_url") or primary.get("pdf_url"),
            oa_url=oa.get("oa_url") or None,
        )

    def search(
        self,
        query: str,
        plan: QueryPlan,
        http: Http,
        policy: RetryPolicy,
        cfg: "Config",
        *,
        on_page: Callable[[int], None] | None = None,
    ) -> ProviderResult:
        _, warnings = self.filter_string(plan)
        api_key = cfg.api_keys.get(self.name, "")
        records: list[Record] = []
        total = 0
        cursor: str | None = "*"
        remaining = plan.limit
        fetched = 0
        # 循环条件里显式要求 cursor 非空：只有真拿到 next_cursor 才翻下一页，
        # 否则 None 会被拼进 URL。
        while remaining > 0 and cursor:
            url = self.build_url(query, plan, api_key, cursor, min(MAX_PER_PAGE, remaining))
            payload = decode_json(request_with_backoff(http, url, policy), self.name)
            meta, page = _response_page(payload, self.name)
            fetched += len(page)
            if on_page:
                on_page(fetched)
            if total == 0:
                total = meta.get("count") or 0
            for index, work in enumerate(page, fetched - len(page) + 1):
                record = _map_record(self.map_work, work, self.name)
                if record is not None:
                    _add_retrieval_hit(record, query, index)
                    records.append(record)
            remaining -= len(page)
            if not page:  # 空页不减少 remaining，必须显式退出以免死循环
                break
            next_cursor = meta.get("next_cursor")
            if next_cursor is not None and (not isinstance(next_cursor, str) or next_cursor == cursor):
                raise NetworkError("openalex: next_cursor 必须是新的字符串或 null")
            cursor = next_cursor
        # 远端若返回多于请求的条数（或首页超发），按 --limit 截断
        mapped = len(records)
        records = records[: plan.limit]
        stop = "limit" if fetched >= plan.limit and fetched < total else "exhausted"
        return ProviderResult(total, records, warnings, fetched, mapped, stop)


def _crossref_date(item: dict, diagnostics: list[Diagnostic]) -> tuple[int | None, str | None]:
    selected: list[int | None] = []
    for key in ("published", "issued"):
        block = item.get(key)
        if block is None:
            continue
        if not isinstance(block, dict):
            raise NetworkError(f"{key} 必须是 object 或 null")
        parts = block.get("date-parts")
        if parts is None:
            continue
        if not isinstance(parts, list) or any(
            not isinstance(part, list) or any(n is not None and type(n) is not int for n in part)
            for part in parts
        ):
            raise NetworkError(f"{key}.date-parts 必须是整数或 null 组成的嵌套数组")
        if any(n is None for part in parts for n in part):
            diagnostics.append(
                Diagnostic(
                    "provider_warning",
                    f"{key}.date-parts 含空值，保留可用年份，缺失日期按 null 处理",
                    source="crossref",
                    field=f"{key}.date-parts",
                )
            )
        if not selected and parts and parts[0] and parts[0][0] is not None:
            selected = parts[0]
    if not selected:
        return None, None
    year = selected[0]
    month = selected[1] if len(selected) > 1 else 1
    day = selected[2] if len(selected) > 2 else 1
    publication_date = (
        f"{year:04d}-{month:02d}-{day:02d}"
        if year is not None and month is not None and day is not None
        else None
    )
    return year, publication_date


class _CandidateWindow:
    """单条来源查询按远端顺序保留合格候选，统计覆盖整个已读页面。"""

    def __init__(self, plan: QueryPlan, query: str, matches_language: Callable[[str | None], bool]):
        self.plan = plan
        self.query = query
        self.matches_language = matches_language
        self.budget = plan.limit * (3 if plan.min_citations or plan.language else 1)
        self.records: list[Record] = []
        self.mapped = 0
        self.below_minimum = 0
        self.language_mismatches = 0

    def add(self, record: Record, rank: int) -> None:
        self.mapped += 1
        _add_retrieval_hit(record, self.query, rank)
        if self.plan.min_citations and (record.citation_count or 0) < self.plan.min_citations:
            self.below_minimum += 1
        elif self.plan.language and not self.matches_language(record.language):
            self.language_mismatches += 1
        elif len(self.records) < self.plan.limit:
            self.records.append(record)

    def stop_reason(self, fetched: int, total: int, *, short_page: bool) -> str | None:
        if short_page or fetched >= total:
            return "exhausted"
        if len(self.records) == self.plan.limit:
            return "limit"
        if fetched >= self.budget:
            return "scan_budget" if self.budget > self.plan.limit else "limit"
        return None

    def warnings(self, provider: Provider) -> list[str]:
        warnings = [d.message for d in provider.diagnostics(self.plan, self.query)]
        if self.below_minimum:
            warnings.append(
                f"{provider.name}: --min-citations 为本地过滤（该源不支持按被引过滤），"
                f"剔除 {self.below_minimum} 条；可提高 --limit 补充候选"
            )
        return warnings


class CrossrefProvider(Provider):
    name = "crossref"
    env_key = "CROSSREF_API_KEY"
    requires_api_key = False

    def _resolved_work_type(self, work_type: str | None) -> str | None:
        if not work_type:
            return None
        mapped = CROSSREF_TYPE_MAP.get(work_type.strip(), work_type.strip())
        return mapped if mapped in CROSSREF_SUPPORTED_TYPES else None

    def filter_execution(self, plan: QueryPlan) -> dict[str, str]:
        modes = super().filter_execution(plan)
        for key in ("institution", "oa_only", "raw_filter"):
            if key in modes:
                modes[key] = "unsupported"
        for key in ("min_citations", "language"):
            if key in modes:
                modes[key] = "local"
        if _extract_openalex_id(plan.author, "A"):
            modes["author"] = "unsupported"
        if plan.work_type and self._resolved_work_type(plan.work_type) is None:
            modes["work_type"] = "unsupported"
        return modes

    def diagnostics(self, plan: QueryPlan, query: str) -> list[Diagnostic]:
        result: list[Diagnostic] = []
        for key, mode in self.filter_execution(plan).items():
            if mode != "unsupported":
                continue
            label = UNSUPPORTED_FLAG_LABELS[key]
            msg = (
                f"crossref: {label} ({plan.work_type}) 不受支持，已忽略（仅支持 article/preprint 或 Crossref 原生类型）"
                if key == "work_type"
                else f"crossref: {label} 不受支持，已忽略"
            )
            result.append(Diagnostic("unsupported_filter", msg, self.name, query, key))
        return result

    def structured_filters(self, plan: QueryPlan) -> list[tuple[str, str]]:
        pairs: list[tuple[str, str]] = []
        if plan.year:
            lo, _, hi = plan.year.partition("-")
            hi = hi or lo
            pairs.append(("from-pub-date", f"{lo.strip()}-01-01"))
            pairs.append(("until-pub-date", f"{hi.strip()}-12-31"))
        if plan.journal_issn:
            pairs.append(("issn", plan.journal_issn.strip()))
        resolved_type = self._resolved_work_type(plan.work_type)
        if resolved_type:
            pairs.append(("type", resolved_type))
        return pairs

    def build_url(
        self, query: str, plan: QueryPlan, rows: int, offset: int | str, mailto: str | None
    ) -> str:
        params: dict[str, str] = {
            "query": query,
            "rows": str(max(1, min(CROSSREF_MAX_ROWS, rows))),
        }
        params["cursor" if isinstance(offset, str) else "offset"] = (
            offset if isinstance(offset, str) else str(max(0, offset))
        )
        filters = [f"{k}:{v}" for k, v in self.structured_filters(plan)]
        if filters:
            params["filter"] = ",".join(filters)
        if plan.author and not _extract_openalex_id(plan.author, "A"):
            params["query.author"] = plan.author.strip()
        remote_sort = FETCH_SORT_CROSSREF.get(plan.fetch_sort)
        if remote_sort:
            params["sort"] = remote_sort
            params["order"] = "desc"
        if mailto:
            params["mailto"] = mailto
        return f"{API_CROSSREF}/works?{urllib.parse.urlencode(params)}"

    def map_item(self, item: dict, *, diagnostics: list[Diagnostic] | None = None) -> Record | None:
        year, pub_date = _crossref_date(item, diagnostics if diagnostics is not None else [])
        titles = item.get("title") or []
        title = strip_jats(titles[0]) if titles else None
        doi = norm_doi(item.get("DOI"))
        if not title and not doi:
            return None
        containers = item.get("container-title") or []
        authors: list[str] = []
        for author in item.get("author") or []:
            name = " ".join(part for part in (author.get("given"), author.get("family")) if part).strip()
            if not name:
                name = (author.get("name") or "").strip()
            if name:
                authors.append(name)
        pdf_url = None
        for link in item.get("link") or []:
            if "pdf" in (link.get("content-type") or "").lower():
                pdf_url = link.get("URL")
                break
        return Record(
            doi=doi,
            title=title,
            year=year,
            publication_date=pub_date,
            venue=containers[0] if containers else None,
            work_type={"journal-article": "article", "posted-content": "preprint"}.get(
                item.get("type") or "", item.get("type")
            ),
            citation_count=item.get("is-referenced-by-count"),
            abstract=strip_jats(item.get("abstract")),
            abstract_source=self.name if strip_jats(item.get("abstract")) else None,
            authors=authors,
            is_open_access=None,
            open_access_pdf=pdf_url,
            language=item.get("language") or None,
            relevance_score=item.get("score"),
            source=self.name,
            sources=[self.name],
            source_id=doi or "",
            source_ids={self.name: [doi]} if doi else {},
            doi_aliases=[doi] if doi else [],
            raw_work_types={self.name: [item["type"]]} if item.get("type") else {},
            landing_page_url=item.get("URL") or (f"https://doi.org/{doi}" if doi else None),
            pdf_url=pdf_url,
        )

    def search(
        self,
        query: str,
        plan: QueryPlan,
        http: Http,
        policy: RetryPolicy,
        cfg: "Config",
        *,
        on_page: Callable[[int], None] | None = None,
    ) -> ProviderResult:
        wanted = (plan.language or "").strip().lower()
        window = _CandidateWindow(
            plan, query, lambda language: (language or "").lower().startswith(wanted)
        )
        diagnostics: list[Diagnostic] = []
        missing_titles = 0
        total = 0
        cursor = "*"
        fetched = 0
        while True:
            rows = min(CROSSREF_PAGE_SIZE, window.budget - fetched)
            url = self.build_url(query, plan, rows, cursor, cfg.mailto)
            payload = decode_json(request_with_backoff(http, url, policy), self.name)
            message, items = _response_page(payload, self.name)
            if total == 0:
                total = message.get("total-results") or 0
            fetched += len(items)
            if on_page and items:
                on_page(fetched)
            for index, item in enumerate(items, fetched - len(items) + 1):
                raw_doi = item.get("DOI")
                identity = (norm_doi(raw_doi) if isinstance(raw_doi, str) else None) or f"第 {index} 条记录"
                start = len(diagnostics)
                try:
                    record = _map_record(
                        functools.partial(self.map_item, diagnostics=diagnostics), item, self.name
                    )
                except NetworkError as exc:
                    raise NetworkError(f"crossref: {identity}: {exc}") from exc
                for diagnostic in diagnostics[start:]:
                    diagnostic.query = query
                    diagnostic.message = f"crossref: {identity}: {diagnostic.message}"
                if record is None:
                    continue
                if not record.title:
                    missing_titles += 1
                window.add(record, index)

            stop = window.stop_reason(fetched, total, short_page=len(items) < rows)
            if stop is not None:
                break
            next_cursor = message.get("next-cursor")
            if not isinstance(next_cursor, str) or not next_cursor or next_cursor == cursor:
                raise NetworkError("crossref: 分页响应缺少新的 next-cursor")
            cursor = next_cursor

        if missing_titles:
            diagnostics.append(
                Diagnostic(
                    "provider_warning",
                    f"crossref: {missing_titles} 条含 DOI 的映射候选缺少标题，已保留",
                    self.name,
                    query,
                    "title",
                )
            )
        warnings = window.warnings(self)
        if plan.language:
            warnings.append(
                f"crossref: --language 为本地过滤，剔除 {window.language_mismatches} 条"
                "（该源 language 字段稀疏，召回不可靠；可提高 --limit 补充候选）"
            )
        return ProviderResult(total, window.records, warnings, fetched, window.mapped, stop, diagnostics)


def _epmc_integer(value: Any) -> int | None:
    if value is None or value == "":
        return None
    if type(value) is int or (isinstance(value, str) and value.isascii() and value.isdigit()):
        return int(value)
    raise ValueError("Europe PMC 数值字段必须是整数或数字字符串")


class EuropePMCProvider(Provider):
    name = "europepmc"

    def filter_execution(self, plan: QueryPlan) -> dict[str, str]:
        modes = super().filter_execution(plan)
        for key in ("institution", "raw_filter", "work_type"):
            if key in modes:
                modes[key] = "unsupported"
        for key in ("min_citations", "language"):
            if key in modes:
                modes[key] = "local"
        if _extract_openalex_id(plan.author, "A"):
            modes["author"] = "unsupported"
        if plan.fetch_sort != "relevance":
            modes["fetch_sort"] = "unsupported"
        return modes

    def diagnostics(self, plan: QueryPlan, query: str) -> list[Diagnostic]:
        return [
            Diagnostic(
                "unsupported_filter",
                f"europepmc: {UNSUPPORTED_FLAG_LABELS[key]} 不受支持，已忽略",
                self.name,
                query,
                key,
            )
            for key, mode in self.filter_execution(plan).items()
            if mode == "unsupported"
        ]

    def compile_query(self, query: str, plan: QueryPlan) -> str:
        parts = [f"({query})"]
        if plan.year:
            lo, _, hi = plan.year.partition("-")
            parts.append(f"PUB_YEAR:[{lo} TO {hi or lo}]")
        if plan.oa_only:
            parts.append("OPEN_ACCESS:Y")
        for key, value in (("AUTH", plan.author), ("ISSN", plan.journal_issn)):
            if value and not (key == "AUTH" and _extract_openalex_id(value, "A")):
                parts.append(f"{key}:{_quote_query_term(value)}")
        return " AND ".join(parts)

    def map_item(self, item: dict) -> Record | None:
        identifier, source = item.get("id"), item.get("source")
        if not isinstance(identifier, str) or not isinstance(source, str) or not identifier or not source:
            raise ValueError("Europe PMC 记录缺少 id/source")
        doi = norm_doi(item.get("doi"))
        abstract = strip_jats(item.get("abstractText"))
        types = (item.get("pubTypeList") or {}).get("pubType") or []
        if not isinstance(types, list) or any(not isinstance(t, str) for t in types):
            raise ValueError("Europe PMC pubType 必须是字符串数组")
        work_type = (
            "preprint"
            if source == "PPR"
            else ("review" if "Review" in types else "article" if "Journal Article" in types else None)
        )
        journal = ((item.get("journalInfo") or {}).get("journal") or {}).get("title")
        return Record(
            doi=doi,
            title=strip_jats(item.get("title")),
            year=_epmc_integer(item.get("pubYear")),
            publication_date=item.get("firstPublicationDate"),
            venue=journal,
            citation_count=_epmc_integer(item.get("citedByCount")),
            abstract=abstract,
            abstract_source=self.name if abstract else None,
            authors=[
                a["fullName"] for a in (item.get("authorList") or {}).get("author", []) if a.get("fullName")
            ],
            is_open_access={"Y": True, "N": False}.get(item.get("isOpenAccess") or ""),
            language={"eng": "en", "chi": "zh", "zho": "zh"}.get(
                item.get("language") or "", item.get("language")
            ),
            work_type=work_type,
            source=self.name,
            sources=[self.name],
            source_id=f"{source}:{identifier}",
            source_ids={self.name: [f"{source}:{identifier}"]},
            doi_aliases=[doi] if doi else [],
            raw_work_types={self.name: types} if types else {},
            landing_page_url=f"https://europepmc.org/article/{urllib.parse.quote(source)}/{urllib.parse.quote(identifier)}",
        )

    def search(
        self,
        query: str,
        plan: QueryPlan,
        http: Http,
        policy: RetryPolicy,
        cfg: "Config",
        *,
        on_page: Callable[[int], None] | None = None,
    ) -> ProviderResult:
        window = _CandidateWindow(plan, query, lambda language: language == plan.language)
        fetched = 0
        cursor = "*"
        while True:
            size = min(MAX_PER_PAGE, window.budget - fetched)
            url = _epmc_url(self.compile_query(query, plan), {"cursorMark": cursor, "pageSize": str(size)})
            payload = decode_json(request_with_backoff(http, url, policy), self.name)
            items = _epmc_page(payload)
            total = payload["hitCount"]
            fetched += len(items)
            if on_page:
                on_page(fetched)
            for index, item in enumerate(items, fetched - len(items) + 1):
                record = _map_record(self.map_item, item, self.name)
                if record is not None:
                    window.add(record, index)

            stop = window.stop_reason(fetched, total, short_page=len(items) < size)
            if stop is not None:
                break
            next_cursor = payload.get("nextCursorMark")
            if not isinstance(next_cursor, str) or not next_cursor or next_cursor == cursor:
                raise NetworkError("europepmc: 分页响应缺少新的 nextCursorMark")
            cursor = next_cursor

        warnings = window.warnings(self)
        if plan.language:
            warnings.append(
                f"europepmc: --language 为本地过滤，剔除 {window.language_mismatches} 条；可提高 --limit 补充候选"
            )
        return ProviderResult(total, window.records, warnings, fetched, window.mapped, stop)


def _quote_query_term(term: str) -> str:
    return '"' + term.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _queries_for(plan: QueryPlan, source: str) -> list[str]:
    queries = list(plan.queries)
    if plan.concepts:
        groups = plan.concepts
        if source == "crossref":
            # 按同义词位置轮换，不向 query 发送另一来源的 Boolean 语法。
            for index in range(max(map(len, groups))):
                queries.append(" ".join(_quote_query_term(group[index % len(group)]) for group in groups))
            if len(groups) > 2:
                queries.append(" ".join(_quote_query_term(group[0]) for group in groups[:2]))
        else:
            prefix = "TITLE_ABS:" if source == "europepmc" else ""
            clauses = [
                "(" + " OR ".join(prefix + _quote_query_term(term) for term in group) + ")"
                for group in groups
            ]
            queries.append(" AND ".join(clauses))
            if len(clauses) > 2:
                queries.append(" AND ".join(clauses[:2]))
    return list(dict.fromkeys(queries))


PROVIDERS: dict[str, Provider] = {
    OpenAlexProvider.name: OpenAlexProvider(),
    CrossrefProvider.name: CrossrefProvider(),
    EuropePMCProvider.name: EuropePMCProvider(),
}
