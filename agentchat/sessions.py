"""Multiple sessions per workspace.

<workspace>/.agentchat/sessions/<sid>/
    session.json   goal, criteria, overrides (agents/flow/loop/step_mode), pinned, archived, pid
    chat.jsonl     the group chat of this session (append-only)
    state.json     cursors / CLI session ids / run progress
    inbox.txt      queued user messages and control lines (/pause, /continue)
    run.log        stdout/stderr of the harness process
"""
from __future__ import annotations

import json
import os
import re
import secrets
from datetime import datetime
from pathlib import Path

from .config import AgentCfg, Config

DEFAULT_LOOP_PROMPT = ("继续推进目标:回顾目前的进展和完成标准,找出下一处最值得做的改进并完成它。"
                       "如果目标已经完全达成,策划在最后一行写 GOAL: DONE。")


def sessions_root(cfg: Config) -> Path:
    return cfg.chat_dir / "sessions"


def session_dir(cfg: Config, sid: str) -> Path:
    if not sid or any(c in sid for c in "/\\.") or len(sid) > 64:
        raise ValueError("bad session id")
    return sessions_root(cfg) / sid


def new_session(cfg: Config, goal: str, criteria: str = "", overrides: dict | None = None,
                title: str | None = None) -> str:
    sid = datetime.now().strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(2)
    d = session_dir(cfg, sid)
    d.mkdir(parents=True)
    meta = {"id": sid, "title": title or goal.strip().splitlines()[0][:60], "goal": goal,
            "criteria": criteria, "overrides": overrides or {}, "created": datetime.now().isoformat(timespec="seconds"),
            "pinned": False, "archived": False, "pid": None}
    write_meta(d, meta)
    return sid


def read_meta(d: Path) -> dict:
    return json.loads((d / "session.json").read_text(encoding="utf-8"))


def write_meta(d: Path, meta: dict) -> None:
    tmp = d / "session.json.tmp"
    tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, d / "session.json")


def task_text(meta: dict) -> str:
    t = meta["goal"].strip()
    if meta.get("criteria", "").strip():
        t += "\n\n完成标准:\n" + meta["criteria"].strip()
    return t


def apply_overrides(cfg: Config, ov: dict) -> Config:
    """Per-session tweaks on top of the project's config.toml (models, CLIs, flow)."""
    for name, a in (ov.get("agents") or {}).items():
        if name not in cfg.agents:
            continue
        ag = cfg.agents[name]
        if a.get("cli") in ("claude", "codex"):
            ag.cli = a["cli"]
        if "model" in a:
            ag.model = a["model"] or None
        if "web_search" in a:
            ag.web_search = bool(a["web_search"])
    if ov.get("steps"):
        steps = [s for s in ov["steps"] if s in cfg.agents]
        if steps:
            cfg.steps = steps
            if cfg.on_reject_goto not in steps:
                cfg.on_reject_goto = next((s for s in steps if cfg.agents[s].kind == "executor"), None)
    if ov.get("max_rounds"):
        cfg.max_rounds = max(1, int(ov["max_rounds"]))
    if "reviewer_independent_pass" in ov:
        cfg.reviewer_independent_pass = bool(ov["reviewer_independent_pass"])
    return cfg


NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,23}$")


def chat_members(ov: dict) -> list[dict]:
    """Validated member list of a group-chat session."""
    out, seen = [], set()
    for m in ov.get("members") or []:
        name = str(m.get("name") or "").strip()
        cli = m.get("cli")
        if not NAME_RE.match(name) or name.lower() in seen or name.lower() in {"user", "harness", "history", "all", "everyone"} or cli not in ("claude", "codex", "agy", "api"):
            continue
        seen.add(name.lower())
        item = {
            "name": name, "cli": cli, "explicit_only": bool(m.get("explicit_only")),
            "model": str(m.get("model") or "").strip(),
            "web_search": bool(m.get("web_search")),
            "can_edit": False if cli == "api" else (m.get("can_edit", cli != "agy") is True),
        }
        if m.get("api_base"):
            item["api_base"] = str(m["api_base"]).strip()[:200]
        if m.get("api_key_env"):
            item["api_key_env"] = str(m["api_key_env"]).strip()[:80]
        out.append(item)
    return out


def apply_chat(cfg: Config, ov: dict) -> Config:
    """Group-chat mode: the session's own members replace the project's flow agents.
    A member that may edit gets executor-level permissions (workspace only, commit, no push)."""
    members = chat_members(ov)
    if not members:
        raise ValueError("群聊至少要有一位成员")
    cfg.agents = {
        m["name"]: AgentCfg(
            name=m["name"], kind="chat" if m["can_edit"] else "chat_ro", cli=m["cli"],
            model=m["model"] or None, explicit_only=m["explicit_only"], web_search=m["web_search"],
            api_base=m.get("api_base") or None, api_key_env=m.get("api_key_env") or None,
        )
        for m in members
    }
    cfg.steps = [m["name"] for m in members]
    cfg.on_reject_goto = None
    cfg.summarizer = members[0]["name"]
    return cfg


def run_settings(ov: dict) -> dict:
    loop = ov.get("loop") or {}
    return {
        "chat_default": "none" if ov.get("chat_default") == "none" else "all",
        "step_mode": bool(ov.get("step_mode")),
        "loop_cycles": max(1, int(loop.get("max_cycles") or 1)) if loop.get("enabled") else 1,
        "loop_interval_sec": max(0, int(float(loop.get("interval_min") or 0) * 60)),
        "loop_prompt": (loop.get("prompt") or "").strip() or DEFAULT_LOOP_PROMPT,
    }
