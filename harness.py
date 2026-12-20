#!/usr/bin/env python3
"""agentchat CLI.

  python harness.py run    -c config.toml "任务描述"   [--auto]
  python harness.py resume -c config.toml [-m "给大家的话"] [--auto]
  python harness.py say    -c config.toml "插话"        # queued, delivered before the next turn
  python harness.py status -c config.toml
  python harness.py log    -c config.toml [--all]
  python harness.py reset  -c config.toml               # mark the current run aborted
  python harness.py check  -c config.toml               # print the exact CLI commands per agent
"""
from __future__ import annotations

import argparse
import json
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from agentchat import evidence as E  # noqa: E402
from agentchat.backends import claude_permissions, codex_sandbox  # noqa: E402
from agentchat.chat import ChatLog, State  # noqa: E402
from agentchat.config import load_config  # noqa: E402
from agentchat.orchestrator import Orchestrator, echo  # noqa: E402
from agentchat.sessions import apply_chat, apply_overrides, read_meta, run_settings, session_dir, task_text  # noqa: E402
from agentchat.trace import eval_session, summarize_trace  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser(description="multi-agent group-chat harness")
    ap.add_argument("-c", "--config", default="config.toml")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("-c", "--config", default=argparse.SUPPRESS)
    common.add_argument("-s", "--session", default=None,
                        help="session id (as created by the web UI); default: the legacy single run")
    sub = ap.add_subparsers(dest="cmd", required=True)
    _add = sub.add_parser
    sub.add_parser = lambda *x, **k: _add(*x, parents=[common], **k)
    p = sub.add_parser("run"); p.add_argument("task", nargs="?"); p.add_argument("--auto", action="store_true",
                                                                       help="don't prompt between turns")
    p.add_argument("--worktree", nargs="?", const="auto", default=None,
                   help="run task in an isolated git worktree (optional name)")
    p = sub.add_parser("resume"); p.add_argument("-m", "--message"); p.add_argument("--auto", action="store_true")
    p.add_argument("--rollback", action="store_true", help="restore last checkpoint before resuming")
    p.add_argument("--quote", help='JSON {"id":..,"role":..,"excerpt":..} the message replies to')
    p = sub.add_parser("chat", help="group-chat session: post a message and let the @-mentioned members answer")
    p.add_argument("-m", "--message"); p.add_argument("--auto", action="store_true")
    p.add_argument("--quote", help='JSON {"id":..,"role":..,"excerpt":..} the message replies to')
    p.add_argument("--targets", help='JSON list of target member names when not inline @-mentioned')
    p.add_argument("--fresh-queue", action="store_true")
    p = sub.add_parser("say"); p.add_argument("message")
    sub.add_parser("status")
    p = sub.add_parser("log"); p.add_argument("--all", action="store_true", help="include archives")
    sub.add_parser("reset")
    sub.add_parser("check")
    p = sub.add_parser("checkpoints", help="list harness git checkpoints")
    p.add_argument("--limit", type=int, default=20)
    p = sub.add_parser("rollback", help="restore workspace to a checkpoint (default: last_checkpoint)")
    p.add_argument("ref", nargs="?")
    p = sub.add_parser("worktree", help="manage isolated git worktrees")
    p.add_argument("action", choices=["list", "create", "remove"])
    p.add_argument("name", nargs="?")
    p.add_argument("--base", default="HEAD")
    p.add_argument("--force", action="store_true")
    p.add_argument("--delete-branch", action="store_true", help="also delete agentchat/wt/* branch on remove")
    sub.add_parser("trace", help="summarize trace.jsonl metrics for this session")
    p = sub.add_parser("eval", help="evaluate session against trace/state assertions")
    p.add_argument("--expect", default=None, help="JSON dict of assertions")
    a = ap.parse_args()

    cfg = load_config(a.config)
    chat_dir, settings, meta = cfg.chat_dir, {}, None
    if getattr(a, "session", None):
        chat_dir = session_dir(cfg, a.session)
        meta = read_meta(chat_dir)
        ov = meta.get("overrides") or {}
        if ov.get("mode") == "chat":
            apply_chat(cfg, ov)
        else:
            apply_overrides(cfg, ov)
        settings = run_settings(ov)
    mk = lambda interactive=True: Orchestrator(cfg, interactive=interactive, chat_dir=chat_dir, settings=settings)
    if a.cmd == "run":
        task = a.task or (task_text(meta) if meta else None)
        if not task:
            ap.error("run needs a task (or --session)")
        if a.worktree:
            import time as _time
            wt_name = a.worktree if a.worktree != "auto" else f"run-{_time.strftime('%Y%m%d-%H%M%S')}"
            wt = E.create_worktree(cfg.workspace, wt_name, chat_dirname=cfg.chat_dirname)
            from pathlib import Path as _Path
            cfg.workspace = _Path(wt["path"])
            print(f"using isolated worktree: {wt['path']} (branch {wt['branch']})", flush=True)
        mk(not a.auto).start(task)
    elif a.cmd == "resume":
        mk(not a.auto).resume(a.message, json.loads(a.quote) if a.quote else None, rollback=a.rollback)
    elif a.cmd == "chat":
        if not meta or (meta.get("overrides") or {}).get("mode") != "chat":
            ap.error("chat needs --session of a group-chat session")
        tgts = json.loads(a.targets) if getattr(a, "targets", None) else None
        mk(False).chat_turns(a.message, json.loads(a.quote) if a.quote else None, fresh=a.fresh_queue, targets=tgts)
    elif a.cmd == "say":
        mk().say(a.message); print("queued.")
    elif a.cmd == "status":
        st = State(chat_dir / "state.json")
        print(json.dumps({k: st.data.get(k) for k in ("run", "sessions", "cursors", "next_id")},
                         ensure_ascii=False, indent=2))
    elif a.cmd == "log":
        st = State(chat_dir / "state.json")
        if a.all and (chat_dir / "archive").exists():
            for f in sorted((chat_dir / "archive").glob("chat.*.jsonl")):
                print(f"\n===== {f.name} =====")
                for line in f.read_text(encoding="utf-8").splitlines():
                    echo(json.loads(line))
            print("\n===== chat.jsonl =====")
        for r in ChatLog(chat_dir, st).records():
            echo(r)
    elif a.cmd == "reset":
        st = State(chat_dir / "state.json")
        if st.run:
            st.run["status"] = "aborted"; st.save()
        print("current run marked aborted (chat history kept).")
    elif a.cmd == "check":
        print(f"workspace: {cfg.workspace}\nsteps: {' → '.join(cfg.steps)}  "
              f"(reject → {cfg.on_reject_goto}, max_rounds={cfg.max_rounds})\n")
        for ag in cfg.agents.values():
            print(f"[{ag.name}] kind={ag.kind} cli={ag.cli} model={ag.model} auth={ag.auth} web={ag.web_search}")
            if ag.cli == "claude":
                tools, allow = claude_permissions(ag, ag.kind, cfg.test_cmd, checks=cfg.checks)
                print(f"   --permission-mode dontAsk --tools {','.join(tools) or '\"\"'}")
                print(f"   --allowedTools {' '.join(repr(x) for x in allow)}")
            else:
                print(f"   codex exec -c sandbox_mode={codex_sandbox(ag.kind)} -c approval_policy=never "
                      f"-c web_search={'live' if ag.web_search else 'disabled'}"
                      + (f" -c windows.sandbox={ag.codex_windows_sandbox}" if ag.codex_windows_sandbox else ""))
    elif a.cmd == "checkpoints":
        print(json.dumps(E.list_checkpoints(cfg.workspace, a.limit), ensure_ascii=False, indent=2))
    elif a.cmd == "rollback":
        print(json.dumps(mk(False).rollback(a.ref), ensure_ascii=False, indent=2))
    elif a.cmd == "worktree":
        if a.action == "list":
            print(json.dumps(E.list_worktrees(cfg.workspace), ensure_ascii=False, indent=2))
        elif a.action == "create":
            if not a.name:
                ap.error("worktree create needs a name")
            print(json.dumps(E.create_worktree(cfg.workspace, a.name, base_ref=a.base,
                                               chat_dirname=cfg.chat_dirname), ensure_ascii=False, indent=2))
        elif a.action == "remove":
            if not a.name:
                ap.error("worktree remove needs a path or name")
            from pathlib import Path as _Path
            target = _Path(a.name)
            if not target.exists():
                target = cfg.workspace / cfg.chat_dirname / "worktrees" / a.name
            ok = E.remove_worktree(cfg.workspace, target, force=a.force, delete_branch=a.delete_branch)
            print(json.dumps({"removed": ok, "path": str(target)}, ensure_ascii=False, indent=2))
    elif a.cmd == "trace":
        print(json.dumps(summarize_trace(chat_dir), ensure_ascii=False, indent=2))
    elif a.cmd == "eval":
        expect = json.loads(a.expect) if a.expect else None
        res = eval_session(chat_dir, expect)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        if not res["passed"]:
            sys.exit(1)


if __name__ == "__main__":
    main()
