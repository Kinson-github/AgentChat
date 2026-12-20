"""The flow: steps in order; a reviewer REJECT jumps back to on_reject_goto; pause after max_rounds."""
from __future__ import annotations

import json
import re
import sys
import textwrap
import time
from pathlib import Path

from . import evidence as E, memory
from .backends import TurnResult, run_agent
from .chat import ChatLog, State
from .config import AgentCfg, Config
from .prompts import SUMMARIZER, render_record, system_brief, turn_prompt
from .trace import TraceLog

VERDICT_RE = re.compile(r"VERDICT:\s*(PASS|REJECT)", re.I)


def echo(rec: dict) -> None:
    head = f"\n━━ #{rec['id']} [{rec['role']}] {rec['kind']}"
    if rec.get("about"):
        head += f" (about {rec['about']})"
    print(head, flush=True)
    body = render_record(rec).split("\n", 1)[1] if "\n" in render_record(rec) else ""
    if len(body) > 2500:
        body = body[:2500] + f"\n… (+{len(body) - 2500} chars, full text in chat.jsonl)"
    print(textwrap.indent(body, "  "), flush=True)


GOAL_DONE_RE = re.compile(r"GOAL:\s*DONE", re.I)
ALL_RE = re.compile(r"(?<![a-zA-Z0-9_.])@(all|everyone|所有人|大家)(?![A-Za-z0-9_-])", re.I)
TERMINAL = ("done", "aborted", "stopped")


