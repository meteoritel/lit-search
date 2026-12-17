# 开发、测试与交付

## 环境与检查

要求 Python 3.12+ 和 uv。运行时仅使用标准库；开发依赖由 pyproject.toml 声明，uv.lock 固定解析结果。

在项目根目录执行：

```shell
uv sync --locked --extra dev
uv run --locked --extra dev python scripts/check.py
```

`scripts/check.py` 是统一验收入口，依次执行 Ruff、mypy、pytest、`uv build` 和分发检查。任一步失败即停止。本地与 GitHub Actions 使用同一命令；CI 配置覆盖 Windows / Linux（Python 3.12 / 3.14）与 macOS arm64（Python 3.12），并通过 `workflow_call` 供 Release 工作流复用。

定位问题时可用 `uv run --locked --extra dev python -m pytest tests/test_cli.py` 单独运行相关回归。完整验收使用统一入口。

## 职责与数据流

```text
cli → config → QueryPlan → SearchClient.search → SearchResult → render
ui.server → ui.workspace → SearchClient.capture → Snapshot → screen → ui.views
                       ↘ SearchClient.enrich_snapshot → 派生 Snapshot
SearchClient → providers → http
             → merge → ranking / screening
```

`src/litsearch` 顶层维护公开 Python 导入契约，`__main__` 运行 CLI。基础类型在 `models` 中。`client` 按来源分配独立限速的传输对象，按计划顺序合并结果。`providers` 封装来源查询、分页和字段映射。`screening` 负责快照验证、重筛、复核证据、视图与报告。`render` 负责格式渲染和 CLI 文件输出。

`ui` 从包内 `assets` 读取原生 HTML、CSS、ES Modules 和图标。`ui.server` 仅绑定回环地址，首页注入进程令牌，业务请求验证 Host、同源信息及令牌。`ui.workspace` 在锁内切换当前任务和 `ActiveSnapshot`，网络请求在锁外执行。每个 `ActiveSnapshot` 固定快照内容版本，用独立的锁保护最近一次按规范化规则计算的 `ScreeningResult`。`ui.views` 从有序候选中切取当前页，导出时按相同规则渲染完整结果。核心模块不依赖浏览器或终端入口。

配置和检索意图共用校验规则。合并保留来源身份、逐查询排名与摘要来源；False 和 0 是有效值。主题过滤在合并和摘要补齐后执行；补摘要不增加检索投票，RRF 按独立来源与查询计票。契约见 [Python 文档](python.md)与 [CLI 文档](usage.md)。

## 离线测试

检索测试使用离线 opener 与内存响应，未安排的额外请求会使测试失败。正常请求等待与重试等待均受测试控制。新增网络行为应提供明确响应，并覆盖请求映射、异常结构、分页结束与诊断。

多源响应使用 `RouterOpener` 按主机分队列。`tests/test_ui.py` 在临时配置目录启动 `127.0.0.1:0`，用真实 HTTP 请求覆盖任务切换、鉴权、配置、导入导出和标签页生命周期。可在仓库根目录运行 `python .agents/skills/litsearch-workflow/scripts/check_example.py` 检查 Agent 快照交接。

业务规则优先经过 `SearchClient.search` 或 CLI 验证；合并、文本匹配和排序保留有独立业务意义的单元回归。`tests/fixtures` 保存现役响应样例，以及摘要补齐回归使用的固定元数据和标签。

## 版本与分发

版本的唯一来源是源码中的 `__version__`，setuptools 从该属性生成元数据。wheel 包含标准包、离线静态资源、双入口与分发元数据；sdist 包含源码、现役测试及 fixtures、用户文档、环境变量模板和统一验收脚本。本地专题预设保存在受 Git 忽略的 `.local/presets/`；资料与计划档案、本地测试配置均不进入分发包。

统一验收在临时隔离环境离线安装当前 wheel，核对版本、安装后的 import 与 CLI、离线检索 JSON、配置解释、CP936 默认环境下的 UTF-8 输出、CSV stdout 与文件字节一致性，以及 `python -m litsearch`、`litsearch-ui` 和包内资源读取；同时检查发布 tag 的接受与拒绝、sdist 资源与许可证元数据。构建产物位于 `dist/`。

### 便携包（Windows x64 / macOS arm64）

便携版使用 Python 3.12 和 PyInstaller `onedir`，`scripts/portable.spec` 使用独立的 Analysis 和 EXE 生成控制台与图形入口，单次 COLLECT 将解释器和前端资源放入共享的 `_internal/`。PyInstaller 属于锁定的 `release` 开发依赖组，按 Windows x64 与 macOS arm64 / Python 3.12 条件安装；wheel 的运行时依赖保持为空。

在 Windows x64 或 macOS arm64 上执行：

```shell
uv sync --locked --python 3.12 --extra dev --group release
uv run --locked --python 3.12 --extra dev --group release python scripts/check.py
uv run --locked --python 3.12 --extra dev --group release python scripts/release.py build
```

