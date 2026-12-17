# litsearch

多源文献检索工具，提供本地浏览器工作台、CLI 和 Python 接口。支持 OpenAlex、Crossref、Europe PMC，统一合并、补摘要、过滤和排序，输出 Markdown、JSON、CSV 或供 Zotero 导入的 DOI 列表。

Windows x64 与 macOS arm64 便携版自带 Python；安装 wheel 或直接运行源码时要求 Python 3.12+，运行时仅使用标准库。浏览器默认用免 Key 来源和综合相关度排序。CLI 默认检索 OpenAlex，按被引数排序。

项目面向以英文术语组织的文献检索，**不支持中文数据库接入、中文分词与中英自动翻译**；中文主题请先整理为英文词或 `--concept` 概念组。CLI 中文提示、UTF-8 输入输出与中文路径均受支持。详见[检索范围](docs/usage.md#检索范围)。

## 安装

从 [GitHub Releases](https://github.com/meteoritel/lit-search/releases) 下载发布产物，无需克隆仓库。Release 提供 Windows x64 便携 ZIP、macOS arm64 便携 ZIP、wheel 和 sdist。

### Windows x64 便携版（推荐）

完整解压 `litsearch-<版本>-windows-x64.zip`，打开其中的 `litsearch` 文件夹。请将两个程序和 `_internal/` 放在一起。

**用浏览器查文献**

1. 双击 `litsearch-ui.exe`。默认浏览器会打开 [本地工作台](http://127.0.0.1:18421/)，无需安装 Python。
2. 输入 `marine bacteria`，点击“检索”。Crossref 与 Europe PMC 可直接使用。需要 OpenAlex 时点击来源名称填写 Key。
3. 点击摘要展开阅读。筛选后可复制全部 DOI 到 Zotero，或从“导出”下载完整快照供下次继续。
4. 使用右上角“退出程序”结束运行。升级时解压新版本即可继续使用保存在用户目录的设置。

**用终端或 AI Agent 查文献**

在便携目录打开 PowerShell，执行以下命令。

~~~powershell
.\litsearch.exe "marine bacteria" --source crossref --limit 10 --sort hybrid --stdout
.\litsearch.exe "marine bacteria" --source crossref --save-snapshot candidates.json
.\litsearch.exe --from-json candidates.json --view digest
~~~

可把 `candidates.json` 拖进工作台。解压目录内包含面向 AI Agent 的 `AGENTS.md` 与自包含 `skills/litsearch-cli/`。CLI 从调用目录发现项目配置，图形便携入口从程序所在目录读取 `litsearch.toml` 与 `.env`。如使用这些文件，升级时一并复制。详见[工作台与配置](docs/usage.md#本地文献工作台)。

### macOS arm64 便携版（Apple Silicon）

使用 Finder 双击或 `ditto -x -k litsearch-<版本>-macos-arm64.zip .` 完整解压，保留其中的符号链接和可执行权限。请将 `litsearch`、`litsearch-ui` 和 `_internal/` 放在同一个 `litsearch` 文件夹中。

便携版仅做 ad-hoc 签名，未经过 Apple 公证；从浏览器下载后首次启动若被 Gatekeeper 拦截，在终端执行一次：

~~~shell
xattr -cr /path/to/litsearch
~~~

在便携目录打开终端，运行 `./litsearch-ui`（或双击该程序）即可打开 [本地工作台](http://127.0.0.1:18421/)，无需安装 Python；CLI 用法与下文相同，将 `litsearch` 替换为 `./litsearch`，解压目录内同样包含面向 Agent 的 `AGENTS.md` 与 `skills/litsearch-cli/`。图形便携入口从程序所在目录读取 `litsearch.toml` 与 `.env`，CLI 从调用目录发现项目配置。

### 用 wheel 安装工作台和 CLI

下载 Release 中的 `litsearch-<版本>-py3-none-any.whl`。已安装 [uv](https://docs.astral.sh/uv/getting-started/installation/) 时，在下载目录将命令安装到独立工具环境；将下面的 `<版本>` 替换为下载文件名中的版本：

```shell
uv tool install --python 3.12 ./litsearch-<版本>-py3-none-any.whl
litsearch --version
litsearch-ui
```

若终端找不到 `litsearch`，执行 `uv tool update-shell` 后重新打开终端。

### 使用 pip 安装并调用 Python

Windows PowerShell：

```powershell
python -m venv .venv
.venv/Scripts/python.exe -m pip install ./litsearch-<版本>-py3-none-any.whl
.venv/Scripts/litsearch.exe --help
```

macOS / Linux：

```shell
python3 -m venv .venv
.venv/bin/python -m pip install ./litsearch-<版本>-py3-none-any.whl
.venv/bin/litsearch --help
```

这两种方式都可在对应虚拟环境中 `import litsearch`。激活环境后，可直接使用 `python` 和 `litsearch` 命令。

请使用本仓库 Release 中的 wheel 安装。

### 从源码运行

克隆仓库后可用 uv 运行标准包。

```shell
git clone https://github.com/meteoritel/lit-search.git
cd lit-search
uv run --locked python -m litsearch --help
uv run --locked python -m litsearch.ui
```

安装后，以下命令中的 `litsearch` 也可替换为 `.\litsearch.exe` 或 `python -m litsearch`。

## CLI 第一次检索

默认来源为 `openalex`（需要 API key）；**零配置试用**请显式指定免 key 的 `--source crossref` 或 `--source europepmc`：

```shell
# 免 key 试用（--stdout 输出 JSON，--sort hybrid 按主题证据排序）
litsearch "marine bacteria" --source crossref --limit 10 --sort hybrid --stdout

# 联网前离线检查实际查询、各源查询条数与筛选能力
litsearch "marine bacteria" --source crossref --explain
```

中文主题建议按“整理英文概念组 → `--explain` 核对 → `--sort hybrid` 检索”三步执行：

```shell
litsearch --concept "Western North Pacific,Kuroshio" --concept "water mass,NPIW" --source crossref --explain
litsearch --concept "Western North Pacific,Kuroshio" --concept "water mass,NPIW" --source crossref --limit 20 --sort hybrid --stdout
```

日志与诊断统一写入 stderr。使用默认 OpenAlex 来源时，先在 [OpenAlex](https://openalex.org/settings/api) 获取 key，再写入当前目录的 UTF-8 `.env`（参考 [.env.example](.env.example)）：

```dotenv
OPENALEX_API_KEY=your-key
```

也可使用进程环境变量或用户级 TOML（Windows：`%APPDATA%/litsearch/config.toml`，macOS / Linux：`~/.config/litsearch/config.toml`）：

```toml
[api_keys]
openalex = "your-key"
```

配置优先级与筛选能力见 [CLI 文档](docs/usage.md)。

## 检索与输出

```shell
# 多源合并 + 标题/摘要硬过滤 + hybrid 排序
litsearch "marine protist grazing" --source openalex,europepmc --year 2022-2026 --limit 100 --require "marine,seawater,ocean,coastal" --sort hybrid --max-results 30

# 硬过滤前补齐缺失摘要（最多查询 20 个未缓存的新 DOI）
litsearch "marine protist" --source crossref --enrich-abstracts 20 --require "seasonal,monthly" --stdout

# 导出 JSON 文件；若不需要顺带生成 .doi.txt，可追加 --no-doi-list
litsearch "marine bacteria" --source crossref --output output/marine.json --doi-list output/marine.doi.txt
litsearch "marine bacteria" --source crossref --output output/marine.json --no-doi-list
```

文件模式默认在 `output/` 下生成 Markdown 与同名 `.doi.txt`（stdout 打印写入路径）。`--output` 支持 `.md`、`.csv`、`.json`，目标已存在时需显式 `--overwrite`。

- `--limit` 控制每个来源、每个查询的候选窗口；`--max-results` 控制最终输出上限。
- `--require` 组内 OR、组间 AND 匹配标题与摘要，缺失摘要会直接影响留存。
- 默认按相关性取数、按被引数展示；专题检索建议搭配 `--sort hybrid`，避免盲目使用 `--fetch-sort citations` 挤出贴题文献。详见[候选、过滤与排序](docs/usage.md#候选过滤与排序)。

可在 TOML 配置中定义命名预设并通过 `--preset NAME` 调用（`--list-presets` 可离线列出已有预设与凭据状态），格式见[配置发现与优先级](docs/usage.md#配置发现与优先级)。

## Python 调用

在安装了本项目的 Python 环境中，配置由调用方显式提供，结果通过返回值交付：

```python
from litsearch import Config, QueryPlan, SearchClient

client = SearchClient(Config())
result = client.search(QueryPlan(
    queries=["marine protist grazing"],
    sources=["crossref"],
    limit=50,
    max_results=20,
    sort="hybrid",
))

for record in result.records:
    print(record.doi, record.title)

payload = result.to_dict()
```

## 文档与开发

- [CLI、配置与检索工作流](docs/usage.md)
- [Python 接口与 JSON 契约](docs/python.md)
- [开发、离线测试与分发验收](docs/development.md)

历史计划与评测资料保存在受 Git 忽略的 `.local/archive/`。

安装开发依赖后，本地与 CI 使用同一验收入口：

```shell
uv sync --locked --extra dev
uv run --locked --extra dev python scripts/check.py
```

该入口执行 Ruff、mypy、离线回归、构建及安装产物检查。许可证：[MIT](LICENSE)。