class Orchestrator:
    def __init__(self, cfg: Config, interactive: bool = True, chat_dir: Path | None = None,
                 settings: dict | None = None):
        self.cfg = cfg
        self.ws = cfg.workspace
        self.interactive = interactive
        self.dir = chat_dir or cfg.chat_dir
        self.dir.mkdir(parents=True, exist_ok=True)
        self.state = State(self.dir / "state.json")
        self.chat = ChatLog(self.dir, self.state, echo=echo)
        self.trace = TraceLog(self.dir)
        self.inbox = self.dir / "inbox.txt"
        s = settings or {}
        self.step_mode = bool(s.get("step_mode"))
        self.loop_cycles = int(s.get("loop_cycles", 1))
        self.loop_interval = int(s.get("loop_interval_sec", 0))
        self.loop_prompt = s.get("loop_prompt", "")
        self.chat_default = s.get("chat_default", "all")
        self.delivered: list[dict] = []   # user messages appended since the last look (group-chat mode)

    # ------------------------------------------------------------------ public API
    def start(self, task: str) -> None:
        run = self.state.run
        if run and run.get("status") not in TERMINAL:
            raise SystemExit(f"A run is already {run['status']}; use `resume` or `reset` first.")
        E.ensure_exclude(self.ws, self.cfg.chat_dirname)
        had_head = E.git(self.ws, "rev-parse", "--verify", "HEAD")[0] == 0
        was_dirty = had_head and E.is_dirty(self.ws)
        base = E.ensure_repo(self.ws, self.cfg.chat_dirname)
        # New task → fresh agent sessions; chat history stays (it is the shared record).
        self.state.data["sessions"] = {}
        self.chat.append("user", "task", task)
        self.state.run = {"task": task, "base": base, "step": 0, "rejections": 0, "cycle": 1,
                          "status": "running", "last_review_head": base, "active": None, "live": [],
                          "session_base": base}
        if was_dirty:
            cp = self._save_checkpoint("before-start-dirty")
            cp_short = cp["ref"].replace("refs/agentchat/checkpoints/", "") if cp else "HEAD"
            self.chat.append("harness", "system",
                             f"检测到工作区有未提交改动，已自动保存启动前安全快照 `{cp_short}`（可在「Trace 与快照」中一键还原），继续执行任务。")
        self.state.save()
        self.loop()

    def _save_checkpoint(self, label: str) -> dict | None:
        cp = E.create_checkpoint(self.ws, label)
        if not cp:
            return None
        run = self.state.run
        if run is not None:
            run["last_checkpoint"] = cp["ref"]
            cps = list(run.get("checkpoints") or [])
            cps.append({"ref": cp["ref"], "commit": cp["commit"], "label": label, "dirty": cp["dirty"]})
            run["checkpoints"] = cps[-20:]
            self.state.save()
        self.trace.record("checkpoint", label=label, ref=cp["ref"], commit=cp["commit"], dirty=cp["dirty"])
        return cp

    def rollback(self, ref: str | None = None) -> dict:
        run = self.state.run or {}
        target = ref or run.get("last_checkpoint")
        if not target:
            raise SystemExit("没有可用的 checkpoint 可回滚。")
        info = E.restore_checkpoint(self.ws, target)
        self.trace.record("rollback", target=target, commit=info["commit"],
                          safety_checkpoint=info.get("safety_checkpoint"))
        self.chat.append("harness", "system", f"已回滚到 checkpoint `{target}` (HEAD {info['head'][:9]})。")
        return info

    def resume(self, message: str | None = None, quote: dict | None = None, rollback: bool = False) -> None:
        run = self.state.run
        if not run or run["status"] == "aborted":
            raise SystemExit("Nothing to resume.")
        E.ensure_repo(self.ws, self.cfg.chat_dirname)
        # Crash/interrupt recovery: a previous run left in `running` or `stopped` state.
        if run.get("status") in ("running", "stopped"):
            interrupted = (run.get("active") or {}).get("agent")
            if interrupted:
                self.state.data["sessions"].pop(interrupted, None)
                self.state.data["cursors"].pop(interrupted, None)
            run["active"] = None
            dirty = E.is_dirty(self.ws)
            cp = run.get("last_checkpoint")
            self.trace.record("resume_recovery", prev_status=run.get("status"),
                              interrupted_agent=interrupted, dirty=dirty, checkpoint=cp, rollback=rollback)
            note = "检测到上次运行中断" + (f"（停在 {interrupted}）" if interrupted else "") + "，已清理失效状态。"
            if dirty and cp and not rollback:
                note += f" 工作区有未提交改动；如需撤销本轮改动，可执行 `rollback {cp}` 或 `resume --rollback`。"
            self.chat.append("harness", "system", note)
        if rollback:
            self.rollback(run.get("last_checkpoint"))
        # "@executor …" on an idle session: the flow resumes at the first mentioned step.
        target = next((n for n in self.mentions_in(message or "") if n in self.cfg.steps), None)
        if run["status"] == "done":
            # Follow-up on a finished session: run the flow again from the current HEAD.
            if not message:
                raise SystemExit("This session is finished; give a follow-up message to continue it.")
            head = E.head(self.ws)
            step = self.cfg.steps.index(target) if target else 0
            if target and self.cfg.agents[target].kind == "reviewer":
                # Re-review: keep the finished cycle's base so the reviewer sees all of its changes.
                run.update(step=step, rejections=0, last_review_head=run["base"], goal_done=False)
            else:
                run.update(step=step, rejections=0, cycle=1, base=head, last_review_head=head, goal_done=False)
        elif target:
            run["step"] = self.cfg.steps.index(target)
        if message:
            self.user_message(message, quote)
        if run["status"] == "paused_max_rounds":
            run["rejections"] = 0
        run["status"] = "running"
        run["waiting"] = False
        self.state.save()
        self.loop()

    def mentions_in(self, text: str) -> list[str]:
        """Agent names @-mentioned in text, in order of appearance."""
        hits = []
        for n in self.cfg.agents:
            for m in re.finditer(rf"(?<![a-zA-Z0-9_.])@{re.escape(n)}(?![A-Za-z0-9_-])", text, re.I):
                hits.append((m.start(), n))
        out = []
        for _, n in sorted(hits):          # order of first appearance; "@a … @b … @a" → [a, b, a]
            if not out or out[-1] != n:
                out.append(n)
        return out

    def user_message(self, text: str, quote: dict | None = None, targets: list[str] | None = None) -> dict:
        extra: dict = {}
        has_inline_all = bool(ALL_RE.search(text))
        ms = self.mentions_in(text)
        if ms:
            extra["mentions"] = ms
        if has_inline_all:
            extra["mention_all"] = True
        if not ms and not has_inline_all and targets:
            if "all" in targets:
                extra["mention_all"] = True
                extra["routed"] = ["all"]
            else:
                valid = [t for t in dict.fromkeys(targets) if t in self.cfg.agents]
                if valid:
                    extra["mentions"] = valid
                    extra["routed"] = valid
        if quote and quote.get("id") is not None:
            extra["quote"] = {"id": quote["id"], "role": str(quote.get("role") or "")[:40],
                              "excerpt": str(quote.get("excerpt") or "")[:600]}
        rec = self.chat.append("user", "message", text, **extra)
        self.delivered.append(rec)
        return rec

    # ------------------------------------------------------------------ group chat (brainstorm) mode
    def speakers_for(self, rec: dict) -> list[str]:
        """Resolve named assignments and all-member replies in team order."""
        named = [n for n in rec.get("mentions",[]) if n in self.cfg.agents]
        if named and not rec.get("mention_all"):
            return named
        if rec.get("mention_all") or self.chat_default=="all":
            return list(self.cfg.steps)
        return []

    def chat_turns(self, message: str | None = None, quote: dict | None = None, fresh=False,
                   targets: list[str] | None = None) -> None:
        """Group chat: each user message is answered by its speakers, one after another.
        Messages sent meanwhile (inbox) are queued; the process exits when nothing is left to answer."""
        if E.is_repo(self.ws):
            E.ensure_exclude(self.ws, self.cfg.chat_dirname)
        run = self.state.run or {"task": "", "mode": "chat"}
        run.update(mode="chat", status="running", active=None, live=[], waiting=False)
        self.state.run = run
        self.state.save()
        self.delivered = []
        if message:
            self.user_message(message, quote, targets=targets)
        queue = [n for n in run.get("pending", []) if n in self.cfg.agents]
        if (message or fresh) and queue:
            # Never revive a previously stopped assignment on an unrelated follow-up.
            queue = []
        while True:
            for rec in self.delivered:
                explicit = bool(rec.get("mentions")) and not rec.get("mention_all")
                for n in self.speakers_for(rec):
                    if explicit:
                        if not queue or queue[-1] != n:
                            queue.append(n)
                    elif n not in queue:
                        queue.append(n)
            self.delivered = []
            if not queue:
                ctl = self._drain_inbox()
                if self.delivered:
                    continue
                break
            name = queue.pop(0)
            run["pending"] = list(queue)
            self.state.save()
            try:
                self._chat_member_turn(self.cfg.agents[name])
            except (OSError, RuntimeError) as exc:
                self.state.data["sessions"].pop(name, None)
                self.state.data["cursors"].pop(name, None)
                self.chat.append(name, "message", f"启动失败，未标记为已读。{exc}", ok=False)
            run["pending"] = list(queue)
            self.state.save()
            ctl = self._drain_inbox()
            if "/stop" in ctl or "/pause" in ctl:
                self.chat.append("harness", "system", "用户让大家先停下。" +
                                 (f"还没发言的:{'、'.join(dict.fromkeys(queue))}。" if queue else ""))
                break
        run["status"] = "idle"
        run["active"] = None
        run["pending"] = []
        self.state.save()

    def _run_verification(self) -> tuple[dict | None, list[dict]]:
        """Run workspace.checks pipeline if configured, otherwise single workspace.test_cmd.
        Returns (summary_test_dict, checks_list)."""
        if self.cfg.checks:
            results = E.run_checks(self.ws, self.cfg.checks, self.cfg.test_timeout_sec, self.cfg.max_evidence_chars)
            if not results:
                return None, []
            last = results[-1]
            all_ok = all(r["passed"] for r in results)
            summary = dict(last, passed=all_ok, cmd=" && ".join(r["cmd"] for r in results))
            return summary, results
        if self.cfg.test_cmd:
            t = E.run_tests(self.ws, self.cfg.test_cmd, self.cfg.test_timeout_sec, self.cfg.max_evidence_chars)
            return t, []
        return None, []

    def _chat_member_turn(self, agent: AgentCfg) -> None:
        repo = E.is_repo(self.ws)
        before = E.snapshot(self.ws) if repo else None
        was_clean = repo and not E.is_dirty(self.ws)
        if repo and agent.kind == "chat":
            self._save_checkpoint(f"chat-{agent.name}")
        res = self._call(agent, memory.build(self, agent, "针对用户最新的发言回复。"))
        msg = self.chat.append(agent.name, "message", res.text if res.ok else f"(运行失败) {res.error}",
                               ok=res.ok, actions=res.actions, meta=res.meta, session=res.session_id)
        if res.ok:
            self.state.data.setdefault("handled",{})[agent.name] = msg["id"]
            self.state.save()
        if res.ok and res.session_id:
            self.chat.mark_seen(agent.name, msg["id"])
        if not repo:
            return
        # Evidence only when something changed: a pure discussion turn adds no noise.
        git = E.collect(self.ws, before, self.cfg.max_evidence_chars)
        if not git["changed"]:
            return
        ev: dict = {"warnings": []}
        if agent.kind == "chat_ro":
            ev["warnings"].append(f"{agent.name} 是只读成员,但仓库发生了变化")
        elif self.cfg.auto_commit and was_clean and E.is_dirty(self.ws):
            # Only when the tree was clean before this turn, so the user's own edits are never swept in.
            m = re.search(r"(?:提交信息|commit message)[^`\n]{0,20}`([^`\n]{3,120})`", res.text or "", re.I)
            subject = m.group(1).strip() if m else f"commit changes left uncommitted by {agent.name}"
            sha = E.auto_commit(self.ws, f"[harness] {subject}\n\nCommitted by agentchat on behalf of {agent.name}.")
            if sha:
                git = E.collect(self.ws, before, self.cfg.max_evidence_chars)
                git["auto_committed"] = sha[:9]
                ev["warnings"].append(f"{agent.name} 没有自己提交,harness 代为提交 {sha[:9]}")
        ev["git"] = git
        t, checks = self._run_verification()
        if t:
            ev["tests"] = t
        if checks:
            ev["checks"] = checks
        if not ev["warnings"]:
            del ev["warnings"]
        self.trace.record(
            "evidence", about=agent.name, changed=bool(git.get("changed")),
            auto_committed=git.get("auto_committed"),
            tests_passed=ev["tests"]["passed"] if ev.get("tests") else None,
            checks_count=len(checks),
            warnings=len(ev.get("warnings") or []),
        )
        self.chat.append("harness", "evidence", "", about=agent.name, evidence=ev)

    def say(self, message: str) -> None:
        with open(self.inbox, "a", encoding="utf-8") as f:
            f.write(message.replace("\n", " ") + "\n")

    # ------------------------------------------------------------------ main loop
    def loop(self) -> None:
        run = self.state.run
        while True:
            if not self._cycle():
                return
            if run.get("goal_done") or run.get("cycle", 1) >= self.loop_cycles:
                run["status"] = "done"
                self.state.save()
                self.trace.record("run_end", status="done", cycle=run.get("cycle", 1),
                                  rejections=run.get("rejections", 0), goal_done=bool(run.get("goal_done")))
                return
            # Loop: start another plan→execute→review cycle toward the same goal.
            if self.loop_interval:
                run["status"] = "sleeping"
                run["wake_at"] = time.time() + self.loop_interval
                self.state.save()
                self.chat.append("harness", "system", f"第 {run['cycle']} 轮循环结束,{self.loop_interval // 60} 分钟后开始下一轮。")
                while time.time() < run["wake_at"]:
                    ctl = self._drain_inbox()
                    if "/pause" in ctl or "/stop" in ctl:
                        return self._pause("paused_user", "用户暂停了循环。")
                    if "/continue" in ctl:
                        break
                    time.sleep(1)
            head = E.head(self.ws)
            run.update(cycle=run.get("cycle", 1) + 1, step=0, rejections=0, base=head,
                       last_review_head=head, status="running")
            self.state.save()
            self.chat.append("user", "loop", f"[循环 {run['cycle']}/{self.loop_cycles}] {self.loop_prompt}")

    def _cycle(self) -> bool:
        """One pass through flow.steps. Returns True when it reached the end."""
        run, steps = self.state.run, self.cfg.steps
        first = True
        while run["step"] < len(steps):
            if not self._between_turns(first):
                return False
            first = False
            self._checkpoint_flow()
            name = steps[run["step"]]
            agent = self.cfg.agents[name]
            if agent.kind == "reviewer":
                verdict = self._review_turn(agent)
                if verdict == "PASS":
                    run["step"] += 1
                elif verdict == "ERROR":
                    self._pause("paused_error", f"{name} 运行失败,已暂停。修好后继续。")
                    return False
                else:
                    run["rejections"] += 1
                    goto = self.cfg.on_reject_goto
                    if goto is None:
                        self._pause("paused_rejected", "审核打回且未配置 on_reject_goto。")
                        return False
                    run["step"] = steps.index(goto)
                    if run["rejections"] >= self.cfg.max_rounds:
                        self._pause("paused_max_rounds",
                                    f"已打回 {run['rejections']} 轮(上限 {self.cfg.max_rounds}),等待你的指示。"
                                    "带一条消息继续即可(命令行:`resume -m \"…\"`)。")
                        return False
            else:
                if not self._work_turn(agent):
                    self._pause("paused_error", f"{name} 运行失败,已暂停。修好后继续。")
                    return False
                run["step"] += 1
                if agent.kind == "planner" and self.loop_cycles > 1 and run.get("goal_done"):
                    self.chat.append("harness", "system", "策划判断目标已达成(GOAL: DONE),结束循环。")
                    return True
            self.state.save()
        self.chat.append("harness", "system",
                         f"流程结束{'(第 %d 轮循环)' % run.get('cycle', 1) if self.loop_cycles > 1 else ''}。"
                         f"基线 {run['base'][:9]} → HEAD {E.head(self.ws)[:9]}")
        return True

    def _pause(self, status: str, why: str) -> None:
        self.state.run["status"] = status
        self.state.run["active"] = None
        self.state.run["waiting"] = False
        self.state.save()
        self.chat.append("harness", "system", why)

    def _drain_inbox(self) -> list[str]:
        """Deliver queued user messages; return control lines (/pause, /continue, /stop)."""
        if not self.inbox.exists() and not self.inbox.with_suffix(".processing").exists():
            return []
        try:
            batch = self.inbox.with_suffix(".processing")
            if not batch.exists():
                self.inbox.replace(batch)
            text = batch.read_text(encoding="utf-8")
        except OSError:
            return []
        ctl = []
        for l in (x.strip() for x in text.splitlines()):
            if not l:
                continue
            if l in ("/pause", "/continue", "/stop"):
                ctl.append(l)
                continue
            if l.startswith("{"):          # web UI: {"text": ..., "quote": {...}, "targets": [...]}
                try:
                    m = json.loads(l)
                    if isinstance(m, dict) and str(m.get("text") or "").strip():
                        tgts = m.get("targets") if isinstance(m.get("targets"), list) else None
                        self.user_message(str(m["text"]),
                                          m.get("quote") if isinstance(m.get("quote"), dict) else None,
                                          targets=[str(x) for x in tgts] if tgts else None)
                        continue
                except ValueError:
                    pass
            self.user_message(l.replace("\\n", "\n"))
        batch.unlink(missing_ok=True)
        return ctl

    def _between_turns(self, first: bool = False) -> bool:
        """Deliver queued messages; honour /pause; in step mode wait for /continue."""
        ctl = self._drain_inbox()
        if "/pause" in ctl or "/stop" in ctl:
            self._pause("paused_user", "用户暂停。")
            return False
        if first:
            return True
        if self.step_mode and "/continue" not in ctl:
            nxt = self.cfg.steps[self.state.run["step"]]
            self.state.run["waiting"] = nxt
            self.state.save()
            while True:
                ctl = self._drain_inbox()
                if "/pause" in ctl or "/stop" in ctl:
                    self._pause("paused_user", "用户暂停。")
                    return False
                if "/continue" in ctl:
                    break
                time.sleep(0.7)
            self.state.run["waiting"] = False
            self.state.save()
        if not self.interactive:
            return True
        try:
            msg = input("\n[插话] 回车继续 / 输入一条消息 / /pause 暂停 > ").strip()
        except EOFError:
            return True
        if msg == "/pause":
            self._pause("paused_user", "用户暂停。`resume` 继续。")
            return False
        if msg:
            self.user_message(msg)
        return True

    # ------------------------------------------------------------------ turns
    def _system(self, agent: AgentCfg, kind: str | None = None) -> str:
        return system_brief(kind or agent.kind, agent.name, list(self.cfg.agents), str(self.ws), agent.instructions)

    def _call(self, agent: AgentCfg, prompt: str, *, kind: str | None = None, ephemeral: bool = False,
              system: str | None = None) -> TurnResult:
        kind = kind or agent.kind
        sid = None if ephemeral else self.state.data["sessions"].get(agent.name)
        print(f"\n▶ {agent.name} ({agent.cli}{' ' + agent.model if agent.model else ''}, {kind}"
              f"{', resume ' + sid[:8] if sid else ', new session'}) …", flush=True)
        run = self.state.run
        if run is not None:
            run["active"] = {"agent": agent.name, "cli": agent.cli, "model": agent.model, "kind": kind,
                             "since": time.time(), "preview": ""}
            run["live"] = []
            self.state.save()

        last_preview_save = [0.0]

        def live(s: str) -> None:
            print("   ·", s, file=sys.stderr, flush=True)
            if run is not None:
                run["live"] = (run.get("live") or [])[-29:] + [s]
                self.state.save()

        def on_preview(txt: str) -> None:
            if run is not None and isinstance(run.get("active"), dict):
                now = time.time()
                run["active"]["preview"] = str(txt or "")[-1200:]
                if now - last_preview_save[0] >= 0.08:
                    last_preview_save[0] = now
                    self.state.save()

        live.preview = on_preview  # type: ignore[attr-defined]

        t0 = time.time()
        self.trace.record("turn_start", agent=agent.name, cli=agent.cli, model=agent.model, kind=kind,
                          ephemeral=ephemeral, resumed=bool(sid))
        try:
            res = run_agent(agent, kind, prompt, self._system(agent, kind) if system is None else system, self.ws,
                            claude_bin=self.cfg.claude_bin, codex_bin=self.cfg.codex_bin, session_id=sid,
                            ephemeral=ephemeral, test_cmd=self.cfg.test_cmd, live=live, checks=self.cfg.checks)
        finally:
            if run is not None:
                run["active"] = None
                self.state.save()
        dur = round(time.time() - t0, 3)
        if res.meta.get("limits"):   # account quota is per CLI, shared by every member on that CLI
            self.state.data.setdefault("limits", {})[agent.cli] = res.meta["limits"]
            self.state.save()
        ctx_snap = None
        if not ephemeral:
            stats = self.state.data.get("context", {}).get(agent.name)
            if stats:
                stats["occupancy"] += len(res.text or "")
                stats["usage"] = res.meta.get("usage") or {}
                stats["ok"] = res.ok
                ctx_snap = {k: stats.get(k) for k in ("budget", "sent", "folded", "cache_hit", "resets")}
            if not res.ok or not res.session_id:
                self.state.data["sessions"].pop(agent.name, None)
                self.state.data["cursors"].pop(agent.name, None)
            self.state.save()
        verdict = self._verdict(res.text) if (kind == "reviewer" and res.ok) else None
        if verdict == "UNKNOWN":
            verdict = None
        self.trace.record(
            "turn_end", agent=agent.name, cli=agent.cli, model=agent.model, kind=kind,
            ephemeral=ephemeral, duration_s=dur, ok=res.ok, error=res.error,
            usage=res.meta.get("usage") or {}, cost_usd=res.meta.get("cost_usd"),
            num_turns=res.meta.get("num_turns"), actions_count=len(res.actions or []),
            permission_denials=len(res.meta.get("permission_denials") or []),
            verdict=verdict, context=ctx_snap,
        )
        if res.ok and res.session_id and not ephemeral:
            self.state.data["sessions"][agent.name] = res.session_id
            self.state.save()
        return res

    def _instruction(self, agent: AgentCfg) -> str:
        if agent.kind == "planner":
            extra = ("\n这是一个循环任务:如果目标和完成标准已经全部达成、不需要再做任何改动,"
                     "简要说明理由并在最后一行写 GOAL: DONE。") if self.loop_cycles > 1 else ""
            return "根据任务和群聊记录,给出(或更新)方案。" + extra
        if agent.kind == "executor":
            if self.state.run["rejections"]:
                return "审核打回了上一版。按审核意见修改,改完提交。"
            return "按方案实施,完成后提交。"
        return "按你的角色,针对当前进展发言。"

    def _work_turn(self, agent: AgentCfg) -> bool:
        before = E.snapshot(self.ws)
        if agent.kind == "executor":
            self._save_checkpoint(f"flow-{agent.name}")
        res = self._call(agent, memory.build(self, agent, self._instruction(agent)))
        msg = self.chat.append(agent.name, "message", res.text if res.ok else f"(运行失败) {res.error}",
                               ok=res.ok, actions=res.actions, meta=res.meta, session=res.session_id)
        if res.ok and res.session_id:
            self.chat.mark_seen(agent.name, msg["id"])
        if agent.kind == "planner" and self.loop_cycles > 1 and res.ok and GOAL_DONE_RE.search(res.text):
            self.state.run["goal_done"] = True
        # Evidence, collected by the harness, independent of what the agent said.
        ev: dict = {"warnings": []}
        git = E.collect(self.ws, before, self.cfg.max_evidence_chars)
        if agent.kind == "executor" and self.cfg.auto_commit and E.is_dirty(self.ws):
            m = re.search(r"(?:提交信息|commit message)[^`\n]{0,20}`([^`\n]{3,120})`", res.text or "", re.I)
            subject = m.group(1).strip() if m else f"commit changes left uncommitted by {agent.name}"
            sha = E.auto_commit(self.ws, f"[harness] {subject}\n\nCommitted by agentchat on behalf of {agent.name}.")
            if sha:
                git = E.collect(self.ws, before, self.cfg.max_evidence_chars)
                git["auto_committed"] = sha[:9]
                ev["warnings"].append(f"{agent.name} 没有自己提交,harness 代为提交 {sha[:9]}")
        if agent.kind in ("planner", "reviewer") and git["changed"]:
            ev["warnings"].append(f"{agent.name} 是只读角色,但仓库发生了变化")
        ev["git"] = git
        if agent.kind == "executor":
            t, checks = self._run_verification()
            if t:
                ev["tests"] = t
            if checks:
                ev["checks"] = checks
        if not ev["warnings"]:
            del ev["warnings"]
        self.trace.record(
            "evidence", about=agent.name, changed=bool(git.get("changed")),
            auto_committed=git.get("auto_committed"),
            tests_passed=ev["tests"]["passed"] if ev.get("tests") else None,
            checks_count=len(ev.get("checks") or []),
            warnings=len(ev.get("warnings") or []),
        )
        self.chat.append("harness", "evidence", "", about=agent.name, evidence=ev)
        return res.ok

    def _review_turn(self, agent: AgentCfg) -> str:
        run = self.state.run
        before = E.snapshot(self.ws)
        tests, checks = self._run_verification()
        full = E.diff_range(self.ws, run["base"], "HEAD", self.cfg.max_evidence_chars)
        latest = E.diff_range(self.ws, run["last_review_head"], "HEAD", self.cfg.max_evidence_chars // 2)
        pre = {"git": {"changed": True, "diffstat": full["stat"], "diff": full["diff"],
                       "commits": E.git(self.ws, "log", "--format=%h %an: %s", f"{run['base']}..HEAD")[1].strip()}}
        if tests:
            pre["tests"] = tests
        if checks:
            pre["checks"] = checks
        self.trace.record(
            "evidence", about=agent.name, changed=True, phase="pre_review",
            tests_passed=tests["passed"] if tests else None,
            checks_count=len(checks),
        )
        self.chat.append("harness", "evidence", f"审核前采集:任务基线 {full['range']} 的全部改动与测试结果。",
                         about=agent.name, evidence=pre)

        independent = None
        if self.cfg.reviewer_independent_pass:
            # Phase 1: a fresh, throw-away session that sees ONLY the goal + diff + test output.
            p1 = ("## 任务目标\n" + run["task"] + "\n\n## 本任务全部改动 (" + full["range"] + ")\n"
                  + full["stat"] + "\n```diff\n" + full["diff"] + "\n```\n")
            if latest["range"] != full["range"] and latest["diff"].strip():
                p1 += "\n## 上次审核之后的新改动 (" + latest["range"] + ")\n```diff\n" + latest["diff"] + "\n```\n"
            if checks:
                p1 += "\n## harness 运行的验证流水线\n"
                for idx, c in enumerate(checks, 1):
                    p1 += (f"[{idx}] `{c['cmd']}`: exit={c['exit_code']} ({'通过' if c['passed'] else '失败'})\n"
                           f"```\n{c['output_tail']}\n```\n")
            elif tests:
                p1 += (f"\n## harness 运行的测试 `{tests['cmd']}`: exit={tests['exit_code']}\n```\n"
                       + tests["output_tail"] + "\n```\n")
            p1 += ("\n## 现在轮到你\n这是独立审核:你看不到策划和执行的解释,只依据目标、diff 和测试结果判断。"
                   "需要时可以读文件、运行测试。给出问题清单和初步结论。")
            r1 = self._call(agent, p1, ephemeral=True)
            if not r1.ok:
                self.chat.append(agent.name, "message", f"(独立审核运行失败) {r1.error}", ok=False, meta=r1.meta)
                return "ERROR"
            independent = r1.text
            # Visible to everyone; phase 2 gets it via `instr` below, not via the delta.
            self.chat.append(agent.name, "independent_review", r1.text, actions=r1.actions, meta=r1.meta,
                             verdict=self._verdict(r1.text))

        # Phase 2: the reviewer's persistent session gets the unseen group chat and cross-checks.
        instr = ("对照群聊记录核对:策划和执行的说法与 [harness] 证据是否一致,方案的验收标准是否满足。"
                 "给出最终结论(最后一行 VERDICT: PASS 或 VERDICT: REJECT)。")
        if independent:
            instr = f"你刚才在只看目标和 diff 的情况下做了独立审核,结论如下:\n\n{independent}\n\n" + instr
        r2 = self._call(agent, memory.build(self, agent, instr, review=True))
        verdict = self._verdict(r2.text) if r2.ok else "ERROR"
        msg = self.chat.append(agent.name, "review", r2.text if r2.ok else f"(运行失败) {r2.error}",
                               ok=r2.ok, actions=r2.actions, meta=r2.meta, verdict=verdict, session=r2.session_id)
        if r2.ok and r2.session_id:
            self.chat.mark_seen(agent.name, msg["id"])
        after = E.collect(self.ws, before, self.cfg.max_evidence_chars)
        if after["changed"]:
            self.chat.append("harness", "evidence", "", about=agent.name,
                             evidence={"git": after, "warnings": [f"{agent.name} 是只读角色,但仓库发生了变化"]})
        run["last_review_head"] = E.head(self.ws)
        if verdict == "UNKNOWN":
            self.chat.append("harness", "system", "没解析到 VERDICT 行,按 REJECT 处理。")
            verdict = "REJECT"
        return verdict

    @staticmethod
    def _verdict(text: str) -> str:
        m = VERDICT_RE.findall(text or "")
        return m[-1].upper() if m else "UNKNOWN"

    # ------------------------------------------------------------------ summarize/archive

    def _checkpoint_flow(self):
        if self.chat.size_chars() < self.cfg.summarize_after_chars:
            return
        rows = self.chat.records()
        keep = max(2, self.cfg.keep_recent)
        old = rows[:-keep]
        if len(old) < 2:
            return
        text = memory.compact(old, self.state.run.get("task", ""), max(800, self.cfg.summarize_after_chars//5))
        self.chat.rotate(text, "本地摘录", keep)
