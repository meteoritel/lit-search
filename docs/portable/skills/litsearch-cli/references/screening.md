# 宽召回与离线分级筛选流程

以下用 `litsearch` 指代已定位的便携可执行文件（Windows `.\litsearch.exe` 或 macOS `./litsearch`）。从本轮独立输出目录运行，将需要留档或判读的视图 `stdout` 分别保存为 UTF-8 JSON（如 `broad.json`、`final.json`、`details-1.json`）。

## 1. 预检并保存宽召回快照

手头已有候选快照或 schema v1 结果时，跳到第 2 步。抓取前先记录研究问题、纳入排除标准、检索窗口与复核预算，预检确认后再保存快照：

```shell
litsearch --concept "estuary,estuarine" --concept "ciliate,ciliates" --source crossref --limit 100 --explain
litsearch --concept "estuary,estuarine" --concept "ciliate,ciliates" --source crossref --limit 100 --save-snapshot candidates.json
```

核对 `compiled_queries`、`sources[].query_count`、`sources[].filter_execution`、`plan.limit` 与 `diagnostics`。为潜在相关研究保留足够窗口。后续只把快照路径传给 CLI，避免把整份候选文件读入上下文。

## 2. Manifest 剪枝与缺摘要队列检查

```shell
litsearch --from-json candidates.json --view manifest
litsearch --from-json candidates.json --local-type article --sort bm25 --view manifest
litsearch --from-json candidates.json --local-type article --sort bm25 --view digest --bucket B --page-size 10
```

- 先读 `coverage`、`windows.stop_reasons`、`counts`、`facets` 与 `require`；利用分面识别类型或期刊噪声后再调整筛选条件。
- `require.per_group` 使用 `require.denominator`（通过分面与排除规则后的集合）。筛空时先检查最窄条件与 `require.abstract_missing_failed_require`。
- A/B/C 桶仅决定复核优先级，Tier 始终由证据判读决定。施加严格 `--require` 前，检查 B 桶中 `enrichment_eligible` 为 `true` 的记录，按预算定向向 Europe PMC 补齐（输出文件必须不同于输入文件）：

```shell
litsearch --from-json candidates.json --local-type article --enrich-snapshot enriched.json --id r4 --enrich-budget 1
litsearch --from-json enriched.json --local-type article --sort bm25 --view digest --bucket B --page-size 10
```

- 仅利用已有缓存时可用 `--enrich-budget 0`。无候选可补、预算用尽或返回 `not_found` 时，按现有证据复核，证据不足记为 `pending`。补齐成功后改用派生快照；网络失败时保留原输入重试。
- 从 schema v1 旧结果重筛且缺少逐查询排名证据时，用显式概念配合 `--sort bm25`，或选择 `citations`、`year`、`relevance`。

## 3. 分页 Digest、抽检与 Details 取证

跳过补齐时继续以 `candidates.json` 为输入：

```shell
litsearch --from-json enriched.json --local-type article --sort bm25 --require "time series,monthly" --view manifest
litsearch --from-json enriched.json --local-type article --sort bm25 --require "time series,monthly" --view digest --page-size 10
litsearch --from-json enriched.json --local-type article --sort bm25 --require "time series,monthly" --view digest --page-size 10 --cursor "NEXT_CURSOR"
litsearch --from-json enriched.json --local-type article --sort bm25 --require "time series,monthly" --view details --id r1 --id r3
```

- 续页时原样回传 `next_cursor`，保持快照文件、筛选条件、排序、桶与详情 ID 顺序一致；`next_cursor` 为 `null` 或到达复核预算时停止。
- 抽检：从加严格 `--require` 之前的 Digest 或候选桶挑出被新规则筛除的 ID，交给带当前规则的 `--view details` 核查，记录理由。发现误筛则修订规则并回到 Manifest 重跑。
- 视图上限（按 UTF-8 字节计入包装与换行）：Manifest 最多 8 KiB，Digest 每页最多 20 条且 16 KiB，Details 每页最多 8 条且 24 KiB。
- 长摘要分段返回 `abstract_start`、`abstract_end` 与 `abstract_length`，通过 Details 游标续读直至 `abstract_end == abstract_length`；留意 `truncated_fields` 中被截短的题录字段。

**完成标准**：每轮保存确切参数、Manifest 路径与调整理由；所有应审 ID（含抽检 ID）均已落盘对应的 `details-*.json`。接着按 [review.md](review.md) 完成证据判读与交付核验。
