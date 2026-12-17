"""Cli domain module."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Callable

from ._version import __version__
from .client import SearchClient
from .config import (
    _absolute_path,
    _output_directory,
    build_plan,
    load_config,
    parse_terms,
)
from .http import Http, RetryPolicy
from .models import (
    DEFAULT_SORT,
    EXIT_ARGS,
    EXIT_CONFIG,
    EXIT_NET,
    EXIT_OK,
    EXIT_OUTPUT,
    FETCH_SORT_CHOICES,
    SORT_CHOICES,
    Config,
    ConfigError,
    NetworkError,
    OutputError,
    ScreeningRules,
    UsageError,
)
from .providers import PROVIDERS
from .render import (
    STDOUT_FORMATS,
    _check_output_paths,
    _render_suffix,
    render_doi_list,
    render_text,
    resolve_outputs,
    write_outputs,
)
from .screening import (
    DETAILS_MAX_RECORDS,
    DIGEST_MAX_RECORDS,
    REVIEW_BUCKETS,
    Snapshot,
    _read_snapshot,
    _screen_snapshot,
    _view_json,
)

EPILOG = """\
凭据与配置：
  默认来源 openalex 需 OPENALEX_API_KEY；crossref 与 europepmc 免 key 立即可用。
  配置优先级：环境变量 > LITSEARCH_CONFIG > 用户级 config.toml > ./litsearch.toml > ./.env。
  支持键：OPENALEX_API_KEY、CROSSREF_MAILTO / LITSEARCH_MAILTO、LITSEARCH_OUTPUT_DIR、LITSEARCH_CONFIG。

查询与过滤语法：
  不做自动翻译；中文主题请先转为英文术语或 --concept 概念组。
  --require "a,b" --require "c,d"  组内 OR、组间 AND（作用域：合并后标题与摘要）
  --exclude "x,y"                  命中任一即排除
  默认词首前缀匹配；'=sea' 为整词；'*bacteri*' 为任意位置子串；支持 title:/abstract: 前缀。

候选、排序与输出：
  --limit 是每个来源/查询的候选上限；--max-results 是最终结果上限。
  --fetch-sort 决定远端候选排序，--sort 决定最终展示排序（专题检索建议 hybrid）。
  Crossref 与 Europe PMC 本地过滤扫描预算为 3×limit；可用 --explain 预检各源能力与查询数。
  默认写 output/ 下 .md 与 .doi.txt（--no-doi-list 可跳过）；--stdout 默认输出 JSON。

流约定与退出码：
  结果或文件路径走 stdout；进度、警告与错误走 stderr（任一来源失败整次检索失败）。
  退出码：0=成功（含合法空结果）  2=参数/目标错误  3=配置/缺 key  4=网络/远端错误  5=写文件失败。

示例：
  litsearch "marine bacteria" --source crossref --limit 10 --sort hybrid --stdout
  litsearch --concept "South China Sea" --concept "marine bacteria,protist" --source crossref --explain
  litsearch "marine protist" --source crossref --limit 100 --save-snapshot candidates.json
  litsearch --from-json candidates.json --view digest --require protist
  litsearch --from-json candidates.json --view digest --bucket B
  litsearch --from-json candidates.json --enrich-snapshot enriched.json --id r2
  litsearch --list-presets
