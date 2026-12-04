# 判读与交付

## 批次交接

按研究问题解释“核心”和“辅助”证据。示例采用下列对应关系。

| decision | tier | 判定 |
| --- | --- | --- |
| `include` | `1` | 直接回答研究问题，题名或摘要支持核心纳入条件 |
| `include` | `2` | 符合约定的辅助标准，例如采样方法、背景或关联数据 |
| `exclude` | `3` | 证据支持明确的排除条件 |
| `pending` | `null` | 有可能相关，现有证据不足以分级 |

`reason_code` 使用本轮约定的稳定短码。`evidence_quote` 保留原文大小写、标点和字词，取自同一条记录的题名或单个摘要片段。没有可引用证据的待核查项使用 `null`。对已见的疑点可给出引句并保持待核查。排序分、分桶及摘要缺失状态用于排定复核顺序。

每批保存一个 UTF-8 JSON 文件。将文件示例中的快照身份替换为 CLI 返回的 `snapshot_id` 和 `content_version`。`details` 放入本批次实际使用的详情页路径，相对于批次文件位置。长摘要有多页时，可用多个路径指向原始页。

```json
{
  "snapshot_id": "SNAPSHOT_ID",
  "content_version": "CONTENT_VERSION",
  "details": ["details-1.json"],
  "decisions": [
    {
      "rec_id": "r1",
      "decision": "include",
      "tier": 1,
      "reason_code": "repeated_field_sampling",
      "evidence_quote": "monthly for three years"
    },
    {
      "rec_id": "r4",
      "decision": "pending",
      "tier": null,
      "reason_code": "missing_abstract",
      "evidence_quote": null
    }
  ]
}
```

## 汇总与审计

把本轮范围保存为 `session.json`。`manifest` 指向同一最终快照和规则下的 Manifest，路径相对于 `session.json`。`source_window` 记录来源、编译查询、候选上限、抓取序和关键来源条件。用 `--explain` 或本地程序从快照投影所需的 `plan` 和 `queries` 字段，整份候选文件留在本地。如果旧结果缺少来源窗口字段，保留已知字段并将未知值标为 `null`。

```json
{
  "question": "哪些研究对河口纤毛虫做了重复野外采样？",
  "criteria": {
    "include": ["重复野外采样", "直接支持的数据或方法"],
    "exclude": ["单次采样"]
  },
  "snapshot": "enriched.json",
  "manifest": "final.json",
  "source_window": {
    "sources": ["crossref"],
    "queries": ["estuary ciliate", "estuarine ciliates"],
    "limit": 100,
    "fetch_sort": "relevance"
  },
  "rule_iterations": [
    {"args": [], "manifest": "broad.json", "reason": "检查候选范围"},
    {"args": ["--local-type", "article", "--sort", "bm25", "--require", "time series,monthly"], "manifest": "final.json", "reason": "按文献类型和重复采样术语初筛"}
  ],
  "enrichment": [
    {"source": "candidates.json", "target": "enriched.json", "ids": ["r4"], "budget": 1}
  ],
  "review_ids": ["r1", "r3", "r4"],
  "audit_samples": ["r3"],
  "audit_sample_reasons": {"r3": "只出现在添加 require 前的 Digest 中"}
}
```

执行 `merge_reviews.py` 时提供 `session.json`、待创建的输出目录和各批次路径。脚本校验快照身份、应审 ID 和引句。相同结论及引句合并并保留批次来源。同一 ID 的 decision 或 Tier 不一致时保留全部分歧证据，标记 `conflicting_reviews`。应审列表中没有判读结果的 ID 标记 `missing_review`，两者都进入待核查。需要采用裁决结果时，保存原批次和审计，在新一轮记录裁决理由及原批次路径，再用裁决后批次写入新目录。

交付 `tiers.json`、`selected.doi.txt` 和 `audit.json`。脚本选中 Tier 1 和 Tier 2，用户指定其他交付范围时依据已生成的分级清单提取。DOI 小写、去前缀并去重，缺失或截短的 DOI 在审计的 `included_without_doi` 中记录。保留 `session.json`、Manifest、批次与详情页，便于依据 `rec_id` 还原原文和规则。主 Agent 用脚本写入完整产物，再按所需范围读取小段结果或计数。
