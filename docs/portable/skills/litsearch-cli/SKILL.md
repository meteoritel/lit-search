---
name: litsearch-cli
description: 使用 litsearch 便携版 CLI 检索 OpenAlex、Crossref、Europe PMC 文献。适用于：把中文或口语主题整理为英文概念组并预检查询、执行单次检索并导出 JSON/Markdown/CSV/DOI 列表，或基于候选快照完成多轮离线剪枝、定向补摘要、分页证据读取与 Tier 分级。
---

# 用 litsearch 便携版 CLI 检索与筛选文献

## 可执行文件与前置规则

- 位于便携目录时，直接调用同目录控制台入口：Windows PowerShell 用 `.\litsearch.exe`，macOS 用 `./litsearch`。
- 若本 Skill 被复制到其他 skills 目录，先定位解压后的 `litsearch` 目录（保持可执行文件与 `_internal/` 同目录）或检查 `PATH` 中的 `litsearch`；在便携环境中始终调用二进制入口。
- 子进程与管道按 UTF-8 读取 `stdout` / `stderr`；结果或文件路径在 `stdout`，进度、警告与错误在 `stderr`。
- 项目面向英文学术术语，无中文库接入与自动翻译。中文主题先拆解为英文同义词 `--concept` 组。
- 默认来源 `openalex` 需要 `OPENALEX_API_KEY`；零配置使用 `--source crossref` 或 `--source europepmc`。
- 完整参数、过滤写法、配置优先级与退出码直接查 `<litsearch> --help`（或便携目录内的 `docs/usage.md`）。

## 分支 A：快速检索与导出

适合目标明确、只需一次查询并返回结果清单或 DOI 列表的任务。以下用 `litsearch` 指代所定位的可执行文件。

1. **检查预设与凭据状态（可选）**：离线执行 `litsearch --list-presets --stdout`，确认可用预设与 `openalex.key_configured`（不回显密钥）。
2. **整理英文概念并预检**：联网前运行 `--explain`，不联网也不写文件：

   ```shell
   litsearch --concept "South China Sea" --concept "haptophyte,coccolithophore" --source crossref --explain
   ```

   核对 `compiled_queries`、`sources[].query_count`、`sources[].filter_execution`、`output.directory` 与诊断信息；发现不支持或被覆盖的条件时先调整再抓取。
3. **执行检索与导出**：专题检索保留默认相关性抓取并显式传 `--sort hybrid`：

   ```shell
   # 机器读取（stdout 输出 UTF-8 JSON）
   litsearch --concept "South China Sea" --concept "haptophyte,coccolithophore" --source crossref --limit 25 --sort hybrid --stdout

   # 文件导出（默认同时写入同名 .doi.txt；不需要时加 --no-doi-list）
   litsearch "marine bacteria" --source crossref --limit 25 --sort hybrid --output output/marine.json
   ```

**完成标准**：命令退出码为 `0`；检查 `diagnostics`（尤其 `empty_results`、`fetch_window_limited`、`unsupported_filter`）。退出码非 `0` 时按 `--help` 说明排查（2=参数/目标错误，3=配置/缺 Key，4=网络/远端错误，5=写文件失败），勿把 `stderr` 当作结果解析。

## 分支 B：宽召回与分级筛选

当任务需要从大候选池做多轮离线剪枝、缺摘要定向补齐、分页读取 Digest、逐 ID 查看摘要原文并产出 Tier 分级清单时，按以下顺序按需加载同目录参考文件：

1. 先读 [references/screening.md](references/screening.md)：掌握 `--save-snapshot`、Manifest 剪枝、B 桶定向 `--enrich-snapshot`、`--view digest` 游标续页、`--view details` 证据读取与抽检规则。
2. 需要汇总判读批次、定义 Tier 或交付 `tiers.json` / `selected.doi.txt` / `audit.json` 时，再读 [references/review.md](references/review.md)。
