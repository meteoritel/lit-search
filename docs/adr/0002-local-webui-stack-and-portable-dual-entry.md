# 0002 采用标准库本地 Web UI 与双入口便携分发

图形界面采用 Python 3.12 标准库 `http.server` 托管零构建离线原生前端，通过系统默认浏览器展示；桌面分发采用 Windows x64 双入口便携 ZIP，同时面向不懂 Python 的人类用户与 AI Agent。

## 背景与权衡

`litsearch` 属于网络 I/O 与礼貌限速受限的检索工具，同时必须延续运行时零第三方依赖以及稳定向后兼容的 CLI / Python 契约。

- **继续基于 Python 3.12 演进，不重写为 Go / Rust**：检索耗时主要受远端 API 往返与礼貌等待支配，更换语言无法消除外部网络瓶颈，反而会割裂 `import litsearch` 原生能力并增加迁移与维护成本。
- **标准库 HTTP 服务加原生离线前端（HTML5 / CSS3 / ES Modules）**：不引入 Node.js 构建链与外部 CDN，保持 wheel 零第三方运行时依赖且完全离线可用；相比 `tkinter`，浏览器原生提供文献排版、长摘要展开、DOI 跳转与 HiDPI 体验，前端资产未来也可零改动迁移至嵌入式窗口壳。
- **双入口共享运行时的便携 ZIP**：面向不懂 Python 的人类用户，便携包提供无黑框图形入口 `litsearch-ui.exe`（双击即用，自动打开系统浏览器）；面向 AI Agent 与终端用户，同目录保留控制台入口 `litsearch.exe`。PyInstaller 打包采用双 `Analysis`、双 `EXE(exclude_binaries=True)` 与单个 `COLLECT` 共享同一份 `_internal/` 运行时与前端资源，避免跨 `console` 模式使用 `MERGE` 带来的兼容性隐患。

## 备选方案

- **基于 `tkinter` 构建桌面 GUI**：无需浏览器，但长摘要排版、链接交互、高分屏缩放与现代筛选体验受限。
- **引入 Electron / Tauri / 前端打包链**：安装包体量激增或引入跨语言工具链与构建复杂度，破坏零依赖约束。
- **仅提供 wheel / Python 包安装**：无法满足不懂 Python 的科研用户开箱即用诉求。

## 后果

- `pyproject.toml` 声明 `litsearch` 与 `litsearch-ui` 双脚本入口，运行时第三方依赖保持为空。
- 便携发布验收在不含 Python 的纯净环境与含中文空格路径下，同时对 `litsearch.exe`（Agent 契约）与 `litsearch-ui.exe`（无头闭环探活、页面令牌、bootstrap 与显式退出）执行自动黑盒校验。
- `litsearch-ui` 提供 `--no-browser` 与 `--no-auto-exit` 参数以适配无头测试、远程转发与非桌面环境；无控制台启动失败或端口冲突时将异常写入用户目录日志文件，Windows 下通过标准库 `ctypes.windll.user32.MessageBoxW` 提示，非 Windows 环境输出至 `stderr`。
