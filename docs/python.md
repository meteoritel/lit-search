# Python 接口与 JSON 契约

## 完整检索

公共入口为 `SearchClient.search(QueryPlan) -> SearchResult`。调用方显式传入 Config；客户端负责校验、编译查询、抓取、合并、按需补摘要、主题过滤、排序、截断和报告构建。检索过程通过返回值和领域异常交付，不打印日志或写结果文件。

```python
from litsearch import Config, QueryPlan, SearchClient

client = SearchClient(Config(api_keys={"openalex": "your-key"}))
result = client.search(QueryPlan(
    queries=["marine protist grazing"],
    sources=["openalex"],
    year="2022-2026",
    require=[["marine", "coastal"]],
    limit=100,
    max_results=30,
    merge_policy="doi",
))

for record in result.records:
    print(record.doi, record.title)
for diagnostic in result.report.diagnostics:
    print(diagnostic.code, diagnostic.message)

payload = result.to_dict()
```

`result.count` 为当前 `records` 长度，`result.version` 为源码版本；两者为只读属性，与 `to_dict()` 对应字段一致。构造 `SearchClient` 时完整校验 `Config` 结构（`api_keys`、`mailto`、`output_dir`、`default_sources`、`presets`、`ui_port`），不合法抛出 `ConfigError`；`search()` 按实际 `sources` 检查必需凭据。`QueryPlan.sources` 为必传参数（Python 直接调用不自动读取 `Config.default_sources`）。Crossref、Europe PMC 可使用空 `Config()`，OpenAlex `search` 需要 key；`explain` 可离线调用。

`queries`、`sources`、`exclude` 是字符串数组；`require` 是 OR 词组数组，外层按 AND 组合。数量必须为整数，`oa_only` / `strict_filters` 为布尔值。直接 Python 调用和 CLI 共用检索意图校验。

