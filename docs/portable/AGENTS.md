# litsearch 便携包 Agent 入口

本目录为 `litsearch` 便携分发包，不含 Python 开发环境。Agent 使用同目录控制台可执行文件检索文献（Windows：`.\litsearch.exe`；macOS：`./litsearch`）；`litsearch-ui` / `litsearch-ui.exe` 仅供人类浏览器交互。

## 前置约束

- 保持可执行文件与 `_internal/` 同目录；可从任意工作目录通过绝对路径调用。CLI 从当前调用目录读取 `./litsearch.toml` 与 `./.env`。
- 子进程与管道统一按 UTF-8 解码 `stdout` 与 `stderr`；结果或写入路径走 `stdout`，进度、警告与错误走 `stderr`。
- 面向英文学术术语检索，不做自动翻译；默认来源 `openalex` 需要 `OPENALEX_API_KEY`，免 Key 检索显式传 `--source crossref` 或 `--source europepmc`。
- 参数表、过滤语法与退出码以 `<litsearch> --help` 为准。

## 按需查阅

- 执行快速检索、将中文主题转为英文概念组、导出结果或进行宽召回分级筛选：读取 [skills/litsearch-cli/SKILL.md](skills/litsearch-cli/SKILL.md)。
- 查阅配置优先级、完整参数语义、离线筛选与视图规则：查阅 [docs/usage.md](docs/usage.md)。
- 解析 `--stdout` JSON 字段或按 `diagnostics[].code` 分支：查阅 [docs/python.md](docs/python.md#json-结果)。
