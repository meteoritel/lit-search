# litsearch 便携版

自带 Python 运行时的多源文献检索工具（OpenAlex、Crossref、Europe PMC），提供人类浏览器工作台与 Agent / 终端 CLI 双入口。请保持可执行文件与 `_internal/` 位于同一目录。

## 人类用户（浏览器工作台）

- **Windows**：双击 `litsearch-ui.exe`，自动在默认浏览器打开本地工作台；退出使用页面右上角“退出程序”。
- **macOS（Apple Silicon）**：首次启动若被 Gatekeeper 拦截，在终端执行一次 `xattr -cr <本目录>`，随后双击 `litsearch-ui` 或运行 `./litsearch-ui`。
- 图形入口从本目录读取可选的 `litsearch.toml` 与 `.env`，用户级设置保存在系统配置目录（Windows：`%APPDATA%/litsearch/config.toml`；macOS：`~/.config/litsearch/config.toml`）。

## AI Agent 与终端（CLI）

Agent 仅调用同目录控制台入口（Windows：`.\litsearch.exe`；macOS：`./litsearch`）。

- 自动发现入口：[AGENTS.md](AGENTS.md)
- 自包含 CLI Skill（可直接阅读或复制进 Agent 的 skills 目录）：[skills/litsearch-cli/SKILL.md](skills/litsearch-cli/SKILL.md)
- 参数、过滤语法与退出码：运行 `.\litsearch.exe --help` 或 `./litsearch --help`

## 随附文件

- [docs/usage.md](docs/usage.md)：完整 CLI、配置优先级、筛选、排序与离线视图契约
- [.env.example](.env.example)：环境变量配置模板
- [LICENSE](LICENSE)、[PYTHON-LICENSE.txt](PYTHON-LICENSE.txt)、[PYINSTALLER-LICENSE.txt](PYINSTALLER-LICENSE.txt)：许可证文件
