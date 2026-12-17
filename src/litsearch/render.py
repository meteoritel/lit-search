"""Render domain module."""

from __future__ import annotations

import argparse
import csv
import datetime as _dt
import hashlib
import io
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from .config import _absolute_path, _output_directory
from .merge import norm_doi
from .models import (
    RECORD_FIELDS,
    RENDER_SUFFIXES,
    Config,
    OutputError,
    QueryPlan,
    Record,
    Report,
    UsageError,
    _result_payload,
)


def format_authors(authors: list[str], limit: int = 3) -> str:
    if not authors:
        return ""
    if len(authors) <= limit:
        return "; ".join(authors)
    return f"{authors[0]} et al."


def _cell(text: Any) -> str:
    return str(text if text is not None else "").replace("|", "\\|").replace("\n", " ")


def _render_suffix(main_path: Path) -> str:
    suffix = main_path.suffix.lower()
    if suffix not in RENDER_SUFFIXES:
        raise UsageError(
            f"输出后缀必须是 {' / '.join(RENDER_SUFFIXES)}，收到 {suffix or '（无后缀）'}：{main_path}"
        )
    return suffix


def render_markdown(report: Report, records: list[Record]) -> str:
    plan = report.plan
    today = report.generated
    heading = plan.title or (plan.queries[0] if plan.queries else "文献清单")
    lines: list[str] = [f"# {heading}", "", f"> 最近更新：{today}。", ""]

    lines.append("## 检索说明")
    lines.append("")
    lines.append(f"- 数据来源：{'、'.join(plan.sources)}")
    lines.append(f"- 年份范围：{plan.year or '不限'}")
    lines.append(f"- 每个查询抓取候选：{plan.limit} 条")
    if plan.max_results is not None:
        lines.append(f"- 产出上限：{plan.max_results} 条")
    if plan.min_citations is not None:
        lines.append(f"- 最低被引数：{plan.min_citations}")
    for label, value in (
        ("作者", plan.author),
        ("机构", plan.institution),
        ("期刊 ISSN", plan.journal_issn),
        ("类型", plan.work_type),
        ("语言", plan.language),
    ):
        if value:
            lines.append(f"- {label}：{value}")
    if plan.oa_only:
        lines.append("- 仅开放获取")
    if plan.raw_filter:
        lines.append(f"- 原始 filter：`{plan.raw_filter}`")
    if plan.local_text:
        lines.append(f"- 本地查找：{plan.local_text}")
    if plan.has_abstract:
        lines.append("- 仅看有摘要的候选")
    if plan.only_a:
        lines.append("- 仅看复核 A 桶")
    if plan.require:
        groups = "；".join(" 或 ".join(g) for g in plan.require)
        lines.append(f"- 相关性分组过滤（须命中全部组）：{groups}")
    if plan.exclude:
        lines.append(f"- 排除词：{'、'.join(plan.exclude)}")
    lines.append(f"- 远端抓取排序：{plan.fetch_sort}")
    lines.append(f"- 展示排序：{plan.sort}")
    lines.append("")

    lines.append("各查询命中数（远端原始 total）：")
    lines.append("")
    for label, total in report.totals:
        lines.append(f"- `{label}` → {total} 篇")
    lines.append("")

    stats = report.stats
    fstats = report.filters
    lines.append("合并与过滤：")
    lines.append("")
    if report.queries:
        lines.append(f"- 远端返回候选 {sum(e.fetched_count for e in report.queries)} 条")
    lines.append(f"- 进入合并的候选 {stats.total_in} 条")
    if stats.doi_merged:
        lines.append(f"- 按 DOI 合并掉 {stats.doi_merged} 条（跨源同一文章）")
    if stats.title_merged:
        lines.append(f"- 按标题合并掉 {stats.title_merged} 条（同一论文的不同版本）")
    if stats.dropped_no_id:
        lines.append(f"- 丢弃 {stats.dropped_no_id} 条（既无 DOI 也无标题）")
    if plan.exclude:
        lines.append(f"- 排除词刷掉 {fstats.excluded} 条，剩 {fstats.passed_exclude} 条")
    for index, (group, kept) in enumerate(zip(plan.require, fstats.per_group), 1):
        lines.append(f"- 单看第 {index} 组「{' 或 '.join(group)}」可留 {kept} 条")
    if plan.require:
        lines.append(f"- 命中全部 require 组后剩 {fstats.after} 条")
    lines.append(f"- 过滤后保留 **{len(records)} 篇**（{plan.sort} 降序）")
    if report.truncated:
        lines.append(
            f"- 另有 {report.truncated} 篇被 --max-results {plan.max_results} 截断（提高该值可放出）"
        )
    lines.append("")

    if report.diagnostics:
        lines.extend(["## 诊断", ""])
        lines.extend(f"- `{d.code}`：{d.message}" for d in report.diagnostics)
        lines.append("")

    multi_source = len(plan.sources) > 1
    columns = ["#", "年份", "标题", "作者", "期刊", "被引", "DOI", "开放获取"]
    if multi_source:
        columns.append("来源")
    lines.append("| " + " | ".join(columns) + " |")
    lines.append("|" + "|".join(["---"] * len(columns)) + "|")
    for index, rec in enumerate(records, 1):
        cells = [
            str(index),
            _cell(rec.year),
            _cell(rec.title),
            _cell(format_authors(rec.authors)),
            _cell(rec.venue),
            _cell(rec.citation_count if rec.citation_count is not None else ""),
            _cell(rec.doi),
            "是" if rec.is_open_access else "",
        ]
        if multi_source:
            cells.append(_cell("/".join(rec.sources)))
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def render_csv(records: list[Record]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(list(RECORD_FIELDS))
    for rec in records:
        row = []
        for name in RECORD_FIELDS:
            value = getattr(rec, name)
            if isinstance(value, dict) or name == "retrieval_hits":
                value = json.dumps(value, ensure_ascii=False, sort_keys=True)
            elif isinstance(value, list):
                value = "; ".join(str(v) for v in value)
            row.append("" if value is None else value)
        writer.writerow(row)
    return buf.getvalue()


def render_json(report: Report, records: list[Record]) -> str:
    return json.dumps(_result_payload(report, records), ensure_ascii=False, indent=2)


def render_doi_list(records: list[Record]) -> tuple[str, int]:
    """每行一个裸 DOI，无表头。返回 (文本, 无 DOI 而被排除的条数)。"""
    dois: list[str] = []
    missing = 0
    for rec in records:
        doi = norm_doi(rec.doi)
        if doi:
            dois.append(doi)
        else:
            missing += 1
    return "\n".join(dois) + ("\n" if dois else ""), missing


def query_slug(queries: list[str], title: str | None = None, max_len: int = 48) -> str:
    """生成文件名片段，优先用 --title，否则用第一个查询。

    三个约束：
    - 保留 Unicode 词字符（`\\w` 含中文），否则中文课题会退化成 'query'，
      同一天跑两个中文课题就会互相覆盖；
    - 按 '-' 边界截断，避免出现 '...marine-bacter' 这种切了一半的单词；
    - 万一连一个词字符都没有（标题全是标点），补短哈希，保证不同课题不撞名。
    """
    base = (title or "").strip() or (queries[0].strip() if queries else "")
    slug = re.sub(r"[^\w]+", "-", base.lower(), flags=re.UNICODE).strip("-_")
    if len(slug) > max_len:
        slug = slug[:max_len].rstrip("-_")
        cut = slug.rfind("-")
        if cut > max_len // 2:  # 只在回退幅度不大时才退到词边界
            slug = slug[:cut]
    if not slug:
        if not base:
            return "query"
        return f"query-{hashlib.sha1(base.encode('utf-8')).hexdigest()[:8]}"
    return slug


def _check_output_paths(paths: list[Path], overwrite: bool) -> None:
    for index, path in enumerate(paths):
        if any(
            path.resolve() == other.resolve() or (path.exists() and other.exists() and path.samefile(other))
            for other in paths[:index]
        ):
            raise UsageError("主输出与 DOI 列表不能使用同一个文件")
        if path.is_dir():
            raise UsageError(f"输出目标是目录：{path}（请指定文件路径）")
        if path.exists() and not overwrite:
            raise UsageError(f"输出目标已存在：{path}（覆盖文件请使用 --overwrite）")
        for parent in path.parents:
            if parent.exists() and not parent.is_dir():
                raise UsageError(f"输出父路径不是目录：{parent}")


def resolve_outputs(
    args: argparse.Namespace, cfg: Config, plan: QueryPlan, cwd: Path | None = None
) -> tuple[Path | None, Path | None]:
    """返回 (主输出路径, DOI 列表路径)；--stdout 时两者均为 None。"""
    if args.stdout:
        return None, None

    base_dir = (Path.cwd() if cwd is None else cwd).resolve()
    out_dir = _output_directory(cfg, base_dir)
    if args.output:
        main_path = _absolute_path(Path(args.output), base_dir)
        _render_suffix(main_path)  # 尽早失败：别等检索完才发现后缀不对
    else:
        stamp = _dt.date.today().isoformat()
        slug = query_slug(plan.queries, plan.title)
        main_path = out_dir / f"litsearch_{slug}_{stamp}.md"

    no_doi_list = args.no_doi_list
    if args.doi_list is not None:
        if no_doi_list:
            raise UsageError("--doi-list 与 --no-doi-list 不能同时使用")
        if not args.doi_list.strip():
            raise UsageError("--doi-list 路径不能为空；若不需要 DOI 列表请使用 --no-doi-list")
        doi_path: Path | None = _absolute_path(Path(args.doi_list), base_dir)
    elif no_doi_list:
        doi_path = None
    else:
        doi_path = main_path.with_name(main_path.stem + ".doi.txt")
    _check_output_paths([p for p in (main_path, doi_path) if p is not None], args.overwrite)
    return main_path, doi_path


def write_outputs(
    main_path: Path | None, doi_path: Path | None, main_text: str, doi_text: str, *, overwrite: bool = False
) -> list[Path]:
    written: list[Path] = []
    staged: list[tuple[Path, Path]] = []
    outputs = [(p, t) for p, t in ((main_path, main_text), (doi_path, doi_text)) if p is not None]
    try:
        _check_output_paths([p for p, _ in outputs], overwrite)
        for path, text in outputs:
            path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", newline="", dir=path.parent, delete=False
            ) as temporary:
                staged.append((Path(temporary.name), path))
                temporary.write(text)
        for staged_path, path in staged:
            if overwrite:
                os.replace(staged_path, path)
            elif os.name == "nt":
                os.rename(staged_path, path)
            else:
                # POSIX rename 会覆盖已有目标；硬链接提交可以原子地拒绝同名竞争者。
                os.link(staged_path, path)
            written.append(path)
    except OSError as exc:
        raise OutputError(f"输出写入失败：{exc}", written) from exc
    finally:
        for staged_path, _ in staged:
            staged_path.unlink(missing_ok=True)
    return written


STDOUT_FORMATS = ("json", "md", "csv", "doi")


def render_text(fmt: str, report: Report, records: list[Record]) -> str:
    """渲染终端或浏览器选定的格式。"""
    if fmt == "md":
        return render_markdown(report, records)
    if fmt == "csv":
        return render_csv(records)
    if fmt == "doi":
        return render_doi_list(records)[0].rstrip("\n")
    return render_json(report, records)
