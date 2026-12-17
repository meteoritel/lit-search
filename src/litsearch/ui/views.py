"""浏览器表单、完整题录和下载共享同一份筛选结果。"""

from __future__ import annotations

import json
import os
import re
import shlex
import sys
from dataclasses import asdict, dataclass, replace
from typing import Any

from ..config import preset_plan, validate_plan
from ..models import Config, QueryPlan, ScreeningRules, UsageError
from ..render import render_text
from ..screening import Snapshot

FORM_FIELDS = ("queries", "sources", "year", "limit", "oa_only", "concepts", "sort", "require", "exclude")
VIEW_FIELDS = ("local_text", "has_abstract", "only_a")
SNAPSHOT_NAME = "litsearch.snapshot.json"
DOWNLOADS = {
    "json": ("litsearch.json", "application/json"),
    "csv": ("litsearch.csv", "text/csv"),
    "md": ("litsearch.md", "text/markdown"),
    "doi": ("litsearch.doi.txt", "text/plain"),
    "snapshot": (SNAPSHOT_NAME, "application/json"),
}


def defaults(config: Config) -> list[str]:
    sources = ["crossref", "europepmc"]
    if config.api_keys.get("openalex"):
        sources.append("openalex")
    return sources


def form_values(plan: QueryPlan) -> dict[str, Any]:
    return {name: getattr(plan, name) for name in FORM_FIELDS}


def search_plan(body: dict, config: Config) -> QueryPlan:
    preset = body.get("preset")
    if preset is not None and (not isinstance(preset, str) or preset not in config.presets):
        raise UsageError("找不到指定预设")
    base = preset_plan(config.presets[preset] if preset else {}, defaults(config), sort="hybrid")
    options = {name: body[name] for name in (*FORM_FIELDS, *VIEW_FIELDS) if name in body}
    return validate_plan(replace(base, **options, max_results=None, enrich_abstracts=0))


def default_sort(snapshot: Snapshot) -> str:
    return "hybrid" if all(item.record.retrieval_hits for item in snapshot.records) else "bm25"


def snapshot_info(snapshot: Snapshot) -> dict:
    return {
        "snapshot_id": snapshot.snapshot_id,
        "count": len(snapshot.records),
        "plan": form_values(snapshot.plan) if snapshot.plan else None,
        "default_sort": default_sort(snapshot),
    }


@dataclass(frozen=True)
class View:
    rules: ScreeningRules
    page: int = 1
    page_size: int = 20

    @classmethod
    def parse(cls, body: dict, *, sort: str) -> View:
        page, size = body.get("page", 1), body.get("page_size", 20)
        if type(page) is not int or page < 1 or type(size) is not int or not 1 <= size <= 100:
            raise UsageError("页码须为正整数，每页可显示 1 至 100 条")
        rules = ScreeningRules(
            sort=body.get("sort", sort),
            require=body.get("require", []),
            exclude=body.get("exclude", []),
            local_text=body.get("local_text", ""),
            has_abstract=body.get("has_abstract", False),
            only_a=body.get("only_a", False),
        )
        return cls(rules, page, size)

    def display(self, snapshot: Snapshot) -> dict:
        result = snapshot.screen(self.rules)
        count = len(result.records)
        pages = max(1, (count + self.page_size - 1) // self.page_size)
        page = min(pages, self.page)
        start = (page - 1) * self.page_size
        records = []
        for item in result.records[start : start + self.page_size]:
            bucket, reasons, status = result.review(item.record)
            records.append(
                {
                    **asdict(item.record),
                    "rec_id": item.rec_id,
                    "bucket": bucket,
                    "bucket_reasons": reasons,
                    "enrichment_status": status,
                    "enrichment_eligible": status in ("pending", "cached"),
                }
            )
        return {
            "snapshot": snapshot_info(snapshot),
            "records": records,
            "page": page,
            "pages": pages,
            "count": count,
            "sort": result.rules.sort,
            "filter_stats": asdict(result.filter_stats),
            "enrichment": asdict(snapshot.enrichment),
            "diagnostics": [asdict(d) for d in snapshot.diagnostics],
            "cli": command(snapshot, result.rules),
        }

    def download(self, snapshot: Snapshot, fmt: str) -> bytes:
        if fmt == "snapshot":
            return json.dumps(snapshot.to_dict(), ensure_ascii=False, allow_nan=False).encode()
        result = snapshot.screen(self.rules)
        records = [item.record for item in result.records]
        return render_text(fmt, result.report(), records).encode()


def command(snapshot: Snapshot, rules: ScreeningRules) -> str:
    plan = snapshot.plan
    if getattr(sys, "frozen", False):
        executable = r".\litsearch.exe" if os.name == "nt" else "./litsearch"
    else:
        executable = "litsearch"
    args = [executable]
    if plan is None or snapshot.parent_snapshot_id:
        args.extend(["--from-json", SNAPSHOT_NAME, "--view", "digest"])
    else:
        args.extend(["--source", ",".join(plan.sources), "--limit", str(plan.limit), "--stdout"])
        for name, flag in (
            ("year", "year"),
            ("author", "author"),
            ("institution", "institution"),
            ("journal_issn", "journal-issn"),
            ("work_type", "type"),
            ("language", "language"),
            ("raw_filter", "oa-filter"),
            ("min_citations", "min-citations"),
        ):
            value = getattr(plan, name)
            if value is not None:
                args.append(f"--{flag}={value}")
        if plan.oa_only:
            args.append("--oa-only")
        if plan.strict_filters:
            args.append("--strict-filters")
        if plan.merge_policy != "title":
            args.extend(["--merge-policy", plan.merge_policy])
        if plan.fetch_sort != "relevance":
            args.extend(["--fetch-sort", plan.fetch_sort])
        for group in plan.concepts:
            args.append("--concept=" + ",".join(group))
    args.extend(["--sort", rules.sort])
    for group in rules.require:
        args.append("--require=" + ",".join(group))
    if rules.exclude:
        args.append("--exclude=" + ",".join(rules.exclude))
    if rules.local_text:
        args.append("--local-text=" + rules.local_text)
    if rules.has_abstract:
        args.append("--has-abstract")
    if rules.only_a:
        args.append("--only-a")
    if plan and not snapshot.parent_snapshot_id and plan.queries:
        args.extend(["--", *plan.queries])
    if os.name != "nt":
        return shlex.join(args)
    # PowerShell 也将弯引号作为字符串定界符。
    quoted = []
    for arg in args:
        if arg == args[0] or re.fullmatch(r"[\w.,=-]+", arg):
            quoted.append(arg)
        else:
            quoted.append("'" + re.sub("[‘’‚‛']", r"\g<0>\g<0>", arg) + "'")
    return " ".join(quoted)
