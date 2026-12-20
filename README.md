# AgentChat

**Local-first multi-agent coding group chat & evidence-driven collaboration studio for Claude Code, Codex, Antigravity, and Ollama.**

[![CI](https://github.com/Kinson-github/AgentChat/actions/workflows/ci.yml/badge.svg)](https://github.com/Kinson-github/AgentChat/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](https://www.python.org/)
[![Core Dependencies: Zero](https://img.shields.io/badge/Core%20Dependencies-Zero%20(stdlib)-10B981.svg)](pyproject.toml)
[![Platform](https://img.shields.io/badge/Platform-Windows%20%7C%20macOS%20%7C%20Linux-6366F1.svg)](#quick-start)

**AgentChat** is an open-source, local-first desktop and CLI studio that lets multiple AI coding agents — **Claude Code (`claude`)**, **OpenAI Codex CLI (`codex`)**, **Google Antigravity (`agy`)**, and any **OpenAI-compatible HTTP API or local Ollama model** — collaborate inside the same Git repository like a real engineering team. Instead of trusting model self-reports, the local harness independently collects **Git diffs, commits, and test outputs** as ground-truth evidence, backed by automatic local Git checkpoints and one-click rollback.

> [中文文档 (README_zh.md)](README_zh.md) · [Security Model](SECURITY.md) · [Roadmap](ROADMAP.md) · [Contributing](CONTRIBUTING.md)

---

## How AgentChat Compares

| Capability | Single Coding CLI | Cloud Multi-Agent Frameworks | **AgentChat** |
| :--- | :--- | :--- | :--- |
| Multi-vendor collaboration (Claude + Codex + Gemini + Ollama) | Single vendor only | Usually API-key only | **Yes — mix subscription CLIs & BYOK/Ollama in one thread** |
| Ground-truth verification | Manual inspection | Relies on LLM text claims | **Harness independently collects Git diff, commits & test results** |
| Two-stage blind code review | No | Rare | **Yes — reviewer inspects goal + diff + tests before reading chat** |
| Rollback & push protection | Manual `git reset` | Varies | **Auto Git checkpoints before edits + local `pre-push` hook** |
| Runtime footprint | CLI only | Heavy Node/Docker/Python stacks | **Zero core dependencies (Python 3.11+ stdlib) + optional `pywebview`** |
| Data privacy | Local | Often cloud-hosted | **100% local (`127.0.0.1` loopback-only, Cookie + CSRF protected)** |

---

## Key Features

- **Natural Multi-Agent Group Chat:** Toggle sticky responder pills (`發给 / Send to`) to chat without typing `@` on every message, or write inline `@gemini ... @gpt ...` to control exact turn order. One-click dispatch buttons appear under unanswered messages.
- **Real-Time SSE Streaming:** Live thinking bubbles, streaming text previews, tool-call feeds, and upcoming speaker queues pushed over Server-Sent Events (`/api/.../stream`).
- **Evidence-Driven Workflows:** Switch between freeform **Group Chat** and structured **Plan → Execute → Review** workflows with configurable rejection loops and independent blind review.
- **Top-Bar Member Controls & Environment Doctor:** One-click read-only vs. workspace-edit toggles, live model/CLI switching, web search toggles, and built-in `agentchat doctor` / UI environment checks that auto-detect installed CLIs.
- **BYOK & Local Models (Zero Extra Deps):** Built-in stdlib SSE client for any OpenAI-compatible endpoint (OpenAI, DeepSeek, OpenRouter, LM Studio, vLLM, Ollama) — API keys are read strictly from environment variables.
- **Built-in Safety Net:** Automatic Git checkpoints (`refs/agentchat/checkpoints/*`) before edits and dirty-workspace starts, local `pre-push` guard, strict per-CLI sandboxing, and zero permission-bypass flags (`--yolo` / `--dangerously-skip-permissions` are explicitly forbidden).

---

## Quick Start

### 1. Install

```bash
git clone https://github.com/Kinson-github/AgentChat.git
cd AgentChat

# Core only (zero third-party dependencies, opens in your default browser)
pip install -e .

# Recommended: include native desktop window (pywebview)
pip install -e ".[desktop]"
```

### 2. Check Your Environment

```bash
agentchat doctor
```

AgentChat automatically detects which coding CLIs are installed on your `PATH` (`claude`, `codex`, `agy`). If none are installed yet, it automatically falls back to an **API / Ollama (BYOK)** member so you can start chatting immediately with local [Ollama](https://ollama.com) or an `OPENAI_API_KEY`.

### 3. Launch

```bash
agentchat ui
```

Common options:
- `agentchat ui --port 8786` — listen on a custom localhost port (default `8765`)
- `agentchat ui --home ~/.agentchat-work` — use a custom data directory (or set `AGENTCHAT_HOME`)
- `agentchat ui --browser` — open in your regular browser tab instead of the native desktop window
- `agentchat ui --no-browser` — start the local server without opening a window

---

## Architecture

```mermaid
flowchart LR
    UI["Desktop / Web UI<br/>(pywebview or Browser)"] -- "REST + SSE (/api/.../stream)" --> Server["Local WebUI Server<br/>(127.0.0.1, Cookie + CSRF)"]
    Server -- "Spawns per-session" --> Harness["Orchestrator (harness.py)<br/>ChatLog · State · Checkpoints"]
    Harness --> Claude["Claude Code CLI<br/>(dontAsk + denylist)"]
    Harness --> Codex["Codex CLI<br/>(OS workspace-write sandbox)"]
    Harness --> Agy["Antigravity CLI<br/>(--sandbox + tool profiles)"]
    Harness --> HTTP["OpenAI-Compatible / Ollama<br/>(stdlib SSE HTTP backend)"]
    Harness --> Git["Git Evidence & Checkpoints<br/>(diff · tests · pre-push guard)"]
```

---

## CLI Usage

AgentChat can also run headless workflows directly from the terminal:

```bash
# Create a tiny demo workspace
python setup_demo.py
cp config.example.toml config.toml

# Inspect effective permissions per configured agent
agentchat check -c config.toml

# Run a Plan -> Execute -> Review workflow
agentchat run -c config.toml "Add slugify(text) to strutil.py with unit tests"

# Check status or print transcript
agentchat status -c config.toml
agentchat log -c config.toml
```

---

## Frequently Asked Questions (FAQ)

### Can I run Claude Code and OpenAI Codex together on the same Git repository?
Yes. AgentChat coordinates both CLIs sequentially in the same workspace, shares the conversation transcript and independent Git/test evidence between turns, and keeps each CLI's own session ID and credentials isolated.

### Do I need all three CLIs or paid API keys to use AgentChat?
No. `agentchat doctor` and the UI auto-detect whichever CLIs (`claude`, `codex`, `agy`) are installed on your machine and only enable those by default. You can also use free local models via **Ollama** or any OpenAI-compatible API key via the built-in `API / Ollama (BYOK)` backend.

### How does AgentChat prevent AI agents from breaking my code or pushing to GitHub?
AgentChat installs a local `.git/hooks/pre-push` guard, forbids unsafe bypass flags (`--yolo`, `--dangerously-skip-permissions`), scopes file edits to the workspace, and automatically creates a Git checkpoint snapshot (`refs/agentchat/checkpoints/*`) before editing turns or dirty-workspace starts so you can roll back in one click. See [SECURITY.md](SECURITY.md).

### Does AgentChat work on Windows, macOS, and Linux?
Yes. Core AgentChat requires only Python 3.11+ and Git, with native folder pickers, browser detection, and optional `pywebview` desktop windows supported across Windows, macOS, and Linux, verified by GitHub Actions CI.

---

## Development & Testing

```bash
# Run full offline unit test suite
python -m unittest discover -s tests -v

# Check frontend JavaScript syntax
node --check agentchat/web/app.js
node --check agentchat/web/library.js
```

## License

[MIT](LICENSE)
