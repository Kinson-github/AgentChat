"""Adapters for the official CLIs in non-interactive mode.

Flags verified against local `--help` (claude 2.1.207, codex-cli 0.128/0.17x) and the official docs:
  claude -p --output-format stream-json --verbose --resume <id> --permission-mode dontAsk
         --tools ... --allowedTools ... --disallowedTools ... --append-system-prompt ... --model ...
  codex exec [resume <id>] --json -c sandbox_mode=... -c approval_policy=never -c web_search=...
         -m <model> [--ephemeral] [--ignore-user-config] -      (prompt read from stdin)
Neither --dangerously-skip-permissions nor --dangerously-bypass-approvals-and-sandbox is ever used.
Credentials are never read by this code: subscription mode simply lets the CLI use its own login;
api_key mode copies the key from the env var you name into the variable the CLI documents.
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from .config import AgentCfg

FORBIDDEN_FLAGS = {"--dangerously-skip-permissions", "--allow-dangerously-skip-permissions",
                   "--dangerously-bypass-approvals-and-sandbox", "--yolo"}


@dataclass
class TurnResult:
    ok: bool
    text: str
    session_id: str | None
    actions: list[dict] = field(default_factory=list)   # tool calls seen in the CLI's own event stream
    meta: dict = field(default_factory=dict)
    error: str | None = None


# ----------------------------------------------------------------------------- rate limits
# Subscription quota (5-hour and weekly windows) is per account, so it is reported per CLI.
# Shape: {"five_hour": {"pct": 9.0, "resets_at": <epoch s>}, "weekly": {...}, "at": <epoch s>}
def _window(pct, resets_at, status=None) -> dict | None:
    if not isinstance(pct, (int, float)):
        return None
    w = {"pct": round(float(pct), 1), "resets_at": resets_at if isinstance(resets_at, (int, float)) else None}
    if status:
        w["status"] = str(status)
    return w


def claude_limits(info: dict) -> dict | None:
    """From a stream-json `rate_limit_event`; utilization there is a 0–1 fraction."""
    if not isinstance(info, dict):
        return None
    out = {}
    wins = info.get("unifiedWindows") or {}
    for src, dst in (("five_hour", "five_hour"), ("seven_day", "weekly")):
        w = wins.get(src)
        if isinstance(w, dict) and isinstance(w.get("utilization"), (int, float)):
            out[dst] = _window(w["utilization"] * 100, w.get("resetsAt"), w.get("status"))
    if "five_hour" not in out and info.get("rateLimitType") == "five_hour" \
            and isinstance(info.get("utilization"), (int, float)):
        out["five_hour"] = _window(info["utilization"] * 100, info.get("resetsAt"), info.get("status"))
    return out or None


def codex_limits(thread_id: str | None, root: Path | None = None) -> dict | None:
    """`codex exec --json` does not stream quota, but Codex's own session log (rollout file) records
    `rate_limits` on every token_count event. Read the newest one for this thread; never auth files."""
    if not thread_id or any(c in thread_id for c in "/\\*?["):
        return None
    import datetime as _dt
    root = root or Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "sessions"
    today = _dt.date.today()
    files = [f for k in (0, -1, 1) for f in
             (root / f"{today + _dt.timedelta(days=k):%Y/%m/%d}").glob(f"rollout-*{thread_id}.jsonl")]
    if not files:
        return None
    try:
        with open(max(files, key=lambda f: f.stat().st_mtime), "rb") as fh:
            fh.seek(0, 2)
            fh.seek(max(0, fh.tell() - 512 * 1024))
            lines = fh.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        if '"rate_limits"' not in line:
            continue
        try:
            rl = (json.loads(line).get("payload") or {}).get("rate_limits") or {}
        except ValueError:
            continue
        out = {}
        for w in (rl.get("primary"), rl.get("secondary")):
            if not isinstance(w, dict):
                continue
            mins = w.get("window_minutes")
            key = "five_hour" if mins == 300 else "weekly" if mins == 10080 else None
            if key and key not in out:
                out[key] = _window(w.get("used_percent"), w.get("resets_at"))
        if out:
            return out
    return None


# ----------------------------------------------------------------------------- helpers
def _child_env(agent: AgentCfg) -> dict:
    env = dict(os.environ)
    # If the harness itself is launched from inside a Claude Code host (desktop app / SDK),
    # drop the host-injected variables so child CLIs behave like a normal terminal launch.
    if "CLAUDECODE" in env or "CLAUDE_CODE_ENTRYPOINT" in env:
        for k in list(env):
            if k == "CLAUDECODE" or k.startswith(("CLAUDE_CODE_", "CLAUDE_AGENT_SDK_")) or k == "CLAUDE_PID":
                env.pop(k, None)
        env.pop("ANTHROPIC_BASE_URL", None)
    key_vars = {"claude": ["ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"],
                "agy": ["GEMINI_API_KEY","GOOGLE_API_KEY"], "codex": ["CODEX_API_KEY", "OPENAI_API_KEY"]}[agent.cli]
    for k in key_vars:                       # subscription by default: no stray keys leak in
        env.pop(k, None)
    if agent.auth == "api_key":
        val = os.environ.get(agent.api_key_env or "")
        if not val:
            raise RuntimeError(f"agent {agent.name}: env var {agent.api_key_env} is empty")
        env[key_vars[0]] = val
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _resolve(binary: str) -> str:
    found = shutil.which(binary)
    if not found:
        raise RuntimeError(f"CLI not found on PATH: {binary}")
    return found


def _check_flags(cmd: list[str]) -> None:
    bad = FORBIDDEN_FLAGS.intersection(cmd)
    if bad or any(c in ("bypassPermissions",) for c in cmd):
        raise RuntimeError(f"refusing to run with permission-bypass flags: {bad or 'bypassPermissions'}")


def _stream(cmd: list[str], prompt: str, cwd: Path, env: dict, timeout: int, on_line) -> tuple[int, str, bool]:
    """Run cmd, feed prompt on stdin, call on_line for each stdout line. Kills the whole tree on timeout."""
    _check_flags(cmd)
    kw = {}
    if os.name == "nt":
        kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    else:
        kw["start_new_session"] = True
    p = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", **kw)
    timed_out = threading.Event()

    def kill():
        timed_out.set()
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)],
                           capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
        else:
            os.killpg(p.pid, signal.SIGKILL)

    timer = threading.Timer(timeout, kill)
    timer.start()
    err_chunks: list[str] = []
    t_err = threading.Thread(target=lambda: err_chunks.append(p.stderr.read()), daemon=True)
    t_err.start()
    try:
        p.stdin.write(prompt)
        p.stdin.close()
        for line in p.stdout:
            line = line.strip()
            if line:
                on_line(line)
        p.wait()
    finally:
        timer.cancel()
    t_err.join(timeout=5)
    return p.returncode, "".join(err_chunks), timed_out.is_set()


def _short(v, n=200) -> str:
    s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
    s = s.replace("\n", "⏎ ")
    return s if len(s) <= n else s[:n] + "…"


# ----------------------------------------------------------------------------- Claude Code
CLAUDE_READ = ["Read", "Grep", "Glob"]
CLAUDE_WEB = ["WebSearch", "WebFetch"]
CLAUDE_DENY = ["Bash(git push *)", "Bash(git remote *)", "Bash(git config *)", "Bash(git reset --hard *)",
               "Bash(git clean *)", "Bash(rm -rf *)", "Bash(curl *)", "Bash(wget *)"]
GIT_READ = ["Bash(git status *)", "Bash(git status)", "Bash(git diff *)", "Bash(git diff)",
            "Bash(git log *)", "Bash(git show *)"]


def claude_permissions(agent: AgentCfg, kind: str, test_cmd: str | None,
                       checks: list[str] | None = None) -> tuple[list[str], list[str]]:
    """Return (tools available, tools auto-approved). Everything else is denied by dontAsk mode."""
    extra = [f"Bash({b})" for b in agent.allowed_bash]
    verify_cmds = [c for c in ([*(checks or []), test_cmd]) if c]
    test = [rule for c in dict.fromkeys(verify_cmds) for rule in (f"Bash({c})", f"Bash({c} *)")]
    web = CLAUDE_WEB if agent.web_search else []
    if kind in ("planner", "chat_ro"):   # chat_ro = group-chat member set to read-only
        tools = CLAUDE_READ + web
        return tools, tools
    if kind in ("executor", "chat"):     # chat = group-chat member allowed to work in the workspace
        tools = CLAUDE_READ + ["Edit", "Write", "Bash"] + web
        # Allow local dev commands in dontAsk mode; dangerous commands remain blocked via CLAUDE_DENY.
        allow = CLAUDE_READ + ["Edit(./**)", "Write(./**)", "Bash"] + web + test + extra
        return tools, allow
    if kind == "reviewer":
        tools = CLAUDE_READ + ["Bash"] + web
        return tools, CLAUDE_READ + web + GIT_READ + test + extra
    if kind == "summarizer":
        return [], []
    # generic: read-only unless allowed_bash says otherwise
    tools = CLAUDE_READ + web + (["Bash"] if extra else [])
    return tools, CLAUDE_READ + web + extra


def run_claude(agent: AgentCfg, kind: str, prompt: str, system: str, cwd: Path, *, binary: str,
               session_id: str | None, ephemeral: bool, test_cmd: str | None, live,
               checks: list[str] | None = None) -> TurnResult:
    tools, allow = claude_permissions(agent, kind, test_cmd, checks=checks)
    cmd = [_resolve(binary), "-p", "--output-format", "stream-json", "--verbose",
           "--permission-mode", "dontAsk", "--tools", ",".join(tools)]
    if allow:
        cmd += ["--allowedTools", *allow]
    cmd += ["--disallowedTools", *CLAUDE_DENY, "--append-system-prompt", system]
    if agent.model:
        cmd += ["--model", agent.model]
    if session_id and not ephemeral:
        cmd += ["--resume", session_id]
    if ephemeral:
        cmd += ["--no-session-persistence"]
    cmd += agent.extra_args

    st = {"sid": session_id, "text": "", "result": None, "pending": {}}
    actions: list[dict] = []
    preview = getattr(live, "preview", None)
    live(f"{agent.name} → Claude 正在思考…")

    def on_line(line: str):
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            return
        t = ev.get("type")
        if t == "system" and ev.get("session_id"):
            st["sid"] = ev["session_id"]
        elif t == "assistant":
            for c in ev.get("message", {}).get("content", []):
                if c.get("type") == "text":
                    st["text"] = c.get("text", "")
                    if preview and st["text"]:
                        preview(st["text"][-800:])
                elif c.get("type") == "thinking" and c.get("thinking"):
                    if preview and not st["text"]:
                        preview("💭 " + str(c.get("thinking"))[-400:])
                elif c.get("type") == "tool_use":
                    a = {"tool": c.get("name"), "input": _short(c.get("input"), 400)}
                    st["pending"][c.get("id")] = a
                    actions.append(a)
                    live(f"{agent.name} → {a['tool']} {_short(c.get('input'), 120)}")
        elif t == "user":
            content = ev.get("message", {}).get("content", [])
            for c in content if isinstance(content, list) else []:
                if c.get("type") == "tool_result" and c.get("tool_use_id") in st["pending"]:
                    a = st["pending"].pop(c["tool_use_id"])
                    a["is_error"] = bool(c.get("is_error"))
                    a["result"] = _short(c.get("content"), 600)
        elif t == "rate_limit_event":
            st["limits"] = claude_limits(ev.get("rate_limit_info")) or st.get("limits")
        elif t == "result":
            st["result"] = ev
            st["sid"] = ev.get("session_id") or st["sid"]

    code, stderr, timed_out = _stream(cmd, prompt, cwd, _child_env(agent), agent.timeout_sec, on_line)
    r = st["result"] or {}
    text = r.get("result") or st["text"]
    ok = bool(code == 0 and text and not r.get("is_error") and not timed_out)
    meta = {"cli": "claude", "model": agent.model, "exit_code": code,
            "usage": r.get("usage") or {}, "cost_usd": r.get("total_cost_usd"), "num_turns": r.get("num_turns"),
            "permission_denials": [_short(d, 300) for d in r.get("permission_denials", [])]}
    if st.get("limits"):
        meta["limits"] = {**st["limits"], "at": round(time.time())}
    err = None if ok else ("timeout" if timed_out else (text or stderr[-2000:] or f"exit {code}"))
    return TurnResult(ok, text or "", st["sid"], actions, meta, err)


# ----------------------------------------------------------------------------- Codex
def codex_sandbox(kind: str) -> str:
    return "workspace-write" if kind in ("executor", "chat") else "read-only"


def run_codex(agent: AgentCfg, kind: str, prompt: str, system: str, cwd: Path, *, binary: str,
              session_id: str | None, ephemeral: bool, test_cmd: str | None, live) -> TurnResult:
    opts = ["--json",
            "-c", f"sandbox_mode={codex_sandbox(kind)}",
            "-c", "approval_policy=never",          # non-interactive: sandbox denials go back to the model
            "-c", f"web_search={'live' if agent.web_search else 'disabled'}",
            "-c", "sandbox_workspace_write.network_access=false"]
    if os.name == "nt" and agent.codex_windows_sandbox:
        # Without a native Windows sandbox selected, workspace-write silently degrades to read-only.
        opts += ["-c", f"windows.sandbox={agent.codex_windows_sandbox}"]
    if agent.codex_ignore_user_config:
        opts.append("--ignore-user-config")
    if agent.model:
        opts += ["-m", agent.model]
    if ephemeral:
        opts.append("--ephemeral")
    opts += agent.extra_args
    exe = _resolve(binary)
    resume = bool(session_id) and not ephemeral
    if resume:
        cmd = [exe, "exec", "resume", *opts, session_id, "-"]
    else:
        cmd = [exe, "exec", *opts, "-"]
    # codex exec has no system-prompt flag: the role brief rides at the top of the prompt.
    full_prompt = f"{system}\n\n---\n\n{prompt}" if system else prompt

    st = {"sid": session_id, "texts": [], "usage": None, "error": None}
    actions: list[dict] = []
    preview = getattr(live, "preview", None)
    live(f"{agent.name} → Codex 正在思考…")

    def on_line(line: str):
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            return
        t = ev.get("type", "")
        if t == "thread.started":
            st["sid"] = ev.get("thread_id") or st["sid"]
        elif t in ("item.started", "item.updated"):
            it = ev.get("item", {})
            if it.get("type") == "command_execution" and t == "item.started":
                live(f"{agent.name} → $ {_short(it.get('command'), 140)}")
            elif it.get("type") in ("agent_message", "reasoning") and it.get("text") and preview:
                prefix = "💭 " if it.get("type") == "reasoning" else ""
                preview(prefix + str(it.get("text"))[-800:])
        elif t == "item.completed":
            it = ev.get("item", {})
            ty = it.get("type")
            if ty == "agent_message":
                st["texts"].append(it.get("text", ""))
                if preview and it.get("text"):
                    preview(str(it.get("text"))[-800:])
            elif ty == "reasoning" and it.get("text") and preview and not st["texts"]:
                preview("💭 " + str(it.get("text"))[-400:])
            elif ty == "command_execution":
                actions.append({"tool": "shell", "input": _short(it.get("command"), 400),
                                "exit_code": it.get("exit_code"), "status": it.get("status"),
                                "result": _short(it.get("aggregated_output", ""), 600)})
            elif ty == "file_change":
                chg = [f"{c.get('kind')} {c.get('path')}" for c in it.get("changes", [])]
                actions.append({"tool": "file_change", "input": _short(chg, 400), "status": it.get("status")})
                live(f"{agent.name} → edit {_short(chg, 140)}")
            elif ty == "web_search":
                actions.append({"tool": "web_search", "input": _short(it.get("query"), 300)})
                live(f"{agent.name} → web_search {_short(it.get('query'), 100)}")
            elif ty == "error":
                st["error"] = it.get("message")
        elif t == "turn.completed":
            st["usage"] = ev.get("usage")
        elif t in ("turn.failed", "error"):
            msg = ev.get("error", {}).get("message") if t == "turn.failed" else ev.get("message")
            st["error"] = msg

    code, stderr, timed_out = _stream(cmd, full_prompt, cwd, _child_env(agent), agent.timeout_sec, on_line)
    text = st["texts"][-1] if st["texts"] else ""
    ok = code == 0 and not timed_out and st["error"] is None and bool(text)
    meta = {"cli": "codex", "model": agent.model, "exit_code": code, "usage": st["usage"],
            "sandbox": codex_sandbox(kind)}
    limits = None if ephemeral else codex_limits(st["sid"])
    if limits:
        meta["limits"] = {**limits, "at": round(time.time())}
    err = None if ok else ("timeout" if timed_out else (st["error"] or stderr[-2000:] or f"exit {code}"))
    return TurnResult(ok, text, st["sid"], actions, meta, err)


def run_agent(agent: AgentCfg, kind: str, prompt: str, system: str, cwd: Path, *, claude_bin: str,
              codex_bin: str, session_id: str | None, ephemeral: bool, test_cmd: str | None,
              live=lambda s: print("   ·", s, file=sys.stderr),
              checks: list[str] | None = None) -> TurnResult:
    if agent.cli == "api":
        from .http_backend import run_http_api
        return run_http_api(agent, kind, prompt, system, cwd, live=live)
    if agent.cli == "agy":
        from .agy import run_agy
        return run_agy(agent, kind, prompt, system, session_id, live, cwd)
    if agent.cli == "claude":
        return run_claude(agent, kind, prompt, system, cwd, binary=claude_bin, session_id=session_id,
                          ephemeral=ephemeral, test_cmd=test_cmd, live=live, checks=checks)
    return run_codex(agent, kind, prompt, system, cwd, binary=codex_bin, session_id=session_id,
                     ephemeral=ephemeral, test_cmd=test_cmd, live=live)
