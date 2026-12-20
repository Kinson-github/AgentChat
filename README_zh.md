# AgentChat

**本地优先的多 Agent 编程群聊与客观证据驱动协作工作台（支持 Claude Code、Codex、Antigravity 与 Ollama）。**

[![CI](https://github.com/Kinson-github/AgentChat/actions/workflows/ci.yml/badge.svg)](https://github.com/Kinson-github/AgentChat/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](https://www.python.org/)
[![零核心依赖](https://img.shields.io/badge/%E6%A0%B8%E5%BF%83%E4%BE%9D%E8%B5%96-%E9%9B%B6%E7%AC%AC%E4%B8%89%E6%96%B9%E4%BE%9D%E8%B5%96-10B981.svg)](pyproject.toml)

**AgentChat** 是一个开源、本地优先（Local-First）的桌面与命令行多模型协作工作台，让 **Claude Code (`claude`)**、**OpenAI Codex (`codex`)**、**Google Antigravity (`agy`)** 以及任意 **OpenAI 兼容 API / 本地 Ollama 模型** 在同一个 Git 仓库中像工程团队一样群聊协作；由 Harness 独立采集 **Git Diff、提交记录与测试结果** 作为客观证据，并在每次修改前自动保存本地安全快照。

> [English README](README.md) · [使用说明](使用说明.md) · [安全模型 (SECURITY.md)](SECURITY.md) · [路线图 (ROADMAP.md)](ROADMAP.md)

---

## 为什么选择 AgentChat？

| 维度 | 单个编码 CLI | 云端多 Agent 框架 | **AgentChat** |
| :--- | :--- | :--- | :--- |
| 多厂商协同（Claude + Codex + Gemini + Ollama） | 单厂商 | 通常仅支持 API Key | **同时混用订阅制 CLI 与 BYOK / 本地 Ollama** |
| 改动可信度 | 人工核查 | 依赖模型自述 | **Harness 独立采集 Git Diff、提交与测试证据卡片** |
| 独立盲审流程 | 无 | 少见 | **支持「策划 → 执行 → 独立盲审」自动打回循环** |
| 安全与回滚 | 手动操作 | 参差不齐 | **修改前自动 Git Checkpoint 快照 + 本地 `pre-push` 防误推** |
| 运行依赖与隐私 | 轻 | 重 Docker / 云端托管 | **纯 Python 3.11+ 标准库（零核心依赖），仅绑定 `127.0.0.1`** |

---

## 30 秒快速上手

```bash
git clone https://github.com/Kinson-github/AgentChat.git
cd AgentChat

# 仅核心（零第三方依赖，默认在浏览器中打开）
pip install -e .

# 推荐：附带原生桌面窗口（pywebview）
pip install -e ".[desktop]"

# 自动检测 Python、Git 与本机已安装的编码 CLI
agentchat doctor

# 启动桌面界面（默认监听 127.0.0.1:8765，数据目录 ~/.agentchat）
agentchat ui
```

常用参数：
- `agentchat ui --port 8786`：自定义本机端口
- `agentchat ui --home ~/.agentchat-work`：自定义数据目录（或设置 `AGENTCHAT_HOME`）
- `agentchat ui --browser`：改在系统默认浏览器标签页中打开
- `agentchat ui --no-browser`：仅启动本机服务，不打开窗口

---

## 常见问题（FAQ）

- **可以同时让 Claude Code 和 Codex 改同一个 Git 项目吗？**
  可以。AgentChat 按序调度各成员在同一个工作区发言与干活，共享对话上下文和客观 Git/测试证据，同时隔离各自 CLI 的会话 ID 与登录态。
- **没装全三个 CLI 或没有付费订阅能用吗？**
  可以。启动时会自动探测本机已装 CLI 并只启用可用成员；即使一个 CLI 都没装，也可以直接使用内置的 **API / Ollama (BYOK)** 后端接入本地 Ollama 或任意 OpenAI 兼容 API。
- **如何防止 AI 改坏代码或误 push 到 GitHub？**
  系统会自动在工作区安装 `pre-push` 拦截钩子、严禁 `--yolo` 等绕过权限参数，并在编辑或脏工作区启动前自动打本地 Git Checkpoint 快照，随时一键回滚。

---

## 开发与测试

```bash
python -m unittest discover -s tests -v
node --check agentchat/web/app.js
node --check agentchat/web/library.js
```

## 开源协议

[MIT](LICENSE)
