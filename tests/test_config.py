"""三层配置回退、预设展开与参数校验。"""

from __future__ import annotations

import pytest

import litsearch

TOML = """\
output_dir = "from-toml"
mailto = "toml@example.com"
default_sources = ["openalex"]

[api_keys]
openalex = "from-toml"

[presets.marine]
queries = ["marine protist"]
year = "2021-2026"
limit = 7
require = ["amplicon,asv", "protist,bacteria"]
sort = "year"
"""

DOTENV = "OPENALEX_API_KEY=from-dotenv\nLITSEARCH_OUTPUT_DIR=from-dotenv\n"


@pytest.fixture(autouse=True)
def isolate_user_config(tmp_path, monkeypatch):
    """确保测试绝不会命中本机真实的用户级配置。"""
    monkeypatch.setenv("APPDATA", str(tmp_path / "isolated-appdata"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "isolated-home"))
    monkeypatch.setenv("HOME", str(tmp_path / "isolated-home"))
    monkeypatch.delenv("LITSEARCH_CONFIG", raising=False)


# --------------------------------------------------------------------------- #
# 三层回退
# --------------------------------------------------------------------------- #

def test_env_beats_toml_beats_dotenv(tmp_path):
    config_path = tmp_path / "config.toml"
    config_path.write_text(TOML, encoding="utf-8")
    (tmp_path / ".env").write_text(DOTENV, encoding="utf-8")
    base_env = {"LITSEARCH_CONFIG": str(config_path)}

    cfg = litsearch.load_config(tmp_path, env=base_env)
    assert cfg.api_keys["openalex"] == "from-toml"
    assert cfg.output_dir == tmp_path / "from-toml"
    assert cfg.mailto == "toml@example.com"
    assert cfg.config_path == config_path
    assert cfg.default_sources == ["openalex"]

    cfg_env = litsearch.load_config(tmp_path, env=dict(
        base_env, OPENALEX_API_KEY="from-env", LITSEARCH_OUTPUT_DIR="from-env"))
    assert cfg_env.api_keys["openalex"] == "from-env"
    assert cfg_env.output_dir == tmp_path / "from-env"


def test_dotenv_is_the_last_fallback(tmp_path):
    (tmp_path / ".env").write_text(DOTENV, encoding="utf-8")
    cfg = litsearch.load_config(tmp_path, env={})
    assert cfg.api_keys["openalex"] == "from-dotenv"
    assert cfg.output_dir == tmp_path / "from-dotenv"
    assert cfg.config_path is None


def test_missing_config_everywhere_is_not_an_error(tmp_path):
    cfg = litsearch.load_config(tmp_path, env={})
    assert cfg.api_keys == {}
    assert cfg.presets == {}
    assert cfg.output_dir is None
    assert cfg.default_sources is None


def test_broken_toml_raises_config_error(tmp_path):
    bad = tmp_path / "bad.toml"
    bad.write_text("a = [1, 2", encoding="utf-8")
    with pytest.raises(litsearch.ConfigError):
        litsearch.load_config(tmp_path, env={"LITSEARCH_CONFIG": str(bad)})


def test_parse_env_file_handles_quotes_comments_and_blanks(tmp_path):
    path = tmp_path / ".env"
    path.write_text('# c\n\nA=1\nB="two"\nC=\'three\'\nD=has=equals\n', encoding="utf-8")
    assert litsearch.config.parse_env_file(path) == {
        "A": "1", "B": "two", "C": "three", "D": "has=equals"}


def test_parse_env_file_missing_file_returns_empty(tmp_path):
    assert litsearch.config.parse_env_file(tmp_path / "nope.env") == {}


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig"])
@pytest.mark.parametrize("first_key", ["OPENALEX_API_KEY", "LITSEARCH_OUTPUT_DIR"])
def test_dotenv_bom_preserves_first_key_and_configuration_priority(tmp_path, encoding, first_key):
    pairs = {"OPENALEX_API_KEY": "test-dotenv-key", "LITSEARCH_OUTPUT_DIR": "dotenv-output"}
    keys = [first_key, *(key for key in pairs if key != first_key)]
    (tmp_path / ".env").write_text(
        "\n".join(f'{key}="{pairs[key]}"' for key in keys) + "\n\n", encoding=encoding)
    cfg = litsearch.load_config(tmp_path, env={})
    assert cfg.api_keys["openalex"] == "test-dotenv-key"
    assert cfg.output_dir == tmp_path / "dotenv-output"
    (tmp_path / "litsearch.toml").write_text('output_dir = "toml-output"\n', encoding="utf-8")
    cfg = litsearch.load_config(tmp_path, env={"OPENALEX_API_KEY": "test-process-key"})
    assert cfg.api_keys["openalex"] == "test-process-key"
    assert cfg.output_dir == tmp_path / "toml-output"


