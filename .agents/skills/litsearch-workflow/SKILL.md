---
name: litsearch-workflow
description: 使用 litsearch 宽召回和分级筛选文献，或从已有候选快照继续筛选。适用于需要按证据判读、产出 Tier 清单、选中 DOI 和审计记录的专题检索。
---

# 用 litsearch 分级筛选文献

先记录研究问题、纳入与排除标准、核心与辅助证据的区别，以及检索窗口和复核预算。将概念拆成英文同义词组。下面以河口纤毛虫的重复野外采样研究为例。命令从本轮输出目录运行，`litsearch` 也可替换为 `python "仓库绝对路径/src/litsearch.py"`。将要用于审计和判读的视图 stdout 分别保存为 UTF-8 JSON，例如 `final.json` 和 `details-1.json`。

## 1. 预检并保存宽召回候选

手头已有候选快照或 schema v1 结果时，从第 2 步开始。需要抓取时，先预检，再按预检确认的参数保存快照。

```shell
litsearch --concept "estuary,estuarine" --concept "ciliate,ciliates" --source crossref --limit 100 --explain
litsearch --concept "estuary,estuarine" --concept "ciliate,ciliates" --source crossref --limit 100 --save-snapshot candidates.json
```

核对 `compiled_queries`、`sources[].query_count`、`sources[].filter_execution`、`plan.limit` 和 `diagnostics`。按来源确认语义与必需条件，处理凭据或不支持的条件后再抓取。为可能相关的研究保留候选窗口。保存成功后只将路径传给下一步，由 CLI 读取候选文件。主 Agent 每次只读取一页视图。

## 2. 用 Manifest 剪枝并检查缺摘要队列

```shell
litsearch --from-json candidates.json --view manifest
litsearch --from-json candidates.json --local-type article --sort bm25 --view manifest
litsearch --from-json candidates.json --local-type article --sort bm25 --view digest --bucket B --page-size 10
```

先查看 `coverage`、`windows.stop_reasons`、`counts`、`facets` 和 `require`。用分面识别已确认的类型或期刊噪声，再调整离线条件。`require.per_group` 使用 `require.denominator`，对应通过分面及排除规则的集合。每轮保存确切参数、Manifest 路径、差异和理由。候选为零时回查抓取窗口，严格规则筛空时先找最窄的条件，并检查 `require.abstract_missing_failed_require`。旧结果的 `coverage` 给出已发生的过滤与截断，缺逐查询证据时用显式概念配合 BM25，或用 citations、year、relevance 排序。

施加严格 require 前，检查 B 桶中感兴趣且 `enrichment_eligible` 为 `true` 的 ID。A/B/C 提供复核优先级，Tier 由证据判读决定。需要向 Europe PMC 补齐时，在预算内显式选择 ID，沿用队列的概念、分面和排除词。将示例 ID 替换为本轮所选 ID。

```shell
litsearch --from-json candidates.json --local-type article --enrich-snapshot enriched.json --id r4 --enrich-budget 1
litsearch --from-json enriched.json --local-type article --sort bm25 --view digest --bucket B --page-size 10
```

有缓存时可用 `--enrich-budget 0` 填充。当前无可补记录、预算用尽或状态为 `not_found` 时，按现有证据复核，证据不足则待核查。补齐成功后改用派生快照。离线任务使用现有摘要继续执行。遇到网络错误时可用原输入继续复核或重试。

## 3. 翻页选样并按 ID 获取证据

以下以 `enriched.json` 为当前输入。跳过补齐时继续使用 `candidates.json`。

```shell
litsearch --from-json enriched.json --local-type article --sort bm25 --require "time series,monthly" --view manifest
litsearch --from-json enriched.json --local-type article --sort bm25 --require "time series,monthly" --view digest --page-size 10
litsearch --from-json enriched.json --local-type article --sort bm25 --require "time series,monthly" --view digest --page-size 10 --cursor "NEXT_CURSOR"
litsearch --from-json enriched.json --local-type article --sort bm25 --require "time series,monthly" --view details --id r1 --id r3
```

使用 `next_cursor` 的原值续页，保持快照文件、筛选条件、排序、桶和详情 ID 顺序一致。游标为 `null` 或达到约定的复核预算时停止。保存选中的复核 ID 和未覆盖范围。抽检时从上一轮 Digest 或候选桶选取当前规则筛出的 ID，将其交给带当前规则的 Details，记录当时的规则和抽检理由。若发现误筛，修订规则后从 Manifest 重新开始。缺少当前来源窗口以外的候选时回到预检。

Manifest 最多 8 KiB，Digest 每页最多 20 条、16 KiB，Details 每页最多 8 条、24 KiB。摘要分段时通过 Details 的游标按 `abstract_start` 和 `abstract_end` 续读，遇到 `abstract_end == abstract_length` 表示该摘要读完。`truncated_fields` 标出被截短的题录字段。存下供复核的详情页文件。

## 4. 分批判读并汇总

每个复核批次接受研究问题、统一的标准、同一快照版本和所分配的限量详情页。可逐批判读，也可在允许委派时交给不同 Agent 独立判读。每条回传 `rec_id`、`decision`、`tier`、`reason_code` 和 `evidence_quote`，引句使用所见题名或摘要原文。证据不足时写入 `pending`。批次交接、Tier 含义和交付文件见 [判读与交付](references/review.md)。

从保存的 Digest 和抽检记录建立应审 ID 列表，按 `rec_id` 合并结果。核查重复结论、冲突、漏审和待核查项。复核预算允许时补齐漏审并重审冲突，保留原有证据和审阅记录。最终交付分级清单、选中 DOI 和审计记录。专题预设修订交由审阅者确认。

```shell
python "Skill绝对路径/scripts/merge_reviews.py" session.json delivery batch-1.json batch-2.json
```

实现的视图参数及错误语义见 [CLI 规则](../../../docs/usage.md#保存候选与离线筛选)。从仓库根目录运行 `python .agents/skills/litsearch-workflow/scripts/check_example.py`，可用固定 Crossref 和 Europe PMC 响应复现整个流程。
