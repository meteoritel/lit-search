"""Config domain module."""

from __future__ import annotations

import argparse
import json
import os
import re
import tempfile
import tomllib
from dataclasses import replace
from pathlib import Path
from typing import Any

from .models import (
    DEFAULT_SORT,
    DEFAULT_UI_PORT,
    FETCH_SORT_CHOICES,
    SORT_CHOICES,
    Config,
    ConfigError,
    QueryPlan,
    ScreeningRules,
    UsageError,
)
from .providers import PROVIDERS, Provider
from .ranking import _normalize_concepts, _split_groups, _split_or, _validate_term_groups


def user_config_path(env: dict[str, str] | None = None) -> Path | None:
    values = os.environ if env is None else env
    if os.name == "nt":
        base = values.get("APPDATA")
        return Path(base) / "litsearch" / "config.toml" if base else None
    return Path(values.get("HOME", str(Path.home()))) / ".config" / "litsearch" / "config.toml"


def parse_env_file(path: Path) -> dict[str, str]:
    """.env 是扁平 KEY=VALUE（tomllib 读不了），仅提供扁平回退。"""
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"无法读取配置：{path}（{exc}）") from exc
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip("\"'")
        if key:
            values[key] = value
    return values


def _first_not_none(*candidates: Any) -> Any:
    for candidate in candidates:
        if candidate is not None and candidate != "":
            return candidate
    return None


def _read_document(path: Path) -> dict[str, Any]:
    try:
        document = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"配置文件无法解析：{path}（{exc}）") from exc
    _validate_config_document(document, path)
    return document


def _port(value: object) -> int:
    if type(value) is not int or not 0 <= value <= 65535:
        raise ConfigError("ui.port 必须是 0 到 65535 的整数")
    return value