"""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="litsearch",
        description="多源文献检索工具（OpenAlex + Crossref + Europe PMC），输出人读清单与 DOI 列表",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=EPILOG,
    )
    parser.add_argument(
        "query", nargs="*", default=None, help="自由文本检索词，可给多个（合并去重）；可用 --preset 代替"
    )
    parser.add_argument("--preset", default=None, help="使用配置文件 [presets] 中的命名检索预设")
    parser.add_argument(
        "--list-presets",
        dest="list_presets",
        action="store_true",
        help="列出已加载的预设、配置来源与凭据状态（离线，不联网）",
    )
    parser.add_argument(
        "--source",
        default=None,
        help="数据源，逗号分隔（默认 openalex，需 API key）；crossref / europepmc 免 key",
    )
    parser.add_argument("--year", default=None, help="年份过滤：2024 或 2021-2026")
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="每个查询从远端抓取的候选条数上限（默认 25，可超过 100，自动分页）",
    )
    parser.add_argument(
        "--max-results",
        dest="max_results",
        type=int,
        default=None,
        help="最终写入清单的条数上限（默认不限）；配合 --limit 可「多抓候选、少出结果」",
    )
    parser.add_argument("--min-citations", type=int, default=None, help="最低被引数")
    parser.add_argument(
        "--enrich-abstracts",
        type=int,
        default=None,
        metavar="N",
        help="按 DOI 用 Europe PMC 补齐空摘要，最多查询 N 个 DOI（默认 0）",
    )
    parser.add_argument(
        "--author", default=None, help="作者（姓名、OpenAlex 作者 ID 或 OpenAlex 作者链接）"
    )
    parser.add_argument(
        "--institution", default=None, help="机构（名称、OpenAlex 机构 ID/链接或 ROR 链接）"
    )
    parser.add_argument("--journal-issn", default=None, help="期刊 ISSN")
    parser.add_argument(
        "--type",
        dest="work_type",
        default=None,
        help="文献类型，如 article / preprint / review（Crossref 仅支持 article、preprint 及原生类型）",
    )
    parser.add_argument("--language", default=None, help="语言，如 en / zh")
    parser.add_argument(
        "--oa-only",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="仅开放获取（--no-oa-only 关闭）",
    )
    parser.add_argument(
        "--oa-filter",
        default=None,
        metavar="STR",
        help="透传给 OpenAlex 的原始 filter（如 publication_year:2023,is_oa:true）；覆盖同义结构化条件",
    )
    parser.add_argument(
        "--require",
        action="append",
        default=None,
        metavar="A,B",
        help="相关性分组过滤，可重复；组内逗号分隔为 OR，组间为 AND",
    )
    parser.add_argument(
        "--concept",
        action="append",
        default=None,
        metavar="A,B",
        help="主题概念同义词组，可重复；≥3 组额外生成前两组宽查，建议核心词放前两组",
    )
    parser.add_argument(
        "--exclude", action="append", default=None, metavar="X,Y", help="排除词，可重复；命中任一即剔除"
    )
    parser.add_argument(
        "--sort", choices=list(SORT_CHOICES), default=None, help="展示排序（默认 citations）"
    )
    parser.add_argument(
        "--fetch-sort",
        dest="fetch_sort",
        choices=list(FETCH_SORT_CHOICES),
        default=None,
        help="远端抓取排序，决定取到哪一批候选（默认 relevance）",
    )
    parser.add_argument("--title", default=None, help="Markdown 清单标题")
    parser.add_argument("--output", default=None, help="覆盖主输出路径；后缀 .md/.csv/.json 决定格式")
    parser.add_argument(
        "--doi-list",
        dest="doi_list",
        default=None,
        help="覆盖 DOI 列表输出路径（默认与主输出同目录同名 .doi.txt）",
    )
    parser.add_argument(
        "--no-doi-list", dest="no_doi_list", action="store_true", help="不生成 DOI 列表文件"
    )
    parser.add_argument("--overwrite", action="store_true", help="允许覆盖已有输出文件")
    parser.add_argument("--explain", action="store_true", help="以 JSON 解释生效计划与来源能力，不联网")
    parser.add_argument("--save-snapshot", metavar="PATH", help="保存身份合并后的候选快照（UTF-8 JSON）")
    parser.add_argument(
        "--from-json", metavar="PATH", help="离线读取候选快照或 schema v1 旧结果，默认输出 Manifest"
    )
    parser.add_argument(
        "--enrich-snapshot",
        metavar="PATH",
        help="联网补齐所选候选摘要并保存派生快照，需指定 --from-json 与 --id",
    )
    parser.add_argument(
        "--enrich-budget", type=int, metavar="N", help="定向补摘要允许查询的新 DOI 上限，默认所选 ID 数"
    )
    parser.add_argument("--local-text", help="在标题、摘要、作者、期刊或 DOI 中查找文本")
    parser.add_argument("--has-abstract", action="store_true", help="仅看有摘要的候选")
    parser.add_argument("--only-a", action="store_true", help="仅看复核 A 桶候选")
    parser.add_argument(
        "--local-type", metavar="VALUE", action="append", help="离线文献类型分面，精确匹配，可重复"
    )
    parser.add_argument(
        "--local-journal", metavar="VALUE", action="append", help="离线期刊分面，精确匹配，可重复"
    )
    parser.add_argument(
        "--ancillary", choices=("any", "only", "exclude"), help="筛选附属条目，默认保留全部"
    )
    parser.add_argument(
        "--view", choices=("manifest", "digest", "details"), help="离线 JSON 视图（默认 manifest）"
    )
    parser.add_argument("--bucket", choices=REVIEW_BUCKETS, help="Digest 复核队列，按 A/B/C 分页")
    parser.add_argument(
        "--id",
        dest="record_ids",
        action="append",
        metavar="REC_ID",
        help="选择详情或定向补摘要的记录 ID，可重复",
    )
    parser.add_argument(
        "--page-size", type=int, metavar="N", help="离线每页条数（Digest 最多 20，详情最多 8）"
    )
    parser.add_argument("--cursor", metavar="TOKEN", help="继续读取离线视图的下一页")
    parser.add_argument(
        "--strict-filters",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="拒绝被来源忽略或原始 filter 覆盖的筛选条件",
    )
    parser.add_argument(
        "--merge-policy",
        choices=["title", "doi"],
        default=None,
        help="去重策略：title 合并同名版本（默认）；doi 仅按 DOI 合并",
    )
    parser.add_argument("--stdout", action="store_true", help="把结果打到 stdout，不写任何文件")
    parser.add_argument(
        "--stdout-format",
        dest="stdout_format",
        choices=list(STDOUT_FORMATS),
        default=None,
        help="--stdout 的内容格式（默认 json）；md / csv / doi 可选",
    )
    parser.add_argument("--version", action="version", version=f"litsearch {__version__}")
    return parser


def _force_utf8_stdio() -> None:
    """Windows 控制台默认 GBK，强制 UTF-8 输出，避免非 ASCII 字符报错。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            reconfigure = getattr(stream, "reconfigure", None)
            if reconfigure is not None:
                reconfigure(encoding="utf-8", errors="replace", newline="")
        except (AttributeError, ValueError):
            pass


