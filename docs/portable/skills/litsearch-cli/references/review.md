# 批次判读与交付契约

## 判读判定与 Tier 定义

按本轮研究问题定义“核心”和“辅助”证据，典型对应关系如下：

| decision | tier | 判定 |
| --- | --- | --- |
| `include` | `1` | 直接回答研究问题，题名或摘要支持核心纳入条件 |
| `include` | `2` | 符合约定的辅助标准（方法、背景或关联数据） |
| `exclude` | `3` | 证据支持明确的排除条件 |
| `pending` | `null` | 可能相关，但现有证据不足以分级 |

- `reason_code` 使用本轮约定的稳定短码。
- `evidence_quote` 保留原文大小写、标点与字词，必须取自同一条记录的题名或单个摘要片段。仅当 `decision` 为 `pending` 且无可引用证据时允许为 `null`。
- 分桶、排序分与缺摘要状态只用于排定复核顺序，不直接替代判读结论。

## 批次文件格式

每批保存为 UTF-8 JSON，将 `snapshot_id` 与 `content_version` 替换为 CLI 返回的真实值；`details` 列出本批次实际使用的详情页路径（相对批次文件）：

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

## 汇总与核验（便携环境）

便携包不含 Python 与源码仓库中的 `merge_reviews.py`（该脚本仅在拥有完整源码仓库与 Python 环境时可用）。在纯便携环境下完成全部批次后，直接对照保存的 `final.json`、`details-*.json` 与最终快照核验并输出交付文件：

1. **版本一致性**：核对每批的 `snapshot_id`、`content_version` 与 `final.json` 一致，每页 `details-*.json` 的 `view` 为 `"details"` 且 `rules_version` 与 `final.json` 一致。
2. **覆盖完整性**：以保存的 Digest 与抽检记录汇总应审 `rec_id` 列表；漏审标记为 `missing_review`、同一 ID 出现不同 `(decision, tier)` 标记为 `conflicting_reviews`，两者均归入 `pending` 并保留分歧证据。
3. **引句核验**：逐条确认非空 `evidence_quote` 是对应 `details-*.json` 中该 `rec_id` 的 `title` 或 `abstract` 精确子串。
4. **交付产物**：
   - `tiers.json`：按 `"1"`、`"2"`、`"3"`、`"pending"` 分组的判读记录（含 `rec_id`、题录、`doi`、`decision`、`tier`、`reason_code` 与证据来源）。
   - `selected.doi.txt`：从最终快照按 `rec_id` 提取 `include`（Tier 1 与 Tier 2）记录的规范化裸 DOI（小写、去前缀、去重，每行一条）；无 DOI 的纳入记录单独记入审计。
   - `audit.json`：记录研究问题、纳排标准、`snapshot_id`、`content_version`、`rules_version`、各轮规则与 Manifest 路径、补摘要记录、应审与抽检 ID、`missing_ids`、`conflicting_ids`、`included_without_doi` 以及计数汇总。

需要保留完整审计溯源时，同目录保留各轮快照、Manifest、详情页与批次文件，便于按 `rec_id` 还原原文与规则。
