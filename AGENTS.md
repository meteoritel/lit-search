# litsearch

多源文献检索本地 Web UI、CLI 与 Python Module，Python 3.12+，运行时仅使用标准库。

- 安装开发依赖与统一验收见 [开发文档](docs/development.md#环境与检查)。本地和 CI 均运行 scripts/check.py。
- 修改检索流程、结果字段或配置时，先读 [Python 契约](docs/python.md) 与 [CLI 规则](docs/usage.md)，同步受影响的测试和文档。
- 源码按领域组织在 src/litsearch 包中，顶层包维持 Python 导入与 CLI 公开契约；SearchClient 负责完整检索，CLI 负责终端与文件输出，ui 子包负责本地回环 HTTP、快照工作台与浏览器下载。
- tests 使用离线 opener 与受控等待；新增网络行为在测试中提供明确响应。
- 版本以源码 __version__ 为准；构建与分发验收由 scripts/check.py 执行。
- 凭据保留在环境变量或受忽略配置中，结果与错误中的请求地址脱敏。
- 正式文档描述当前契约；实施计划完成后归档到 .local/archive 。

## Agent skills

### 文献分级筛选

按研究问题宽召回、从快照继续筛选或交付 Tier 清单时，使用源码仓库内的 [litsearch-workflow](.agents/skills/litsearch-workflow/SKILL.md)。

### Issue tracker

创建、读取或更新 issue/spec 时，使用 `.scratch/<feature-slug>/` 下的本地 Markdown；规则见 [issue tracker 配置](docs/agents/issue-tracker.md)。

### Triage labels

分诊使用默认 triage 状态名；映射见 [triage 标签配置](docs/agents/triage-labels.md)。

### Domain docs

采用 single-context；探索代码库时，按 [领域文档规则](docs/agents/domain.md) 读取当前契约及已有领域文档。
