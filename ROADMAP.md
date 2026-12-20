# AgentChat 开源化与产品演进路线图

> 目标：将 AgentChat 从本地自用工具，打造成开箱即用、跨平台、安全透明、易于二次开发的成熟 GitHub 开源项目。

---

## 阶段一：最小可发布开源版（发布前必做）

### 1. 隐私清理与仓库基础
- [x] 初始化 Git 仓库并配置完善的 `.gitignore`（排除 `.agentchat/`、`__pycache__/`、`*.sqlite`、`token`、`ui.log`、`window-profile/`、`webview-storage/` 等敏感与运行态文件）
- [x] 添加开源协议 `LICENSE`（MIT）
- [x] 清理个人环境硬编码：
  - `ui.py` 默认数据目录统一为 `~/.agentchat`（保留 `AGENTCHAT_HOME` 与 `--home` 覆盖能力）
  - 统一默认端口为 `8765` 并同步文档说明（本机快捷方式显式传入 `--home` 与 `--port 8786`）
  - 移除 `使用说明.md` 中的个人离线备份路径与本地私有快捷方式描述
  - 清理 `config.example.toml` 中本地预览模型名

### 2. 标准 Python 打包与命令行入口
- [x] 新增 `pyproject.toml`：
  - 核心保持零第三方依赖（`pip install -e .` 即可浏览器运行）
  - 原生桌面壳作为可选依赖（`pip install -e ".[desktop]"` 安装 `pywebview`）
- [x] 提供统一 CLI 入口：`agentchat ui`、`agentchat run`、`agentchat doctor`

---

## 阶段二：开箱即用与跨平台体验

### 3. 自动环境探测与首屏引导
- [x] 新增 CLI 自动探测（`claude` / `codex` / `agy` 是否安装及可用），新建群聊默认只启用本机已就绪的成员（无本地 CLI 时自动回退到 BYOK API 成员）
- [x] 在 UI 中新增「环境与 CLI 检测」状态弹窗（`/api/env`），清晰展示各 CLI 状态与一键复制安装指引
- [x] 后端支持通用 API / 本地模型扩展（`http_backend.py` 零依赖 SSE 流式支持 OpenAI-Compatible / DeepSeek / OpenRouter / Ollama BYOK）

### 4. 可选模块化与跨平台兼容
- [x] 将「Claude 历史库」改为可选模块（无 `history.sqlite` 时侧栏自动隐藏）
- [x] 补齐 macOS / Linux 下的文件夹选择（`osascript` / `zenity` / `kdialog`）、浏览器路径与进程管理兼容性
- [x] 界面完善中 / 英文双语切换（i18n）

---

## 阶段三：工程化与开源社区建设

### 5. 前端结构重构与质量保障
- [x] 将 `agentchat/web/index.html`（3,300+ 行单文件）拆分为独立的 `styles.css`、`app.js`、`library.js` 与精简 136 行 `index.html`，保持零运行时外部依赖与双语本地化支持
- [x] 配置 GitHub Actions CI（Windows / macOS / Ubuntu 矩阵跑 `unittest`、`agentchat doctor` 与前端 JS 语法检查）
- [x] 编写 `SECURITY.md`（明确说明 `127.0.0.1` 绑定、Cookie + Header 鉴权、`pre-push` 防误推、Git Checkpoint 安全快照与各 CLI 权限边界）
- [x] 编写 `CONTRIBUTING.md`、Issue / PR 模板
- [x] 打磨英文主 `README.md` + `README_zh.md`（含架构图与 30 秒快速上手）

---

## 阶段四：核心产品力升级

- [ ] **Git Worktree 并行会话：** 将 `evidence.py` 已实现的 worktree 能力接入 UI，打破单项目单会话限制，支持多分支并行协作与合并
- [x] **SSE 实时流式推送：** 将轮询升级为 Server-Sent Events（`GET /api/.../stream` + `EventSource`），实现实时文本预览与工具状态推送
- [ ] **场景预设模板（Presets）：** 内置「代码双盲审」「Bug 联合诊断」「架构方案辩论」等一键预设
- [ ] **GitHub Releases 桌面安装包：** 自动构建 Windows `.exe` / macOS `.dmg` 供非 Python 用户下载即用