def _presets_overview(cfg: Config, cwd: Path) -> dict[str, Any]:
    return {
        "version": __version__,
        "config_path": str(cfg.config_path) if cfg.config_path else None,
        "config_origins": dict(cfg.origins),
        "output": {
            "directory": str(_output_directory(cfg, cwd)),
            "origin": cfg.origins.get("output_dir", "default"),
        },
        "sources": {
            name: {
                "requires_api_key": provider.requires_api_key,
                "key_configured": bool(cfg.api_keys.get(name)),
            }
            for name, provider in PROVIDERS.items()
        },
        "presets": {
            name: {"origin": cfg.origins.get(f"presets.{name}"), **preset_body}
            for name, preset_body in sorted(cfg.presets.items())
        },
    }


def _format_presets_text(overview: dict[str, Any]) -> str:
    oa_ready = overview["sources"]["openalex"]["key_configured"]
    lines = [
        f"默认输出目录：{overview['output']['directory']}（来源：{overview['output']['origin']}）",
        f"OpenAlex API key：{'已配置' if oa_ready else '未配置（可使用 --source crossref 或 europepmc 免 key 检索）'}",
        "已定义预设：",
    ]
    presets = overview["presets"]
    if not presets:
        lines.append("  （无；可在 litsearch.toml 或用户级 config.toml 的 [presets.<name>] 中定义）")
        return "\n".join(lines)
    for name, body in presets.items():
        parts = [f"sources={body.get('sources') or body.get('source') or '默认'}"]
        if body.get("year"):
            parts.append(f"year={body['year']}")
        if body.get("sort"):
            parts.append(f"sort={body['sort']}")
        if body.get("queries"):
            parts.append(f"queries={len(body['queries'])}")
        if body.get("concepts"):
            parts.append(f"concepts={len(body['concepts'])}")
        lines.append(f"  - {name}: {', '.join(parts)}（来源：{body.get('origin') or 'unknown'}）")
    return "\n".join(lines)