`scripts/release.py` 复用源码版本，检查 wheel 与当前源码一致，在临时目录构建便携包，从 `docs/portable/` 附入便携版专属的 `README.md`、`AGENTS.md` 与自包含 `skills/litsearch-cli/`，并从仓库附入项目及 Python/PyInstaller 许可证、`.env.example`、`docs/usage.md` 和 `docs/python.md`（不直接复制仓库根目录的 `README.md`）。若当前 Python 安装目录不包含 `LICENSE.txt`（例如 macOS 上 `uv` 管理的独立 Python 构建），可通过 `--python-license <路径>` 显式指定与当前 Python 版本对应的 `LICENSE`。构建过程只复制明确列出的用户资料，不读取本机凭据文件。

Windows 便携包使用标准 ZIP 归档并校验 PE 子系统与 `python312.dll`；macOS arm64 便携包使用 `ditto` 归档以保留符号链接、可执行权限与签名，并校验 `arm64` Mach-O 架构、共享运行时及 `codesign --verify --strict`。

验收从 ZIP 解压产物（macOS 使用 `ditto -x -k`），在带中文和空格的路径、独立调用目录、隔离配置以及不含 Python 的 PATH 中执行，覆盖版本、帮助、UTF-8 输出、错误退出码、`--explain` 和当前目录 TOML 发现；同时核对便携版 `README.md` 不含仓库安装/开发噪声、`skills/litsearch-cli/SKILL.md` 的 frontmatter 以及便携文档与 Skill 的相对链接完整性。图形入口以 `--port <空闲端口> --no-browser` 启动，验证健康响应、首页令牌、静态资源、初始化与显式退出。wheel 和便携包同时检查凭据文件及外链资源。所有检查通过后才替换 `dist/release/` 中的发布附件：

- `litsearch-<版本>-windows-x64.zip`：完整的 `litsearch/` 目录，包含 `litsearch-ui.exe`、`litsearch.exe`、`_internal/` 和随附资料。
- `litsearch-<版本>-macos-arm64.zip`：完整的 `litsearch/` 目录，包含 `litsearch-ui`、`litsearch`、`_internal/` 和随附资料。
- `litsearch-<版本>-py3-none-any.whl`、`litsearch-<版本>.tar.gz`：已验收的 Python 分发产物。

### GitHub Release

`.github/workflows/release.yml` 在推送 `v*` tag 时触发。工作流先在 `verify-tag` 作业快速核对 tag 严格等于 `v<源码 __version__>`，不匹配立即失败；随后并行启动两条链路：一条调用 CI 工作流（传入 `skip_macos: true`）执行 Windows / Linux 检查并产出 `python-distributions`，待其完成后由 `build-windows` 取回已验收的 wheel / sdist 构建并验收 Windows 便携 ZIP；另一条由 `build-macos` 在同一台 `macos-15`（arm64）上强制使用 `uv` 托管 Python（`UV_PYTHON_PREFERENCE=only-managed`，避免系统 `Python.framework` 签名校验问题）连续完成 macOS arm64 全量 `scripts/check.py`、拉取与当前 Python 补丁版本一致的 CPython `LICENSE`（通过 `--python-license` 传入）以及便携 ZIP 构建验收，避免为检查与构建重复申请 macOS 虚拟机。

发布作业只在 `check`、`build-windows` 与 `build-macos` 全部成功后运行，汇总 `python-distributions`、`portable-windows-x64` 与 `portable-macos-arm64` 附件，使用 GitHub Actions 自动注入的 `GITHUB_TOKEN` 创建草稿 Release、上传全部附件并公开发布。只有该作业授予 `contents: write`（需确保仓库 Actions 设置允许工作流请求写权限，无需额外配置 PAT 或 PyPI 凭据）。Release 使用 GitHub 自动生成的说明，已有同名 Release 时停止，不覆盖既有附件；若创建草稿后公开阶段因瞬时网络失败，可在 GitHub 网页手动发布或删除残留草稿后重跑。

发布时先更新源码 `__version__`，提交并推送经过验收的代码，再为该提交创建对应 tag。例如源码版本为 `0.5.0` 时：

```shell
git tag v0.5.0
git push origin v0.5.0
```

上述推送会自动发布 GitHub Release。项目发布渠道为 GitHub Releases，PyPI 同名项目不属于本仓库。

来源协议调整时，先核对 [官方契约](python.md#外部来源契约)，再使用响应样例验证映射与分页。真实在线检索使用个人配置，凭据保存在环境变量或受忽略的配置文件中，请求地址中的凭据应脱敏。

## 文档与计划

- README 提供安装与最短调用路径。
- usage.md 维护工作台、CLI、配置、筛选、排序和输出规则；python.md 维护 Python 接口与结果契约。
- `docs/portable/` 维护便携包专属的 `README.md`、`AGENTS.md` 与自包含 `skills/litsearch-cli/`；修改离线筛选或判读交付规则时，同步更新 `.agents/skills/litsearch-workflow/` 与 `docs/portable/skills/litsearch-cli/`。
- docs/agents 维护 Agent 工作流约定，AGENTS.md 提供规则入口。
- 临时实施计划放入 docs/plans；完成验收后移至受 Git 忽略的 `.local/archive/`，按日期与主题归档。
- 停用的研究报告和评测资料保存在 `.local/archive/`。正式文档和代码注释只描述当前已确认行为。

`.local/` 用于受忽略的本地测试证据，`output/` 用于检索产物。归档原始日志和配置时保留其忽略边界，凭据不进入公开档案。