def test_dotenv_rejects_invalid_utf8(tmp_path):
    (tmp_path / ".env").write_bytes(b"OPENALEX_API_KEY=\xff\n")
    with pytest.raises(litsearch.ConfigError, match="无法读取配置"):
        litsearch.load_config(tmp_path, env={})


def test_project_local_litsearch_toml_is_used_without_a_user_config(tmp_path):
    (tmp_path / "litsearch.toml").write_text(
        'output_dir = "from-project"\n[presets.p]\nqueries = ["q"]\n',
        encoding="utf-8")
    cfg = litsearch.load_config(tmp_path, env={})
    assert cfg.output_dir == tmp_path / "from-project"
    assert "p" in cfg.presets


def test_project_local_presets_layer_under_the_user_config(tmp_path):
    (tmp_path / "litsearch.toml").write_text(
        '[presets.shared]\nqueries = ["from-project"]\n'
        '[presets.only_project]\nqueries = ["p"]\n',
        encoding="utf-8")
    user = tmp_path / "user.toml"
    user.write_text('[presets.shared]\nqueries = ["from-user"]\n', encoding="utf-8")
    cfg = litsearch.load_config(tmp_path, env={"LITSEARCH_CONFIG": str(user)})
    assert cfg.presets["shared"]["queries"] == ["from-user"]   # 高优先级覆盖同名
    assert cfg.presets["only_project"]["queries"] == ["p"]     # 项目级仍然可见


# --------------------------------------------------------------------------- #
# key 检查
# --------------------------------------------------------------------------- #

def test_check_keys_raises_for_openalex_without_key():
    with pytest.raises(litsearch.ConfigError, match="API key") as error:
        litsearch.config.check_keys(["openalex"], litsearch.Config())
    message = str(error.value)
    assert "openalex.org/settings/api" in message
    assert "OPENALEX_API_KEY" in message
    assert "--source crossref" in message


def test_check_keys_allows_crossref_without_key():
    litsearch.config.check_keys(["crossref"], litsearch.Config())


# --------------------------------------------------------------------------- #
# 预设展开与优先级
# --------------------------------------------------------------------------- #

PRESET = {
    "queries": ["marine protist"],
    "year": "2021-2026",
    "limit": 7,
    "require": ["amplicon,asv", "protist,bacteria"],
    "sort": "year",
}


def test_preset_expands_when_cli_is_silent():
    args = litsearch.cli.build_parser().parse_args([])
    plan = litsearch.config.build_plan(args, PRESET, litsearch.Config())
    assert plan.queries == ["marine protist"]
    assert plan.limit == 7
    assert plan.year == "2021-2026"
    assert plan.sort == "year"
    assert plan.require == [["amplicon", "asv"], ["protist", "bacteria"]]


def test_cli_overrides_preset_and_replaces_lists_wholesale():
    args = litsearch.cli.build_parser().parse_args(
        ["other query", "--limit", "3", "--sort", "citations", "--require", "x,y"])
    plan = litsearch.config.build_plan(args, PRESET, litsearch.Config())
    assert plan.queries == ["other query"]
    assert plan.limit == 3
    assert plan.sort == "citations"
    assert plan.require == [["x", "y"]]
    assert plan.year == "2021-2026"          # 未被覆盖的仍来自 preset


@pytest.mark.parametrize("preset,field,expected", [
    ({"queries": ["q"], "type": "article"}, "work_type", "article"),
    ({"queries": ["q"], "source": ["crossref"]}, "sources", ["crossref"]),
])
def test_preset_aliases_map_to_canonical_fields(preset, field, expected):
    args = litsearch.cli.build_parser().parse_args([])
    plan = litsearch.config.build_plan(args, preset, litsearch.Config())
    assert getattr(plan, field) == expected


def test_preset_oa_only_can_be_switched_off_from_cli():
    args = litsearch.cli.build_parser().parse_args(["--no-oa-only"])
    plan = litsearch.config.build_plan(args, {"queries": ["q"], "oa_only": True},
                                litsearch.Config())
    assert plan.oa_only is False


def test_config_default_sources_used_when_cli_is_silent():
    args = litsearch.cli.build_parser().parse_args(["q"])
    plan = litsearch.config.build_plan(args, None, litsearch.Config(default_sources=["crossref"]))
    assert plan.sources == ["crossref"]


# --------------------------------------------------------------------------- #
# 参数校验
# --------------------------------------------------------------------------- #

def test_missing_query_is_a_usage_error():
    args = litsearch.cli.build_parser().parse_args([])
    with pytest.raises(litsearch.UsageError):
        litsearch.config.build_plan(args, None, litsearch.Config())


def test_unknown_source_is_a_usage_error():
    args = litsearch.cli.build_parser().parse_args(["q", "--source", "pubmed"])
    with pytest.raises(litsearch.UsageError, match="pubmed"):
        litsearch.config.build_plan(args, None, litsearch.Config())