`concepts` 为同义词组数组，用于查询编译与可选主题排序，保留缺少部分概念证据的候选；`require` 用于硬过滤。至少提供一个非空 `queries` 或 `concepts`（只有概念组时显式传入 `queries=[]`）。来源编译与字段过滤规则见 [CLI 文档](usage.md#概念查询与主题排序)。

需要配置文件发现时显式调用 `load_config(Path(...))`。离线预检可调用 `client.explain(plan)`，返回独立副本，其中 `compiled_queries` 给出逐来源查询、`sources[]` 包含各源 `query_count` 与 `filter_execution`。`explain` 保留全部诊断供检查，严格模式下 `strict_filters` 的拒绝在 `search()` 联网前执行。

## 并发、取消与配置

`SearchClient(config, http=None, *, retry=None, cancel_event=None, on_progress=None)` 支持传入 `threading.Event` 和接收 `SearchProgress` 的回调。`capture` 与 `search` 按来源并发，源内查询及分页顺序执行。注入的 opener 和回调可能由不同来源线程同时调用。记录、执行统计与诊断按 `QueryPlan.sources` 声明顺序汇总。来源失败会设置共享事件并中止其他来源，抛出原始 `NetworkError`。

```python
from threading import Event
from litsearch import Config, QueryPlan, SearchClient, SearchProgress

stop = Event()

def progress(update: SearchProgress) -> None:
    print(update.stage, update.source, update.query_index, update.query_count, update.fetched_count)

client = SearchClient(Config(), cancel_event=stop, on_progress=progress)
snapshot = client.capture(QueryPlan(["marine bacteria"], ["crossref", "europepmc"]))
```

`fetch` 的查询序号从 1 开始，`fetched_count` 为当前来源累计抓取量。`merge` 的计数为全部来源合计。外部线程调用 `stop.set()` 可打断默认礼貌等待与重试退避，调用方接收 `SearchCancelled`。正在传输的请求会等到返回或触发 `Http.timeout`。每次独立任务使用新的事件。

`load_config(cwd, env=None, *, port=None)` 按[配置优先级](usage.md#本地文献工作台)解析 `Config.ui_port`。`origins["ui.port"]` 标记显式来源，未指定时使用 18421。`litsearch.config.save_user_config` 只更新传入的用户设置。`openalex_key=None` 或留空保留原值，`clear_key=True` 显式清除。邮箱传空串移除用户级有效值。保存时会重排 TOML 并移除注释。

## 快照与离线筛选

`SearchClient.capture(QueryPlan) -> Snapshot` 使用与 `search()` 相同的计划校验、来源能力检查、查询窗口和身份合并。它返回补摘要、主题过滤、排序和展示截断之前的合并候选。调用方可用 `snapshot.to_dict()` 序列化。

```python
import json
from pathlib import Path

from litsearch import ScreeningRules, Snapshot

snapshot = Snapshot.from_dict(json.loads(Path("candidates.json").read_text(encoding="utf-8")))
result = snapshot.screen(ScreeningRules(
    require=[["title:protist", "abstract:ciliate"]],
    work_types=["article"],
    sort="bm25",
))
manifest = result.manifest()
page = result.digest(page_size=10)
if page["records"]:
    detail_page = result.details([page["records"][0]["rec_id"]])
if page["next_cursor"]:
    second_page = result.digest(page_size=10, cursor=page["next_cursor"])
```

- `Snapshot.from_dict` 接收快照格式 `snapshot_schema_version: 1` 和检索结果 `schema_version: 1`，结构或版本错误抛 `UsageError`。快照的 `snapshot_id` 标识集合，`content_version` 校验所保存的内容，`parent_snapshot_id` 表示派生来源。
- `snapshot.records` 提供完整候选，每项是含 `rec_id` 和 `record` 的 `Candidate`。同一 `Record` 可对应不同候选 ID。修改候选后调用 `snapshot.screen()` 重新筛选，从第一页开始读取。
- `ScreeningRules` 接收 `require`、`exclude`、`concepts`、`sort`、`max_results`、`work_types`、`journals` 和 `ancillary`。类型与期刊分面中，`@unknown` 选择缺失值，`@Unknown` 匹配同名元数据。默认使用保存的概念组，显式 `concepts=[]` 清空它们。排序回退到 require，其次从快照的原始检索词提取。旧结果支持保存的或显式指定的概念组，来源查询仅用于追溯。
- `ScreeningRules` 和 `QueryPlan` 均接受 `local_text`、`has_abstract`、`only_a`，分别用于题录与摘要子串查找、摘要筛选和 A 桶筛选。这些条件与本地分面一起在主题过滤和排序前生效。`capture` 保留完整候选。
- `result.report()` 按当前筛选结果构建 `Report`。`result.review(record)` 返回复核桶、原因列表和摘要状态。
- `result.records` 提供当前排序及展示截断后的候选，`result.count` 给出其数量。`result.details(ids)` 可访问完整快照的指定 ID；对通过筛选的记录，展示截断前计算的排序分同样可用。也可直接调用 `snapshot.details(ids, rules=...)`。
- `result.digest(bucket="B")` 读取通过分面和排除规则的 B 桶，A 和 C 桶采用相同入口。分页参数沿用普通 Digest，续页绑定桶。桶内排序基于通过分面和排除规则的整个集合，应用于 `require` 和 `max_results` 之前。
- 三种视图返回可直接序列化的字典，`rules_version` 标识生效的筛选规则。Digest 与详情返回 `records` 及 `next_cursor`，续页绑定快照内容与当前规则。详情还绑定 ID 顺序。CLI 使用 `json.dumps(view, ensure_ascii=False, separators=(",", ":")) + "\n"` 输出以满足字节上限。摘要偏移为 Python 字符串索引，`matched_groups` 为从 1 开始的排序词组编号，最多显示前 64 项，`matched_group_count` 给出完整命中数。有效主题组缺失时，`concept_coverage` 为 `null`。[上限与统计口径](usage.md#保存候选与离线筛选)

## 摘要补齐

`QueryPlan.enrich_abstracts` 为非负整数，默认 `0`。启用后在身份合并之后、`require`/`exclude` 之前，对缺少摘要且有 DOI 的候选向 Europe PMC core 补空摘要（仅接受同 DOI、只填空值、`abstract_source` 设为 `europepmc`，不增加检索投票）。

- **预算与缓存**：`enrich_abstracts` 限制每次 `search()` 中**未缓存的新 DOI** 数量，按合并后候选顺序每批最多请求 10 个 DOI。同 `SearchClient` 实例自动复用正负缓存；缓存读取、分页与 HTTP 重试均不占预算。失败批次抛出 `NetworkError` 且不写入缓存。
- **统计口径（`enrichment`）**：
  - `requested`：本次实际执行查询的新 DOI 数（每批按所含 DOI 计数）。
  - `cache_hits`：读取同客户端已有缓存的候选数（本次刚预取的同 DOI 后续候选也计入）。
  - `filled`：成功填入摘要的候选数。
  - `not_found`：已查询或命中负缓存后仍无摘要的候选数。
  - `budget_skipped`：因预算耗尽而跳过的候选数。
  - 已有摘要或无 DOI 的记录不进入上述计数；预算为 `0` 时跳过该阶段。

`SearchClient.enrich_snapshot(snapshot, rec_ids, *, budget=None, rules=None, only_bucket_b=True) -> Snapshot` 为所选的缺摘要 B 桶候选查询 Europe PMC。`rec_ids` 按列表顺序消费新 DOI 预算，默认上限为 ID 数。`budget=0` 可用已有缓存填充候选。同一 DOI 的多个候选共享查询结果，只有选中的空摘要会填入。`rules` 采用与 `snapshot.screen()` 相同的主题组、分面及排除规则。`require` 用于主题组回退。通过 `derived.screen(rules)` 基于新摘要重跑过滤。

设置 `only_bucket_b=False` 可对任意缺摘要且有 DOI 的选中候选补齐。`derived.enrichment` 提供当次调用统计，正负缓存随快照序列化。\n\n派生快照以新的 `snapshot_id` 与 `content_version` 交付，`parent_snapshot_id` 指向输入快照。序列化的可选 `abstract_cache` 保存规范化 DOI 到摘要文本或 `null` 的映射。缓存键缺失表示该 DOI 尚未查询。后续调用从派生快照继承这些结果。网络失败抛出 `NetworkError`，输入快照可用于重试。输入来自旧结果时，`legacy_coverage` 继续保留其覆盖范围。

## Transport 与测试

HTTP 是内部 Seam；默认使用 urllib，opener 和重试策略支持替换。下面的完整示例只处理内存响应：

```python
import io
import json
from litsearch import Config, Http, QueryPlan, SearchClient

body = json.dumps({"message": {"total-results": 1, "items": [
    {"DOI": "10.1000/example", "title": ["Example paper"], "type": "journal-article"}
]}}).encode()
http = Http(opener=lambda request, timeout: io.BytesIO(body), polite=0)
result = SearchClient(Config(), http).search(
    QueryPlan(queries=["example"], sources=["crossref"], limit=1)
)
assert result.records[0].doi == "10.1000/example"
```

生产 HTTP 在同一来源的实际请求之间等待，包括分页与重试。429/指定 5xx 与传输层故障使用退避；Retry-After 可延长等待。请求超时由 Http.timeout 配置。网络错误中的请求凭据会脱敏。

## JSON 结果

`result.to_dict()` 返回可直接序列化的结构。CLI `--stdout` 和 `.json` 文件使用相同契约：

| 字段 | 含义 |
|---|---|
| schema_version | 结果格式版本，当前为 1 |
| version | 程序版本 |
| generated | 结果生成日期 |
| queries | 逐来源/查询的执行信息 |
| filters | 规范化后的请求条件 |
| merge_stats | 进入合并、按 DOI/来源身份/标题合并和保留统计 |
| enrichment | 摘要补齐的 requested、cache_hits、filled、not_found、budget_skipped |
| filter_stats | 标题/摘要主题过滤阶段统计 |
| truncated | 最终结果上限剔除的数量 |
| count / results | 最终记录数量及内容 |
| diagnostics | 结构化诊断 |

逐查询执行信息保留 `label` / `total_count`，并提供独立机器字段：

- source、query：来源与实际执行的手工或概念编译查询。
- remote_total：来源当次报告的原始命中量，采用该来源的匹配语义；后续合并、过滤与截断各自统计，索引更新可改变命中量。
- fetched_count：网络响应实际包含的候选量。
- mapped_count：成功映射到 Record 的候选量。
- returned_count：来源本地过滤与候选限制后交给合并流程的数量。
- stop_reason：limit、scan_budget 或 exhausted，分别表示候选上限、本地过滤扫描预算、远端分页结束。
- filter_execution：请求条件在该来源的执行方式，包括 remote、local、unsupported、overridden。

Crossref 和 Europe PMC 在每页映射后按最低被引数、语言的顺序筛选，保留远端顺序中的前 `limit` 条合格候选。遇到末页时记为 `exhausted`。仍有后续页时，候选已足量记为 `limit`，启用本地筛选且扫描满 `3 × limit` 条仍不足时记为 `scan_budget`。读取量、映射量和筛除诊断覆盖实际收到的完整页面。通过筛选但超出候选上限的记录不计入筛除量。

`merge_stats.total_in` 是进入合并的候选量，与远端收到的 fetched_count 分别统计。主题过滤与 max_results 发生在这些逐查询统计之后。

诊断包含 `code`、`message`、`source`、`query`、`field`（不适用的定位值为 `null`；`filter_override` 的 `field` 标明被覆盖的结构化字段名）。`code` 当前包括 `unsupported_filter`、`filter_override`、`provider_warning`、`fetch_window_limited`、`empty_results`、`results_truncated`、`missing_doi`、`abstract_not_found`、`enrichment_budget_limited`。程序应按 `code` 分支，`message` 仅用于展示。

fetch_window_limited 区分 limit 候选窗口与 scan_budget 扫描预算，展示扫描、映射、保留量及来源本地条件。empty_results 在最终为空时说明远端无命中、映射无有效记录、来源本地条件筛空或 require/exclude 主题过滤筛空；逐查询原因可并存。filter_stats 始终只统计合并后的主题过滤。

## 记录与溯源

缺失标量为 None/JSON null，缺失集合为空集合；citation_count 为 0、is_open_access 为 False 都是有效值。

Crossref 日期按 published、issued 优先级选取有年份的分支。空日期保留记录，显式 null 日期元素产生带 DOI 或记录位置及 field 的 provider_warning；缺失日期为 null。年或年月部分日期补 1，内部空位保留 year、publication_date 为 null。错误的日期结构仍抛 NetworkError。

Crossref 保留有 DOI 的空标题记录，并将缺失标题的映射候选按来源/查询聚合为 field=`title` 的 provider_warning；该计数发生在来源本地筛选之前。无标题且无 DOI 的记录不进入映射结果，错误标题结构仍抛 NetworkError。来源类型保留，数据质量警告不触发 strict_filters 的预检拒绝。

Crossref 和 Europe PMC 的标题、摘要，以及补齐摘要，共用 HTML/JATS 纯文本处理：实体预解码一层，再解析已知标签；段落转为空白，上下标保留文字，保留 Unicode 与科学比较符。更深层编码保留为文本，避免无界解码。OpenAlex 使用原始标题与倒排摘要重建。

记录包含 doi、title、year、authors、venue、abstract、citation_count、source、sources、source_id 等字段。来源与溯源字段如下：

| 字段 | 契约 |
|---|---|
| source_ids | 来源到身份列表的映射，跨源合并后保留全部身份 |
| doi_aliases | 保留的 DOI 身份，包括标题合并时的不同 DOI |
| raw_work_types | 来源到原始类型列表的映射 |
| work_type | Crossref journal-article/posted-content 映射为 article/preprint；Europe PMC PPR 来源映射 preprint，Review/Journal Article 映射 review/article；OpenAlex 保留来源值 |
| landing_page_url | 文献访问页面地址 |
| pdf_url | 来源明确标识的 PDF 地址；获取权限由来源决定 |
| oa_url | OpenAlex 提供的开放阅读地址，可能是页面或 PDF |
| merge_reasons | doi、source_id、title 等实际合并依据 |
| related_dois | 保守策略下同标题候选的其他 DOI，供人工判断关联 |
| abstract_source | 当前摘要来自的来源；缺失或来源未知时为 null |
| retrieval_hits | 命中列表，每项为 source、query、rank、score。rank 为从 1 开始的跨页远端原始名次，映射和来源本地筛选保留原始名次间隔。score 为来源原始相关分或 null |
| ranking_score | rrf/bm25/hybrid 的最终排序分；citations/year/relevance 为 null |
| ranking_evidence | rrf/bm25/hybrid 的 matched_groups、rrf、bm25、concept_coverage、abstract_missing、record_flags；citations/year/relevance 为空映射 |

合并记录时，对相同 `(source, query)` 保留最佳 rank，独立查询分别计票。`relevance_score` 保存合并记录中的最大原始相关分，供 relevance 排序使用；跨来源与查询的融合使用名次。排序公式见 [CLI 文档](usage.md#概念查询与主题排序)。

`ranking_evidence.rrf/bm25` 为原始分项，`ranking_score` 为所选排序经覆盖比例与 ancillary 处理后的最终分数；覆盖比例只作用于 bm25/hybrid，ancillary 因子为 0.5。标题关联统一使用 NFKC/casefold 后仅保留字母数字的身份规则，见[去重与来源差异](usage.md#去重与来源差异)。

`open_access_pdf` 是兼容字段；调用方可使用 pdf_url、oa_url 和 is_open_access 分别处理文件地址、开放阅读入口与访问状态。

CSV 为记录导出，普通集合字段采用分号文本，映射字段及 retrieval_hits 使用 JSON 字符串。CSV 记录分隔符为 CRLF，CLI stdout 与文件内容一致；需要完整执行诊断时使用 JSON 或 Python 返回值。

## 异常

UsageError、ConfigError、NetworkError、SearchCancelled、OutputError 均继承 LitsearchError。OutputError.written 保存已经提交的文件路径；SearchClient.search 只执行检索，不产生输出文件错误。

库调用保持异常供调用方处理；CLI 将异常映射为[退出码](usage.md#输出与错误)。任一来源网络失败时整体抛出 NetworkError。

## 外部来源契约

来源映射与分页参照以下官方文档，核对日期为 2026-11-09：

- [Crossref REST 文档](https://github.com/CrossRef/rest-api-doc)：cursor / next-cursor、每页 rows 与分页结束规则。
- [OpenAlex Work](https://github.com/ourresearch/openalex-docs/blob/main/api-entities/works/work-object/README.md)：open_access、best_oa_location。
- [OpenAlex Location](https://github.com/ourresearch/openalex-docs/blob/main/api-entities/works/work-object/location-object.md)：landing_page_url 与 pdf_url。
- [Europe PMC REST](https://dev.europepmc.org/RestfulWebService)：core 元数据、cursorMark / nextCursorMark、字段查询；来源内身份由 source 与 id 共同构成。

Crossref `relevance` 抓取的所有分页显式发送 `sort=score&order=desc`。Europe PMC 默认按相关性取数；年份、OA、作者姓名和 ISSN 在远端执行，被引数与语言在本地执行并生成 `provider_warning`；机构、原始 OpenAlex filter、类型筛选和其他 `fetch_sort` 不受支持。严格模式在联网前拒绝这些条件。
