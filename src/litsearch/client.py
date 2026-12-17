"""Client domain module."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, replace
from threading import Event
from typing import Any, Callable
from uuid import uuid4

from ._version import __version__
from .config import _validate_config, check_keys, validate_plan
from .http import Http, RetryPolicy, check_cancelled, decode_json, request_with_backoff
from .merge import merge_records, norm_doi
from .models import (
    ABSTRACT_BATCH_SIZE,
    MAX_PER_PAGE,
    SCHEMA_VERSION,
    Candidate,
    Config,
    Diagnostic,
    EnrichmentStats,
    MergeStats,
    NetworkError,
    QueryExecution,
    QueryPlan,
    Record,
    Report,
    ScreeningRules,
    SearchProgress,
    SearchResult,
    UsageError,
)
from .providers import PROVIDERS, _epmc_page, _epmc_url, _queries_for, _quote_query_term, strip_jats
from .ranking import _rank_and_limit, _ranking_groups, apply_filters
from .screening import Snapshot, _json_count, matches_selection

type SourceBatch = tuple[list[Record], list[QueryExecution], list[Diagnostic]]


class SearchClient:
    """完整检索入口；配置和 transport 显式注入，结果通过返回值交付。"""

    def __init__(
        self,
        config: "Config",
        http: Http | None = None,
        *,
        retry: RetryPolicy | None = None,
        cancel_event: Event | None = None,
        on_progress: Callable[[SearchProgress], None] | None = None,
    ) -> None:
        _validate_config(config)
        self.config = config
        self.http = http if http is not None else Http()
        if cancel_event is not None:
            self.http = replace(self.http, cancel_event=cancel_event)
        self.on_progress = on_progress
        self.retry = retry if retry is not None else RetryPolicy()
        self._abstract_cache: dict[str, str | None] = {}

    def _fetch_abstracts(self, dois: list[str]) -> dict[str, str | None]:
        query = " OR ".join(f"DOI:{_quote_query_term(doi)}" for doi in dois)
        abstracts: dict[str, str | None] = dict.fromkeys(dois)
        cursor = "*"
        fetched = 0
        while True:
            url = _epmc_url(query, {"pageSize": str(MAX_PER_PAGE), "cursorMark": cursor})
            payload = decode_json(request_with_backoff(self.http, url, self.retry), "europepmc")
            items = _epmc_page(payload)
            fetched += len(items)
            for item in items:
                remote_doi = item.get("doi")
                if remote_doi is not None and not isinstance(remote_doi, str):
                    raise NetworkError("europepmc: doi 必须是字符串或 null")
                doi = norm_doi(remote_doi)
                if doi is None or doi not in abstracts:
                    continue
                value = item.get("abstractText")
                if value is not None and not isinstance(value, str):
                    raise NetworkError("europepmc: abstractText 必须是字符串或 null")
                if not abstracts[doi]:
                    abstracts[doi] = strip_jats(value)
            if fetched >= payload["hitCount"]:
                return abstracts
            next_cursor = payload.get("nextCursorMark")
            if not items or not isinstance(next_cursor, str) or not next_cursor or next_cursor == cursor:
                raise NetworkError("europepmc: 摘要分页响应缺少新的 nextCursorMark")
            cursor = next_cursor

    def _enrich(self, records: list[Record], budget: int, cache: dict[str, str | None]) -> EnrichmentStats:
        stats = EnrichmentStats()
        eligible: list[tuple[Record, str]] = []
        for record in records:
            doi = norm_doi(record.doi)
            if not record.abstract and doi:
                eligible.append((record, doi))
        cached = set(cache)
        uncached = list(dict.fromkeys(doi for _, doi in eligible if doi not in cached))[:budget]
        for offset in range(0, len(uncached), ABSTRACT_BATCH_SIZE):
            batch = uncached[offset : offset + ABSTRACT_BATCH_SIZE]
            cache.update(self._fetch_abstracts(batch))
            stats.requested += len(batch)
        for record, doi in eligible:
            if doi not in cache:
                stats.budget_skipped += 1
                continue
            if doi in cached:
                stats.cache_hits += 1
            cached.add(doi)
            abstract = cache[doi]
            if abstract:
                record.abstract = abstract
                record.abstract_source = "europepmc"
                stats.filled += 1
            else:
                stats.not_found += 1
        return stats

    def enrich_snapshot(
        self,
        snapshot: Snapshot,
        rec_ids: list[str],
        *,
        budget: int | None = None,
        rules: ScreeningRules | None = None,
        only_bucket_b: bool = True,
    ) -> Snapshot:
        """为选中的复核候选补摘要，返回继承候选 ID 与 DOI 查询状态的快照。"""
        if type(only_bucket_b) is not bool:
            raise UsageError("only_bucket_b 必须是布尔值")
        targets = snapshot.enrichment_targets(rec_ids, rules, only_bucket_b=only_bucket_b)
        if budget is None:
            budget = len(rec_ids)
        if not _json_count(budget):
            raise UsageError("摘要补齐预算必须是非负整数")
        cache = dict(snapshot.abstract_cache)
        stats = self._enrich(list(targets.values()), budget, cache)
        records = [
            Candidate(item.rec_id, targets.get(item.rec_id, item.record)) for item in snapshot.records
        ]
        return replace(
            snapshot,
            records=records,
            snapshot_id=uuid4().hex,
            parent_snapshot_id=snapshot.snapshot_id,
            abstract_cache=cache,
            enrichment=stats,
        )

    def explain(self, plan: QueryPlan) -> dict[str, Any]:
        plan = validate_plan(plan)
        return {
            "version": __version__,
            "schema_version": SCHEMA_VERSION,
            "plan": asdict(plan),
            "config_origins": dict(self.config.origins),
            "compiled_queries": [
                {"source": name, "query": query, "remote_query": PROVIDERS[name].compile_query(query, plan)}
                for name in plan.sources
                for query in _queries_for(plan, name)
            ],
            "sources": [
                {
                    "source": name,
                    "key_configured": bool(self.config.api_keys.get(name)),
                    "requires_api_key": PROVIDERS[name].requires_api_key,
                    "query_count": len(_queries_for(plan, name)),
                    "filter_execution": PROVIDERS[name].filter_execution(plan),
                }
                for name in plan.sources
            ],
            "diagnostics": [
                asdict(d)
                for name in plan.sources
                for query in _queries_for(plan, name)
                for d in PROVIDERS[name].diagnostics(plan, query)
            ],
        }

    def _fetch_source(self, plan: QueryPlan, name: str, http: Http) -> SourceBatch:
        records: list[Record] = []
        executions: list[QueryExecution] = []
        diagnostics: list[Diagnostic] = []
        provider = PROVIDERS[name]
        queries = _queries_for(plan, name)
        fetched = 0

        def report_page(count: int) -> None:
            if self.on_progress:
                self.on_progress(SearchProgress("fetch", name, index, len(queries), fetched + count))
            check_cancelled(http.cancel_event)

        for index, query in enumerate(queries, 1):
            check_cancelled(http.cancel_event)
            current = provider.diagnostics(plan, query)
            report_page(0)
            result = provider.search(query, plan, http, self.retry, self.config, on_page=report_page)
            fetched += result.fetched_count
            current.extend(result.diagnostics)
            executions.append(
                QueryExecution(
                    name,
                    query,
                    result.total,
                    result.fetched_count,
                    result.mapped_count,
                    len(result.records),
                    result.stop_reason,
                    provider.filter_execution(plan),
                )
            )
            records.extend(result.records)
            for warning in result.warnings:
                if not any(d.message == warning for d in current):
                    current.append(Diagnostic("provider_warning", warning, name, query))
            if result.stop_reason != "exhausted":
                local_fields = [
                    key for key, mode in provider.filter_execution(plan).items() if mode == "local"
                ]
                reason = (
                    "耗尽 scan_budget 扫描预算"
                    if result.stop_reason == "scan_budget"
                    else "到达 limit 候选窗口"
                )
                detail = f"；来源本地条件：{', '.join(local_fields)}" if local_fields else ""
                current.append(
                    Diagnostic(
                        "fetch_window_limited",
                        f"{name}: 「{query}」远端共 {result.total} 篇，"
                        f"只考察了前 {result.fetched_count} 篇；{reason}{detail}；"
                        f"映射 {result.mapped_count} 篇，保留 {len(result.records)} 篇"
                        "（提高 --limit 可取更多候选，或调整筛选条件）",
                        name,
                        query,
                    )
                )
            diagnostics.extend(current)
        return records, executions, diagnostics

    def _fetch(self, plan: QueryPlan) -> SourceBatch:
        if len(plan.sources) == 1:
            return self._fetch_source(plan, plan.sources[0], self.http)

        cancel = self.http.cancel_event or Event()
        with ThreadPoolExecutor(max_workers=len(plan.sources)) as pool:
            futures = [
                pool.submit(self._fetch_source, plan, name, replace(self.http, cancel_event=cancel))
                for name in plan.sources
            ]
            # 按完成顺序处理失败，按计划顺序汇总成功结果。
            try:
                for done in as_completed(futures):
                    done.result()
            except BaseException:
                cancel.set()
                raise

        records: list[Record] = []
        executions: list[QueryExecution] = []
        diagnostics: list[Diagnostic] = []
        for future in futures:
            batch, queries, messages = future.result()
            records.extend(batch)
            executions.extend(queries)
            diagnostics.extend(messages)
        return records, executions, diagnostics

    def _collect(
        self, plan: QueryPlan
    ) -> tuple[list[Record], MergeStats, list[QueryExecution], list[Diagnostic]]:
        preflight = [
            d
            for name in plan.sources
            for query in _queries_for(plan, name)
            for d in PROVIDERS[name].diagnostics(plan, query)
        ]
        if plan.strict_filters and preflight:
            raise UsageError("严格筛选模式拒绝忽略或覆盖条件：" + preflight[0].message)
        check_keys(plan.sources, self.config)
        raw, executions, diagnostics = self._fetch(plan)
        if self.on_progress:
            self.on_progress(
                SearchProgress("merge", fetched_count=sum(q.fetched_count for q in executions))
            )
        check_cancelled(self.http.cancel_event)
        merged, stats = merge_records(raw, policy=plan.merge_policy)
        check_cancelled(self.http.cancel_event)
        return merged, stats, executions, diagnostics

    def capture(self, plan: QueryPlan) -> Snapshot:
        plan = validate_plan(plan)
        records, stats, executions, diagnostics = self._collect(plan)
        queries = [
            {
                **asdict(execution),
                "remote_query": PROVIDERS[execution.source].compile_query(execution.query, plan),
            }
            for execution in executions
        ]
        return Snapshot(
            records=[Candidate(f"r{index}", record) for index, record in enumerate(records, 1)],
            snapshot_id=uuid4().hex,
            plan=plan,
            queries=queries,
            merge_stats=stats,
            diagnostics=diagnostics,
        )

    def search(self, plan: QueryPlan) -> SearchResult:
        plan = validate_plan(plan)
        merged, stats, executions, diagnostics = self._collect(plan)
        enrichment = (
            self._enrich(merged, plan.enrich_abstracts, self._abstract_cache)
            if plan.enrich_abstracts
            else EnrichmentStats()
        )
        if enrichment.not_found:
            diagnostics.append(
                Diagnostic(
                    "abstract_not_found",
                    f"europepmc: {enrichment.not_found} 条候选未找到可用摘要",
                    source="europepmc",
                )
            )
        if enrichment.budget_skipped:
            diagnostics.append(
                Diagnostic(
                    "enrichment_budget_limited",
                    f"摘要补全预算用尽，跳过 {enrichment.budget_skipped} 条候选",
                    field="enrich_abstracts",
                )
            )
        groups = _ranking_groups(plan)
        selected = [record for record in merged if matches_selection(record, plan, groups)]
        filtered, filter_stats = apply_filters(selected, plan.require, plan.exclude)
        if not filtered:
            if merged and not selected:
                diagnostics.append(Diagnostic("empty_results", "本地文本、摘要或分桶条件筛选后为空"))
            elif merged:
                diagnostics.append(
                    Diagnostic(
                        "empty_results",
                        f"合并后 {len(selected)} 篇经 require/exclude 主题过滤后为空；"
                        "请检查 filter_stats 各组保留量并调整主题条件",
                        field="require/exclude",
                    )
                )
            else:
                for execution in executions:
                    if execution.remote_total == 0:
                        reason = "远端无命中，请调整检索词或远端条件"
                    elif execution.mapped_count == 0:
                        reason = f"已扫描 {execution.fetched_count} 篇，映射未产生有效记录"
                    elif execution.returned_count == 0:
                        reason = f"已扫描 {execution.fetched_count} 篇，来源本地条件筛空，请调整条件或提高 --limit"
                    else:
                        reason = "候选缺少可合并身份，合并后为空"
                    diagnostics.append(
                        Diagnostic(
                            "empty_results",
                            f"{execution.source}: 「{execution.query}」{reason}",
                            execution.source,
                            execution.query,
                        )
                    )
        ranked, truncated = _rank_and_limit(filtered, plan)
        ordered = [record for _, record in ranked[: len(ranked) - truncated]]
        if truncated:
            diagnostics.append(
                Diagnostic(
                    "results_truncated",
                    f"过滤后 {filter_stats.after} 篇，按 --max-results "
                    f"{plan.max_results} 截断掉 {truncated} 篇",
                )
            )
        missing_doi = sum(not norm_doi(r.doi) for r in ordered)
        if missing_doi:
            diagnostics.append(
                Diagnostic(
                    "missing_doi",
                    f"{missing_doi} 条无 DOI，未写入 DOI 列表",
                )
            )
        totals = [(f"{e.source} · {e.query}", e.remote_total) for e in executions]
        report = Report(plan, totals, stats, filter_stats, truncated, executions, diagnostics)
        report.enrichment = enrichment
        return SearchResult(ordered, report)