_LOCAL_OPTIONS = {
    "view": "--view",
    "local_type": "--local-type",
    "local_journal": "--local-journal",
    "ancillary": "--ancillary",
    "record_ids": "--id",
    "page_size": "--page-size",
    "cursor": "--cursor",
    "bucket": "--bucket",
    "enrich_snapshot": "--enrich-snapshot",
    "enrich_budget": "--enrich-budget",
}

_OFFLINE_INCOMPATIBLE = {
    "source": "--source",
    "preset": "--preset",
    "year": "--year",
    "limit": "--limit",
    "min_citations": "--min-citations",
    "author": "--author",
    "institution": "--institution",
    "journal_issn": "--journal-issn",
    "work_type": "--type",
    "oa_only": "--oa-only/--no-oa-only",
    "language": "--language",
    "oa_filter": "--oa-filter",
    "fetch_sort": "--fetch-sort",
    "merge_policy": "--merge-policy",
    "strict_filters": "--strict-filters/--no-strict-filters",
    "enrich_abstracts": "--enrich-abstracts",
    "output": "--output",
    "doi_list": "--doi-list",
    "title": "--title",
    "stdout_format": "--stdout-format",
    "save_snapshot": "--save-snapshot",
}


def _screening_cli_rules(args: argparse.Namespace) -> ScreeningRules:
    require, exclude, concepts = parse_terms(args.require or [], args.exclude or [], args.concept or [])
    return ScreeningRules(
        require=require,
        exclude=exclude,
        concepts=concepts if args.concept is not None else None,
        sort=args.sort or DEFAULT_SORT,
        max_results=args.max_results,
        work_types=args.local_type or [],
        journals=args.local_journal or [],
        ancillary=args.ancillary or "any",
        local_text=args.local_text or "",
        has_abstract=args.has_abstract,
        only_a=args.only_a,
    )


def _write_snapshot(path: Path, snapshot: Snapshot, overwrite: bool) -> int:
    content = json.dumps(snapshot.to_dict(), ensure_ascii=False, indent=2, allow_nan=False)
    for written in write_outputs(path, None, content, "", overwrite=overwrite):
        print(str(written))
    return EXIT_OK


def _run_snapshot_enrichment(
    args: argparse.Namespace, cwd: Path, source: Path, http: Http, policy: RetryPolicy
) -> int:
    options = ("view", "bucket", "page_size", "cursor", "sort", "max_results")
    if args.stdout or any(getattr(args, name) is not None for name in options):
        raise UsageError("--enrich-snapshot 与视图、分页、排序和展示上限选项互斥")
    if not args.record_ids:
        raise UsageError("--enrich-snapshot 需要至少一个 --id")
    if not args.enrich_snapshot.strip():
        raise UsageError("--enrich-snapshot 需要非空输出路径")
    target = _absolute_path(Path(args.enrich_snapshot), cwd)
    if source == target or (source.exists() and target.exists() and source.samefile(target)):
        raise UsageError("派生快照需要与 --from-json 不同的输出文件")
    _check_output_paths([target], args.overwrite)
    rules = _screening_cli_rules(args)
    snapshot, _ = _read_snapshot(source)
    enriched = SearchClient(Config(), http, retry=policy).enrich_snapshot(
        snapshot,
        args.record_ids,
        budget=args.enrich_budget,
        rules=rules,
    )
    return _write_snapshot(target, enriched, args.overwrite)