def _toml(document: dict[str, Any]) -> str:
    # 闭合 Schema 的叶子只有字符串、布尔、整数和字符串列表。
    def literal(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")

    lines = [f"{key} = {literal(value)}" for key, value in document.items() if not isinstance(value, dict)]
    for table, entries in document.items():
        if not isinstance(entries, dict):
            continue
        lines.extend(("", f"[{table}]"))
        for key, value in entries.items():
            if table == "presets":
                lines.extend(("", f"[presets.{literal(key)}]"))
                lines.extend(f"{option} = {literal(setting)}" for option, setting in value.items())
            else:
                lines.append(f"{key} = {literal(value)}")
    return "\n".join(lines).strip() + "\n"


def save_user_config(
    *,
    openalex_key: str | None = None,
    clear_key: bool = False,
    mailto: str | None = None,
    port: int | None = None,
    env: dict[str, str] | None = None,
) -> None:
    path = user_config_path(env)
    if path is None:
        raise ConfigError("找不到用户配置目录，请设置 APPDATA")
    if type(clear_key) is not bool or (openalex_key is not None and not isinstance(openalex_key, str)):
        raise ConfigError("OpenAlex Key 必须为字符串，清除标记必须为布尔值")
    if clear_key and openalex_key:
        raise ConfigError("不能同时设置与清除 OpenAlex Key")
    document = _read_document(path) if path.exists() else {}
    if clear_key:
        document.get("api_keys", {}).pop("openalex", None)
    elif openalex_key and openalex_key.strip():
        document.setdefault("api_keys", {})["openalex"] = openalex_key.strip()
    if mailto is not None:
        if not isinstance(mailto, str) or (mailto and not re.fullmatch(r"[^\s@]+@[^\s@]+", mailto)):
            raise ConfigError("请填写有效联系邮箱或留空")
        document["mailto"] = mailto
    if port is not None:
        document.setdefault("ui", {})["port"] = _port(port)

    text = _toml(document)
    checked = tomllib.loads(text)
    _validate_config_document(checked, path)
    if checked != document:
        raise ConfigError("配置序列化校验失败")
    temporary = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(text)
        os.replace(temporary, path)
    except OSError as exc:
        raise ConfigError(f"保存配置失败：{path}（{exc}）") from exc
    finally:
        if temporary:
            temporary.unlink(missing_ok=True)


def load_config(cwd: Path, env: dict[str, str] | None = None, *, port: int | None = None) -> Config:
    """逐键取首个命中：环境变量 → LITSEARCH_CONFIG → 用户级 config.toml
    → 项目根 litsearch.toml → 项目 .env。"""
    env = dict(os.environ if env is None else env)
    cwd = cwd.resolve()

    candidates: list[Path] = []
    override = env.get("LITSEARCH_CONFIG")
    if override:
        explicit_path = _absolute_path(Path(override), cwd)
        if not explicit_path.is_file():
            raise ConfigError(f"LITSEARCH_CONFIG 指定的文件不存在：{explicit_path}")
        candidates.append(explicit_path)
    resolved = user_config_path(env)
    if resolved:
        candidates.append(resolved)
    candidates.append(cwd / "litsearch.toml")

    documents = [(path, _read_document(path)) for path in candidates if path.is_file()]
    origins: dict[str, str] = {}
    ui_port = DEFAULT_UI_PORT
    if port is not None:
        ui_port = _port(port)
        origins["ui.port"] = "--port"
    elif raw_port := env.get("LITSEARCH_UI_PORT"):
        if not re.fullmatch(r"[0-9]{1,5}", raw_port):
            raise ConfigError("LITSEARCH_UI_PORT 必须是 0 到 65535 的整数")
        ui_port = _port(int(raw_port))
        origins["ui.port"] = "env:LITSEARCH_UI_PORT"
    else:
        for path, document in documents:
            if "port" in document.get("ui", {}):
                ui_port = document["ui"]["port"]
                origins["ui.port"] = str(path)
                break

    def scalar(toml_key: str) -> Any:
        for path, candidate in documents:
            found = candidate.get(toml_key)
            if found is not None and found != "":
                origins[toml_key] = str(path)
                return found
        return None

    api_section: dict[str, Any] = {}
    for path, loaded in documents:
        for source, credential in (loaded.get("api_keys") or {}).items():
            if source not in api_section and credential:
                api_section[source] = credential
                origins[f"api_keys.{source}"] = str(path)

    presets: dict[str, dict] = {}
    for path, loaded in reversed(documents):
        presets.update(loaded.get("presets") or {})
        for name in loaded.get("presets", {}):
            origins[f"presets.{name}"] = str(path)

    dotenv = parse_env_file(cwd / ".env")

    api_keys: dict[str, str] = {}
    for name, provider in PROVIDERS.items():
        value = _first_not_none(
            env.get(provider.env_key),
            api_section.get(name),
            dotenv.get(provider.env_key),
        )
        if value:
            api_keys[name] = value
            key = f"api_keys.{name}"
            if env.get(provider.env_key):
                origins[key] = f"env:{provider.env_key}"
            elif name not in api_section:
                origins[key] = str(cwd / ".env")

    mailto = _first_not_none(
        env.get("CROSSREF_MAILTO"),
        env.get("LITSEARCH_MAILTO"),
        scalar("mailto"),
        dotenv.get("CROSSREF_MAILTO"),
        dotenv.get("LITSEARCH_MAILTO"),
    )
    output_dir_raw = _first_not_none(
        env.get("LITSEARCH_OUTPUT_DIR"),
        scalar("output_dir"),
        dotenv.get("LITSEARCH_OUTPUT_DIR"),
    )
    for key, names in (
        ("mailto", ("CROSSREF_MAILTO", "LITSEARCH_MAILTO")),
        ("output_dir", ("LITSEARCH_OUTPUT_DIR",)),
    ):
        supplied = next((name for name in names if env.get(name)), None)
        if supplied:
            origins[key] = f"env:{supplied}"
        elif key not in origins and (mailto if key == "mailto" else output_dir_raw):
            origins[key] = str(cwd / ".env")
    output_dir = None
    if output_dir_raw:
        origin = origins["output_dir"]
        base = cwd if origin.startswith("env:") else Path(origin).parent
        output_dir = _absolute_path(Path(output_dir_raw), base)
    default_sources: list[str] | None = None
    sources_default = scalar("default_sources")
    if sources_default:
        default_sources = list(sources_default)

    return Config(
        api_keys=api_keys,
        mailto=str(mailto) if mailto else None,
        output_dir=output_dir,
        default_sources=default_sources,
        presets=presets,
        config_path=documents[0][0] if documents else None,
        origins=origins,
        ui_port=ui_port,
    )


def missing_key_message(provider: Provider) -> str:
    return f"缺少 {provider.name} 的 API key。\n{provider.key_help}"


def check_keys(sources: list[str], cfg: Config) -> None:
    for name in sources:
        provider = PROVIDERS[name]
        if provider.requires_api_key and not cfg.api_keys.get(name):
            raise ConfigError(missing_key_message(provider))


PRESET_ALIASES = {"type": "work_type", "source": "sources", "oa_filter": "raw_filter"}

TEXT_OPTIONS = frozenset(
    {
        "author",
        "institution",
        "journal_issn",
        "work_type",
        "language",
        "raw_filter",
        "sort",
        "fetch_sort",
        "title",
        "year",
        "merge_policy",
    }
)

INTEGER_OPTIONS = frozenset({"limit", "max_results", "min_citations", "enrich_abstracts"})

LIST_OPTIONS = frozenset({"queries", "sources", "require", "exclude", "concepts"})


def _normalized_year(value: str) -> str:
    year = re.sub(r"\s+", "", value)
    if not re.fullmatch(r"[0-9]{4}(-[0-9]{4})?", year):
        raise UsageError("--year 格式应为 2024 或 2021-2026")
    lo, _, hi = year.partition("-")
    if int(lo) < 1 or int(hi or lo) < int(lo):
        raise UsageError("--year 的起点不能大于终点，年份必须大于零")
    return year


def _validate_preset(preset: dict, label: str = "preset") -> None:
    if not isinstance(preset, dict):
        raise ConfigError(f"{label} 必须是 table")
    known = TEXT_OPTIONS | INTEGER_OPTIONS | LIST_OPTIONS | {"oa_only", "strict_filters"}
    for key, value in preset.items():
        name = PRESET_ALIASES.get(key, key)
        if name not in known:
            raise ConfigError(f"{label}.{key}：未知选项")
        if key != name and name in preset:
            raise ConfigError(f"{label} 同时指定了 {key} 和 {name}")
        if name in TEXT_OPTIONS:
            valid = isinstance(value, str)
            if name == "year":
                valid = valid or type(value) is int
        elif name in INTEGER_OPTIONS:
            valid = type(value) is int
        elif name in {"oa_only", "strict_filters"}:
            valid = type(value) is bool
        else:
            valid = isinstance(value, list) and all(isinstance(v, str) for v in value)
            if name == "sources" and isinstance(value, str):
                valid = True
        if not valid:
            raise ConfigError(f"{label}.{key}：类型错误")
        if name == "year":
            try:
                _normalized_year(str(value))
            except UsageError as exc:
                raise ConfigError(f"{label}.{key}：{exc}") from exc
        if name == "queries" and (not value or any(not q.strip() for q in value)):
            raise ConfigError(f"{label}.{key}：必须提供非空检索词")
        choices = SORT_CHOICES if name == "sort" else FETCH_SORT_CHOICES
        if name in {"sort", "fetch_sort"} and value not in choices:
            raise ConfigError(f"{label}.{key}：应为 {', '.join(choices)}")
        if name == "merge_policy" and value not in ("title", "doi"):
            raise ConfigError(f"{label}.{key}：应为 title 或 doi")
        if name in INTEGER_OPTIONS and value < (0 if name in {"min_citations", "enrich_abstracts"} else 1):
            raise ConfigError(f"{label}.{key}：超出允许范围")
        if name == "sources":
            names = value.split(",") if isinstance(value, str) else value
            if not names or any(n.strip().lower() not in PROVIDERS for n in names):
                raise ConfigError(f"{label}.{key}：未知或空数据源")


def _validate_api_keys(keys: Any, label: str) -> None:
    if not isinstance(keys, dict) or any(
        name not in PROVIDERS or not isinstance(value, str) for name, value in keys.items()
    ):
        raise ConfigError(f"{label}：api_keys 必须是来源名称到字符串的映射")


def _validate_default_sources(value: Any, label: str) -> None:
    if (
        not isinstance(value, list)
        or not value
        or any(not isinstance(n, str) or n.strip().lower() not in PROVIDERS for n in value)
    ):
        raise ConfigError(f"{label}：default_sources 必须是有效来源的数组")


def _validate_config_document(document: dict, path: Path) -> None:
    known = {"ui", "api_keys", "presets", "mailto", "output_dir", "default_sources"}
    unknown = document.keys() - known
    if unknown:
        raise ConfigError(f"{path}：未知配置 {', '.join(sorted(unknown))}")
    for key in ("mailto", "output_dir"):
        if key in document and not isinstance(document[key], str):
            raise ConfigError(f"{path}：{key} 必须是字符串")
    ui = document.get("ui", {})
    if not isinstance(ui, dict) or ui.keys() - {"port"}:
        raise ConfigError(f"{path}：ui 必须是只含 port 的 table")
    if "port" in ui:
        _port(ui["port"])
    _validate_api_keys(document.get("api_keys", {}), str(path))
    if "default_sources" in document:
        _validate_default_sources(document["default_sources"], str(path))
    presets = document.get("presets", {})
    if not isinstance(presets, dict):
        raise ConfigError(f"{path}：presets 必须是 table")
    for name, preset in presets.items():
        if not name.strip():
            raise ConfigError("预设名称不能为空")
        _validate_preset(preset, f"{path}:presets.{name}")


def _validate_config(config: Config) -> None:
    if not isinstance(config, Config):
        raise ConfigError("config 必须是 Config 实例")
    _port(config.ui_port)
    _validate_api_keys(config.api_keys, "Config")
    if config.mailto is not None and not isinstance(config.mailto, str):
        raise ConfigError("Config：mailto 必须是字符串或 None")
    if config.output_dir is not None and not isinstance(config.output_dir, (Path, str)):
        raise ConfigError("Config：output_dir 必须是 Path、字符串或 None")
    if config.default_sources is not None:
        _validate_default_sources(config.default_sources, "Config")
    if not isinstance(config.presets, dict):
        raise ConfigError("Config：presets 必须是映射")
    for name, preset in config.presets.items():
        if not isinstance(name, str) or not name.strip():
            raise ConfigError("Config：presets 键必须是非空字符串")
        _validate_preset(preset, f"presets.{name}")


def validate_selection(selection: QueryPlan | ScreeningRules) -> None:
    if not isinstance(selection.local_text, str):
        raise UsageError("local_text 必须是字符串")
    if type(selection.has_abstract) is not bool or type(selection.only_a) is not bool:
        raise UsageError("has_abstract 和 only_a 必须是布尔值")


def normalize_options(plan: QueryPlan) -> QueryPlan:
    """校验计划字段，也用于缺少原始查询词的结果 JSON。"""
    validate_selection(plan)
    for key in ("queries", "sources", "exclude"):
        value = getattr(plan, key)
        if not isinstance(value, list) or any(not isinstance(v, str) for v in value):
            raise UsageError(f"{key} 必须是字符串数组")
    for key in ("require", "concepts"):
        _validate_term_groups(getattr(plan, key), key)
    sources = list(dict.fromkeys(s.strip().lower() for s in plan.sources))
    for key in INTEGER_OPTIONS:
        value = getattr(plan, key)
        if value is None and key in {"max_results", "min_citations"}:
            continue
        if type(value) is not int or value < (0 if key in {"min_citations", "enrich_abstracts"} else 1):
            raise UsageError(f"{key} 必须是有效整数")
    for key in TEXT_OPTIONS:
        value = getattr(plan, key)
        if value is not None and not isinstance(value, str):
            raise UsageError(f"{key} 必须是字符串")
    if plan.sort not in SORT_CHOICES or plan.fetch_sort not in FETCH_SORT_CHOICES:
        raise UsageError(
            f"sort 必须是 {', '.join(SORT_CHOICES)}；fetch_sort 仅支持 relevance/citations/year"
        )
    if plan.oa_only is not None and type(plan.oa_only) is not bool:
        raise UsageError("oa_only 必须是布尔值")
    if type(plan.strict_filters) is not bool:
        raise UsageError("strict_filters 必须是布尔值")
    if plan.merge_policy not in ("title", "doi"):
        raise UsageError("merge_policy 必须是 title 或 doi")
    year = _normalized_year(plan.year) if plan.year is not None else None
    normalized_text: dict[str, Any] = {}
    for key in TEXT_OPTIONS - {"year"}:
        value = getattr(plan, key)
        normalized_text[key] = value.strip() if value is not None else None
    return replace(
        plan,
        **normalized_text,
        queries=list(dict.fromkeys(q.strip() for q in plan.queries)),
        sources=sources,
        year=year,
        oa_only=bool(plan.oa_only),
        require=[list(g) for g in plan.require],
        exclude=list(plan.exclude),
        concepts=_normalize_concepts(plan.concepts),
    )


def validate_plan(plan: QueryPlan) -> QueryPlan:
    normalized = normalize_options(plan)
    if (not normalized.queries and not normalized.concepts) or any(not q for q in normalized.queries):
        raise UsageError("缺少检索词；检索词必须是非空字符串")
    if not normalized.sources:
        raise UsageError("至少需要一个数据源")
    unknown = [name for name in normalized.sources if name not in PROVIDERS]
    if unknown:
        raise UsageError(f"未知数据源：{', '.join(unknown)}（可用：{', '.join(PROVIDERS)}）")
    return normalized


def parse_terms(
    require_specs: list[str], exclude_specs: list[str], concept_specs: list[str]
) -> tuple[list[list[str]], list[str], list[list[str]]]:
    require_groups: list[list[str]] = []
    for spec in require_specs:
        groups = _split_groups(str(spec))
        if not groups:
            raise UsageError("--require 必须包含非空检索词")
        require_groups.extend(groups)
    concepts: list[list[str]] = []
    for spec in concept_specs:
        terms = [term.strip() for term in str(spec).split(",") if term.strip()]
        if not terms:
            raise UsageError("--concept 必须包含非空检索词")
        concepts.append(terms)
    exclude_terms: list[str] = []
    for spec in exclude_specs:
        exclude_terms.extend(_split_or(str(spec)))
    return require_groups, exclude_terms, concepts


def preset_plan(
    preset: dict, sources: list[str], *, sort: str = DEFAULT_SORT, overrides: dict[str, Any] | None = None
) -> QueryPlan:
    """将 TOML 选项和命令行覆盖项归一为计划，允许仅含筛选条件的预设。"""
    _validate_preset(preset)
    options = {PRESET_ALIASES.get(key, key): value for key, value in preset.items()}
    if overrides:
        options.update(overrides)
    options.setdefault("queries", [])
    options.setdefault("sources", sources)
    options.setdefault("sort", sort)
    if isinstance(options["sources"], str):
        options["sources"] = options["sources"].split(",")
    if "year" in options:
        options["year"] = str(options["year"])
    options["require"], options["exclude"], options["concepts"] = parse_terms(
        options.get("require", []),
        options.get("exclude", []),
        options.get("concepts", []),
    )
    return QueryPlan(**options)


def build_plan(args: argparse.Namespace, preset: dict | None, cfg: Config) -> QueryPlan:
    cli_names = {"query": "queries", "concept": "concepts", **PRESET_ALIASES}
    keys = TEXT_OPTIONS | INTEGER_OPTIONS | LIST_OPTIONS | {"oa_only", "strict_filters"}
    keys |= {"local_text", "has_abstract", "only_a"}
    overrides = {}
    for name, value in vars(args).items():
        key = cli_names.get(name, name)
        if key in keys and value is not None and value != []:
            overrides[key] = value
    return validate_plan(
        preset_plan(preset or {}, cfg.default_sources or ["openalex"], overrides=overrides)
    )


def _absolute_path(path: Path, cwd: Path) -> Path:
    expanded = path.expanduser()
    return (expanded if expanded.is_absolute() else cwd / expanded).resolve()


def _output_directory(cfg: Config, cwd: Path) -> Path:
    return _absolute_path(cfg.output_dir or Path("output"), cwd.resolve())