@pytest.mark.parametrize("bad", ["20x4", "2020-", "-2020", "2020-2021-2022"])
def test_bad_year_is_a_usage_error(bad):
    args = litsearch.cli.build_parser().parse_args(["q", "--year", bad])
    with pytest.raises(litsearch.UsageError):
        litsearch.config.build_plan(args, None, litsearch.Config())


def test_year_whitespace_is_normalised():
    args = litsearch.cli.build_parser().parse_args(["q", "--year", "2021 - 2026"])
    plan = litsearch.config.build_plan(args, None, litsearch.Config())
    assert plan.year == "2021-2026"


def test_limit_must_be_positive():
    args = litsearch.cli.build_parser().parse_args(["q", "--limit", "0"])
    with pytest.raises(litsearch.UsageError):
        litsearch.config.build_plan(args, None, litsearch.Config())


def test_dotenv_supports_litsearch_mailto_with_crossref_mailto_precedence(tmp_path):
    (tmp_path / ".env").write_text("LITSEARCH_MAILTO=lit@example.com\n", encoding="utf-8")
    cfg = litsearch.load_config(tmp_path, env={})
    assert cfg.mailto == "lit@example.com"
    assert cfg.origins["mailto"] == str(tmp_path / ".env")

    (tmp_path / ".env").write_text(
        "LITSEARCH_MAILTO=lit@example.com\nCROSSREF_MAILTO=cr@example.com\n",
        encoding="utf-8",
    )
    cfg2 = litsearch.load_config(tmp_path, env={})
    assert cfg2.mailto == "cr@example.com"


@pytest.mark.parametrize("bad_kwargs", [
    {"default_sources": ["unknown"]},
    {"default_sources": []},
    {"presets": {"bad": "not-a-dict"}},
    {"output_dir": 123},
    {"mailto": 123},
])
def test_search_client_validates_config_structure(bad_kwargs):
    with pytest.raises(litsearch.ConfigError):
        litsearch.SearchClient(litsearch.Config(**bad_kwargs))


def test_source_list_is_deduplicated_by_lowercasing():
    args = litsearch.cli.build_parser().parse_args(["q", "--source", "OpenAlex, crossref"])
    plan = litsearch.config.build_plan(args, None, litsearch.Config())
    assert plan.sources == ["openalex", "crossref"]


@pytest.mark.parametrize("port", ["-1", "65536", "true", "42.0", '"80"'])
def test_ui_port_is_an_integer_in_range(tmp_path, port):
    (tmp_path / "litsearch.toml").write_text("[ui]\nport = " + port, encoding="utf-8")
    with pytest.raises(litsearch.ConfigError, match="ui.port"):
        litsearch.load_config(tmp_path, env={})


def test_user_settings_preserve_presets_and_port_origins(tmp_path, monkeypatch):
    import tomllib

    env = dict(APPDATA=str(tmp_path), HOME=str(tmp_path))
    project = tmp_path / "litsearch.toml"
    project.write_text("[ui]\nport=101", encoding="utf-8")
    assert litsearch.load_config(tmp_path, env).ui_port == 101
    path = litsearch.config.user_config_path(env)
    path.parent.mkdir(parents=True)
    initial = 'default_sources=["crossref"]\n' + TOML.replace('default_sources = ["openalex"]', '')
    initial += '\n[presets."中文.🪸"]\nqueries = ["a\\nb"]\noa_only=true\n'
    path.write_text(initial, encoding="utf-8")
    litsearch.config.save_user_config(env=env, port=0, mailto="lab@example.org")
    before = path.read_bytes()
    document = tomllib.loads(before.decode())
    assert document == {**tomllib.loads(initial), "ui": {"port": 0}, "mailto": "lab@example.org"}
    assert litsearch.load_config(tmp_path, env).ui_port == 0
    explicit = tmp_path / "override.toml"
    explicit.write_text("[ui]\nport=202", encoding="utf-8")
    env["LITSEARCH_CONFIG"] = str(explicit)
    assert litsearch.load_config(tmp_path, env).ui_port == 202
    env["LITSEARCH_UI_PORT"] = "303"
    assert litsearch.load_config(tmp_path, env).origins["ui.port"] == "env:LITSEARCH_UI_PORT"
    assert litsearch.load_config(tmp_path, env, port=404).ui_port == 404

    def fail_replace(source, target):
        assert source.parent == target.parent == path.parent
        raise PermissionError("locked")

    monkeypatch.setattr(litsearch.config.os, "replace", fail_replace)
    with pytest.raises(litsearch.ConfigError, match="locked"):
        litsearch.config.save_user_config(env=env, clear_key=True)
    assert path.read_bytes() == before
    assert list(path.parent.iterdir()) == [path]