def _run_snapshot(
    args: argparse.Namespace, cwd: Path, http: Http, policy: RetryPolicy, sleep_fn: Callable[[float], None]
) -> int:
    used = [option for name, option in _OFFLINE_INCOMPATIBLE.items() if getattr(args, name) is not None]
    for name, option in (
        ("explain", "--explain"),
        ("list_presets", "--list-presets"),
        ("no_doi_list", "--no-doi-list"),
        ("query", "检索词"),
    ):
        if getattr(args, name):
            used.append(option)
    if used:
        raise UsageError("--from-json 不适用的选项：" + "、".join(used))
    if not args.from_json.strip():
        raise UsageError("--from-json 需要非空候选 JSON 路径")
    path = _absolute_path(Path(args.from_json), cwd)
    if args.enrich_snapshot is not None:
        http.sleep = sleep_fn
        return _run_snapshot_enrichment(args, cwd, path, http, policy)
    if args.overwrite or args.enrich_budget is not None:
        raise UsageError("在 --from-json 模式下，--overwrite 和 --enrich-budget 需要 --enrich-snapshot")
    view = args.view or "manifest"
    if args.record_ids is not None and view != "details":
        raise UsageError("--id 需要 --view details")
    if view == "details" and not args.record_ids:
        raise UsageError("--view details 需要至少一个 --id")
    if args.bucket is not None and view != "digest":
        raise UsageError("--bucket 需要 --view digest")
    if view == "manifest" and (args.page_size is not None or args.cursor is not None):
        raise UsageError("--page-size 和 --cursor 需要 Digest 或详情视图")
    rules = _screening_cli_rules(args)
    snapshot, content_version = _read_snapshot(path)
    result = _screen_snapshot(snapshot, rules, content_version)
    if view == "manifest":
        payload = result.manifest()
    elif view == "digest":
        size = DIGEST_MAX_RECORDS if args.page_size is None else args.page_size
        payload = result.digest(size, args.cursor, bucket=args.bucket)
    else:
        size = DETAILS_MAX_RECORDS if args.page_size is None else args.page_size
        payload = result.details(args.record_ids, size, args.cursor)
    sys.stdout.write(_view_json(payload))
    return EXIT_OK


