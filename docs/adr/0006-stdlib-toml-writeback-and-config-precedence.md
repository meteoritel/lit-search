# 0006 零依赖规范化 TOML 写回用户级配置与优先级覆盖提示

Web UI 设置项持久化至用户级 `config.toml`，采用纯 Python 标准库按闭合配置 Schema 规范化全量重生成并在 `tomllib` 回读校验通过后原子替换；新增 `[ui]` 配置段并沿用既有配置优先级，当字段被更高优先级来源覆盖时向用户明确提示。

## 背景与权衡

Python 3.12 标准库仅内置只读的 `tomllib`，本项目保持运行时零第三方依赖且不可引入外部 TOML 写库。同时便携 ZIP 用户在升级版本时常会解压到新目录，需要配置跨版本保留。

- **持久化到用户级 `config.toml`**：Web UI 设置弹窗仅管理 OpenAlex API Key、联系邮箱（`mailto`）与 Web UI 端口（`[ui] port`），保存目标固定为用户级 `config.toml`（Windows 为 `%APPDATA%/litsearch/config.toml`，类 Unix 为 `~/.config/litsearch/config.toml`）。这样更换便携包目录不会丢失个人配置，且不改写当前目录的 `.env` 或项目级 `litsearch.toml`。
- **规范化全量重生成加回读验证**：由于本项目 TOML 配置结构完全闭合且经过严格校验（顶层标量、`[api_keys]`、`[ui]` 与 `[presets.*]`），修改配置时先完整解析现有用户级文件，合并更新目标键（完整保留既有的 `[presets.*]`、`default_sources`、`output_dir` 等全部字段），用标准库序列化器生成规范 TOML，写盘前先经 `tomllib.loads` 与配置校验器回读确认无误，再通过同目录临时文件原子替换。文档明确说明界面保存不保留手工排版与注释。
- **端口优先级与覆盖冲突透明化**：Web UI 端口按 `命令行 --port` → `LITSEARCH_UI_PORT` → `LITSEARCH_CONFIG` → 用户级 `config.toml` → 项目级 `litsearch.toml` → 默认 `18421` 解析（`port = 0` 表示系统分配随机空闲端口）。前端初始化接口返回各配置项的当前生效来源且绝不回传明文 API Key；若某项当前被环境变量或 `LITSEARCH_CONFIG` 覆盖，界面展示覆盖警告但仍允许保存至用户级配置；API Key 留空提交表示保持现状不变，另设显式“清除 Key”操作。

## 备选方案

- **基于正则的文本局部修补以保留注释**：面对多行字符串、内联表、缺失段或复杂转义时脆弱且易损坏文件。
- **新增独立 `ui.toml` 配置文件**：避免改写手写 `config.toml`，但会在现有多层配置发现体系之上再叠一层来源，增加用户与 CLI 的理解负担。
- **将设置保存在便携 ZIP 解压目录内**：升级替换新版便携包时容易覆盖或丢失用户凭据。

## 后果

- 配置校验器正式接纳 `[ui]` 表中的 `port` 整数项（合法范围为 `0` 或 `1..65535`，拒绝布尔与越界值），`Config` 数据结构暴露对应解析字段及来源追踪。
- 手工维护带大量注释的用户级 `config.toml` 的高级用户，如不希望界面重排格式，可直接继续编辑文件或使用 `LITSEARCH_CONFIG` / 环境变量覆盖。
