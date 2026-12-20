# Security Policy

AgentChat orchestrates local coding CLIs (`claude`, `codex`, `agy`) and HTTP LLM endpoints inside your local Git workspace. Security boundaries are enforced at multiple layers:

## Built-in Security Guarantees

1. **Loopback-Only Local Server:**
   - The web UI server binds strictly to `127.0.0.1` (`_ExclusiveServer` with `SO_EXCLUSIVEADDRUSE` on Windows).
   - Host header validation rejects non-localhost origins.
   - All API reads and writes require an `HttpOnly`, `SameSite=Strict` token cookie (`agentchat_next`); all `POST` endpoints additionally require the `X-Agentchat: 1` header to prevent CSRF.
   - Strict `Content-Security-Policy` (`default-src 'self'; frame-ancestors 'none'`).

2. **Git Safety Guards:**
   - A local `.git/hooks/pre-push` guard is automatically installed in managed workspaces to block accidental `git push`.
   - Before editing turns (and when starting workflows on dirty working trees), AgentChat automatically saves a local Git checkpoint under `refs/agentchat/checkpoints/*` so any edit can be restored cleanly.
   - `.agentchat/` runtime directories are added to `.git/info/exclude` so chat logs and tokens are never staged into commits.

3. **Per-Backend Permission Isolation:**
   - Unsafe permission-bypass flags (`--dangerously-skip-permissions`, `--yolo`, `--dangerously-bypass-approvals-and-sandbox`) are explicitly forbidden in `agentchat/backends.py`.
   - **Codex (`codex`):** OS-level sandbox (`workspace-write` / `read-only`, `network_access=false`, `approval_policy=never`).
   - **Claude Code (`claude`):** `--permission-mode dontAsk` with workspace-scoped edits (`Edit(./**)`, `Write(./**)`) and explicit dangerous-command denylist (`git push`, `git remote`, `git config`, `git reset --hard`, `git clean`, `rm -rf`, `curl`, `wget`).
   - **Antigravity (`agy`):** `--sandbox` with dynamically generated tool profiles (`READ_TOOLS` in read-only mode, `EDIT_TOOLS` in edit mode).
   - **HTTP API / Ollama (`api`):** Pure conversation mode (no local file or shell access); API keys are read only from environment variables (`api_key_env`), never stored in session or config files.

4. **No Secret Leakage:**
   - Subscription CLI credentials are never read or copied by AgentChat.
   - Never commit `~/.agentchat/`, `history.sqlite`, `token`, or `.agentchat/` directories to public repositories.

## Reporting a Vulnerability

If you discover a security vulnerability, please **do not** open a public issue. Instead, report it privately via GitHub Security Advisories or contact the repository maintainers directly with reproduction steps.