def run(
    args: argparse.Namespace, cwd: Path, http: Http, policy: RetryPolicy, sleep_fn: Callable[[float], None]
) -> int:
    if args.from_json is not None:
        return _run_snapshot(args, cwd, http, policy, sleep_fn)
    used_local = [option for name, option in _LOCAL_OPTIONS.items() if getattr(args, name) is not None]
    if used_local:
        raise UsageError("需要 --from-json 的选项：" + "、".join(used_local))
    no_doi_list = args.no_doi_list
    list_presets = args.list_presets
    if args.stdout and (args.output or args.doi_list is not None or no_doi_list):
        raise UsageError("--stdout 与 --output / --doi-list / --no-doi-list 不能同时使用")
    if args.stdout_format and not args.stdout:
        raise UsageError("--stdout-format 需要与 --stdout 一起使用")
    if args.save_snapshot is not None:
        if (
            list_presets
            or args.explain
            or args.stdout
            or args.output is not None
            or args.doi_list is not None
            or no_doi_list
        ):
            raise UsageError("--save-snapshot 与解释、预设列表和其他输出选项互斥")
        if not args.save_snapshot.strip():
            raise UsageError("--save-snapshot 需要非空输出路径")
        snapshot_path = _absolute_path(Path(args.save_snapshot), cwd)
        _check_output_paths([snapshot_path], args.overwrite)
    else:
        snapshot_path = None
    if list_presets:
        if (
            args.explain
            or args.output
            or args.doi_list is not None
            or no_doi_list
            or args.overwrite
            or args.stdout_format
            or args.query
            or args.preset
        ):
            raise UsageError(
                "--list-presets 不能与检索词、--preset、--explain、--stdout-format 或文件输出选项同时使用"
            )
        overview = _presets_overview(load_config(cwd), cwd)
        print(
            json.dumps(overview, ensure_ascii=False, indent=2)
            if args.stdout
            else _format_presets_text(overview)
        )
        return EXIT_OK

    cfg = load_config(cwd)
    preset_name = args.preset
    preset = None
    if preset_name:
        preset = cfg.presets.get(preset_name)
        if preset is None:
            available = "、".join(sorted(cfg.presets)) or "（无）"
            raise ConfigError(f"配置中没有名为 {preset_name!r} 的预设；已定义：{available}")

    plan = build_plan(args, preset, cfg)
    http.sleep = sleep_fn
    client = SearchClient(cfg, http, retry=policy)
    if args.explain:
        if args.output or args.doi_list is not None or no_doi_list or args.stdout_format or args.overwrite:
            raise UsageError("--explain 与文件输出、输出格式和覆盖选项互斥")
        explanation = client.explain(plan)
        explanation["output"] = {
            "directory": str(_output_directory(cfg, cwd)),
            "origin": cfg.origins.get("output_dir", "default"),
        }
        print(json.dumps(explanation, ensure_ascii=False, indent=2))
        return EXIT_OK
    if snapshot_path is not None:
        return _write_snapshot(snapshot_path, client.capture(plan), args.overwrite)
    main_path, doi_path = resolve_outputs(args, cfg, plan, cwd)
    result = client.search(plan)
    ordered, report = result.records, result.report
    stats = report.stats
    fetched = sum(execution.fetched_count for execution in report.queries)
    for message in dict.fromkeys(d.message for d in report.diagnostics):
        print(f"[warn] {message}", file=sys.stderr)

    if args.stdout:
        text = render_text(args.stdout_format or "json", report, ordered)
        if args.stdout_format == "csv":
            sys.stdout.write(text)
        else:
            print(text)
        print(
            f"[ok] 共 {len(ordered)} 篇（抓取 {fetched} 条，进入合并 {stats.total_in} 条，"
            f"DOI 合并 {stats.doi_merged}，标题合并 {stats.title_merged}）",
            file=sys.stderr,
        )
        return EXIT_OK

    assert main_path is not None
    doi_text = "" if doi_path is None else render_doi_list(ordered)[0]
    written = write_outputs(
        main_path,
        doi_path,
        render_text(_render_suffix(main_path)[1:], report, ordered),
        doi_text,
        overwrite=args.overwrite,
    )
    for path in written:
        print(str(path))
    print(
        f"[ok] 共 {len(ordered)} 篇（抓取 {fetched} 条，进入合并 {stats.total_in} 条，"
        f"DOI 合并 {stats.doi_merged}，标题合并 {stats.title_merged}，"
        f"丢弃无标识 {stats.dropped_no_id}）",
        file=sys.stderr,
    )
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    _force_utf8_stdio()
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        code = exc.code
        return code if isinstance(code, int) else EXIT_ARGS

    http = Http()
    policy = RetryPolicy()
    try:
        return run(args, Path.cwd(), http, policy, time.sleep)
    except UsageError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return EXIT_ARGS
    except ConfigError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return EXIT_CONFIG
    except NetworkError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return EXIT_NET
    except OutputError as exc:
        for path in exc.written:
            print(str(path))
        print(f"[error] {exc}", file=sys.stderr)
        return EXIT_OUTPUT
    except KeyboardInterrupt:
        print("[error] 已中断", file=sys.stderr)
        return EXIT_NET
