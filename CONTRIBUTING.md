# Contributing to AgentChat

Thank you for your interest in contributing to AgentChat!

## Design Principles

1. **Zero Core Runtime Dependencies:** Core AgentChat (`agentchat` package, CLI harness, HTTP server, and OpenAI-compatible backend) uses only the Python 3.11+ standard library. Optional features like the native desktop window (`pywebview`) belong under `[project.optional-dependencies]`.
2. **Evidence Over Claims:** Agent statements are never trusted blindly — Git diffs, commits, and test outputs are collected independently by the harness.
3. **Safety First:** Never introduce permission-bypass flags (`--yolo`, `--dangerously-skip-permissions`) or weaken local auth/CSP boundaries.

## Local Development Setup

```bash
git clone https://github.com/Kinson-github/AgentChat.git
cd AgentChat
pip install -e ".[desktop]"
python -m agentchat.cli doctor
```

## Running Tests

```bash
# Full Python unit test suite (offline, mocked CLIs + real Git/HTTP tests)
python -m unittest discover -s tests -v

# Frontend JS syntax check
node --check agentchat/web/app.js
node --check agentchat/web/library.js
```

## Submitting Pull Requests

- Keep PRs focused and small.
- Add or update unit tests in `tests/` for backend behavior changes.
- Ensure all unit tests and JS syntax checks pass before opening a PR.
- Update `README.md` / `README_zh.md` if you add user-facing flags or features.
