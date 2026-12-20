"""Offline flow test: fakes the CLI subprocess layer, exercises the real orchestrator/chat/evidence code.
Run:  python -m unittest tests.test_flow -v
"""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agentchat import backends  # noqa: E402
from agentchat.config import load_config  # noqa: E402
from agentchat.orchestrator import Orchestrator  # noqa: E402

CONFIG = """
[workspace]
dir = "ws"
test_cmd = "python -m unittest -q"
[flow]
steps = ["planner", "executor", "reviewer"]
on_reject_goto = "executor"
max_rounds = 3
[chat]
summarize_after_chars = 4000
keep_recent = 3
[agents.planner]
kind = "planner"
cli = "claude"
[agents.executor]
kind = "executor"
cli = "codex"
[agents.reviewer]
kind = "reviewer"
cli = "claude"
"""


class FakeCLIs:
    def __init__(self, ws: Path, reject_times: int):
        self.ws, self.reject_times, self.calls = ws, reject_times, []
        self.goal_done_on = None   # planner call number that answers GOAL: DONE

    def __call__(self, cmd, prompt, cwd, env, timeout, on_line):
        backends._check_flags(cmd)
        self.calls.append((cmd, prompt))
        exe = Path(cmd[0]).stem
        if exe == "codex":
            n = sum(1 for c, _ in self.calls if Path(c[0]).stem == "codex")
            f = self.ws / "strutil.py"
            f.write_text(f.read_text() + f"\n\ndef v{n}():\n    return {n}\n")
            if n >= 2:   # second round: the executor commits by itself
                subprocess.run(["git", "commit", "-qam", f"exec round {n}"], cwd=self.ws)
            for ev in [{"type": "thread.started", "thread_id": "T-1"},
                       {"type": "item.completed", "item": {"type": "command_execution", "command": "python -m unittest",
                                                            "exit_code": 0, "aggregated_output": "OK"}},
                       {"type": "item.completed", "item": {"type": "agent_message", "text": f"done round {n}"}},
                       {"type": "turn.completed", "usage": {}}]:
                on_line(json.dumps(ev))
            return 0, "", False
        # claude
        sysp = cmd[cmd.index("--append-system-prompt") + 1]
        if "角色:审核" in sysp and "--no-session-persistence" in cmd:
            text = "independent: looks fine\nVERDICT: PASS"
        elif "角色:审核" in sysp:
            n = sum(1 for c, _ in self.calls if "--append-system-prompt" in c and
                    "--no-session-persistence" not in c and "角色:审核" in c[c.index("--append-system-prompt") + 1])
            text = "missing tests\nVERDICT: REJECT" if n <= self.reject_times else "ok\nVERDICT: PASS"
        elif "摘要员" in sysp:
            text = "SUMMARY OF OLD STUFF"
        else:
            n = sum(1 for c, _ in self.calls if "--append-system-prompt" in c
                    and "角色:策划" in c[c.index("--append-system-prompt") + 1])
            text = "PLAN: add functions " + "x" * 1500
            if self.goal_done_on and n >= self.goal_done_on:
                text = "all done\nGOAL: DONE"
        on_line(json.dumps({"type": "system", "subtype": "init", "session_id": "S-" + Path(cwd).name}))
        on_line(json.dumps({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "u1", "name": "Read", "input": {"file_path": "strutil.py"}}]}}))
        on_line(json.dumps({"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "u1", "content": "..."}]}}))
        on_line(json.dumps({"type": "result", "is_error": False, "result": text, "session_id": "S-1"}))
        return 0, "", False


class FlowTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        ws = self.tmp / "ws"
        if (ROOT / "demo_ws" / ".git").is_dir():
            shutil.copytree(ROOT / "demo_ws", ws, ignore=shutil.ignore_patterns(".agentchat"))
        else:
            ws.mkdir()
            (ws / "strutil.py").write_text('"""Small string helpers."""\n\n\ndef word_count(text: str) -> int:\n    """Number of whitespace-separated words."""\n    return len(text.split())\n', encoding="utf-8")
            (ws / "test_strutil.py").write_text('import unittest\nfrom strutil import word_count\n\n\nclass WordCountTest(unittest.TestCase):\n    def test_basic(self):\n        self.assertEqual(word_count("a b  c"), 3)\n\n    def test_empty(self):\n        self.assertEqual(word_count(""), 0)\n', encoding="utf-8")
            subprocess.run(["git", "init", "-q"], cwd=ws, check=True)
            subprocess.run(["git", "config", "--local", "user.email", "agentchat@localhost"], cwd=ws, check=True)
            subprocess.run(["git", "config", "--local", "user.name", "agentchat"], cwd=ws, check=True)
            subprocess.run(["git", "add", "-A"], cwd=ws, check=True)
            subprocess.run(["git", "commit", "-q", "-m", "demo: initial"], cwd=ws, check=True)
        (self.tmp / "config.toml").write_text(CONFIG, encoding="utf-8")
        self._orig = backends._stream, backends._resolve
        backends._resolve = lambda b: b

    def tearDown(self):
        backends._stream, backends._resolve = self._orig

    def _run(self, reject_times, max_rounds=3, settings=None, goal_done_on=None, before_start=None):
        cfg = load_config(self.tmp / "config.toml")
        cfg.max_rounds = max_rounds
        fake = FakeCLIs(cfg.workspace, reject_times)
        fake.goal_done_on = goal_done_on
        backends._stream = fake
        o = Orchestrator(cfg, interactive=False, settings=settings)
        if before_start:
            before_start(o)
        o.start("add functions")
        return o, fake

    def test_loop_until_goal_done(self):
        o, fake = self._run(0, settings={"loop_cycles": 5, "loop_interval_sec": 0, "loop_prompt": "keep going"},
                            goal_done_on=2)
        run = o.state.run
        self.assertEqual(run["status"], "done")
        self.assertEqual(run["cycle"], 2)
        self.assertTrue(run["goal_done"])
        kinds = [r["kind"] for r in o.chat.records()]
        self.assertIn("loop", kinds)

    def test_loop_runs_max_cycles(self):
        o, fake = self._run(0, settings={"loop_cycles": 2, "loop_interval_sec": 0, "loop_prompt": "again"})
        self.assertEqual(o.state.run["cycle"], 2)
        self.assertEqual(o.state.run["status"], "done")
        codex_calls = [c for c, _ in fake.calls if Path(c[0]).stem == "codex"]
        self.assertEqual(len(codex_calls), 2)

    def test_step_mode_waits_for_continue(self):
        import threading, time
        seen_waits, handled = [], set()

        def feeder(o):
            def loop():
                while o.state.run is None or o.state.run.get("status") not in ("done",):
                    run = o.state.run or {}
                    key = (run.get("cycle"), run.get("step"))
                    if run.get("waiting") and key not in handled:
                        handled.add(key)
                        seen_waits.append(run["waiting"])
                        o.inbox.write_text("a note from me\n/continue\n", encoding="utf-8")
                    time.sleep(0.05)
            threading.Thread(target=loop, daemon=True).start()

        o, fake = self._run(0, settings={"step_mode": True}, before_start=feeder)
        self.assertEqual(o.state.run["status"], "done")
        self.assertEqual(seen_waits, ["executor", "reviewer"])
        allrecs = o.chat.records() + [json.loads(l) for f in o.chat.archive_dir.glob("*.jsonl")
                                      for l in f.read_text(encoding="utf-8").splitlines() if l.strip()]
        notes = {r["id"] for r in allrecs if r["kind"] == "message" and r["role"] == "user"}
        self.assertEqual(len(notes), 2)

    def test_pause_via_inbox_and_follow_up(self):
        cfg = load_config(self.tmp / "config.toml")
        fake = FakeCLIs(cfg.workspace, 0)
        o = Orchestrator(cfg, interactive=False)

        def pausing(cmd, *a):          # the user presses "pause" while the planner is talking
            if not fake.calls:
                o.inbox.write_text("/pause\n", encoding="utf-8")
            return fake(cmd, *a)
        backends._stream = pausing
        o.start("add functions")
        self.assertEqual(o.state.run["status"], "paused_user")
        self.assertEqual(len(fake.calls), 1)
        o.resume()
        self.assertEqual(o.state.run["status"], "done")
        o.resume("now add one more thing")          # follow-up on a finished session
        self.assertEqual(o.state.run["status"], "done")
        self.assertEqual(sum(1 for c, _ in fake.calls if Path(c[0]).stem == "codex"), 2)
        self.assertEqual(o.chat.records()[-1]["kind"], "system")

    def test_mention_and_quote(self):
        o, fake = self._run(0)
        self.assertEqual(o.state.run["status"], "done")
        n_before = len(fake.calls)
        # Live-style inbox line (web UI) with a quote, then an @reviewer follow-up that re-reviews only.
        o.inbox.write_text(json.dumps({"text": "看这里 @planner", "quote": {"id": 3, "role": "planner",
                                                                             "excerpt": "PLAN: add"}}) + "\n",
                           encoding="utf-8")
        o._drain_inbox()
        rec = o.chat.records()[-1]
        self.assertEqual(rec["mentions"], ["planner"])
        self.assertEqual(rec["quote"]["id"], 3)
        o.resume("@reviewer 再仔细看一遍边界情况", quote={"id": 3, "role": "planner", "excerpt": "PLAN: add"})
        self.assertEqual(o.state.run["status"], "done")
        new = fake.calls[n_before:]
        self.assertFalse(any(Path(c[0]).stem == "codex" for c, _ in new))     # executor not re-run
        prompts = [p for c, p in new if "--no-session-persistence" not in c]
        self.assertTrue(any("@ 了你" in p and "> 引用 #3 [planner]" in p for p in prompts))
        # the reviewer still saw the whole cycle's diff (base kept)
        self.assertTrue(any("def v1" in p for c, p in new if "--no-session-persistence" in c))

    def test_reject_then_pass(self):
        o, fake = self._run(reject_times=1)
        self.assertEqual(o.state.run["status"], "done")
        recs = o.chat.records()
        kinds = [(r["role"], r["kind"]) for r in recs if not r.get("carried_over")]
        reviews = [r["verdict"] for r in recs if r["kind"] == "review"]
        self.assertEqual(reviews[-1], "PASS")
        # round 1 executor did not commit → harness auto-committed it
        evs = [r for r in recs if r["kind"] == "evidence" and r.get("about") == "executor"]
        self.assertTrue(evs[-1]["evidence"]["tests"]["passed"])
        all_text = (o.cfg.chat_dir / "chat.jsonl").read_text(encoding="utf-8")
        for f in (o.cfg.chat_dir / "archive").glob("*.jsonl"):
            all_text += f.read_text(encoding="utf-8")
        self.assertIn("auto_committed", all_text)
        # 2nd codex call resumed the thread
        codex_calls = [c for c, _ in fake.calls if Path(c[0]).stem == "codex"]
        self.assertNotIn("resume", codex_calls[0])
        self.assertEqual(codex_calls[1][2:3], ["resume"])
        # reviewer's independent pass never saw the planner's text
        indep = [p for c, p in fake.calls if "--no-session-persistence" in c and "角色:审核" in
                 c[c.index("--append-system-prompt") + 1] and "摘要员" not in p]
        self.assertTrue(indep and all("PLAN:" not in p for p in indep))
        # long chat got summarized + archived
        self.assertTrue(list((o.cfg.chat_dir / "archive").glob("chat.*.jsonl")))
        print("\n", kinds)

    def test_pause_after_max_rounds_then_resume(self):
        o, fake = self._run(reject_times=99, max_rounds=2)
        self.assertEqual(o.state.run["status"], "paused_max_rounds")
        self.assertEqual(o.state.run["rejections"], 2)
        fake.reject_times = 0
        backends._stream = FakeCLIs(o.cfg.workspace, reject_times=0)
        o.resume("please just add a docstring")
        self.assertEqual(o.state.run["status"], "done")


class ChatModeTest(unittest.TestCase):
    """Group-chat (brainstorm) sessions: members answer in @-order; editing members get evidence + commits."""
    setUp, tearDown = FlowTest.setUp, FlowTest.tearDown

    def _chat(self, members, chat_default="all"):
        from agentchat.sessions import apply_chat, run_settings
        cfg = load_config(self.tmp / "config.toml")
        ov = {"mode": "chat", "members": members, "chat_default": chat_default}
        apply_chat(cfg, ov)
        spoke = []

        def fake(cmd, prompt, cwd, env, timeout, on_line):
            backends._check_flags(cmd)
            if Path(cmd[0]).stem == "codex":
                spoke.append(("codex", prompt))
                if "SHOUT_PLEASE" in prompt:      # the user asked for work: edit, leave the commit to the harness
                    f = cfg.workspace / "strutil.py"
                    f.write_text(f.read_text() + "\n\ndef shout(s):\n    return s.upper()\n")
                    text = "加了 shout()。提交信息:`add shout helper`"
                else:
                    text = "GPT 的看法"
                for ev in [{"type": "thread.started", "thread_id": "T-1"},
                           {"type": "item.completed", "item": {"type": "agent_message", "text": text}},
                           {"type": "turn.completed", "usage": {}}]:
                    on_line(json.dumps(ev))
                return 0, "", False
            sysp = cmd[cmd.index("--append-system-prompt") + 1]
            spoke.append(("claude", prompt))
            self.assertIn("群聊成员", sysp)
            on_line(json.dumps({"type": "result", "is_error": False, "result": "Claude 的看法", "session_id": "S-1"}))
            return 0, "", False
        backends._stream = fake
        return Orchestrator(cfg, interactive=False, settings=run_settings(ov)), spoke

    MEMBERS = [{"name": "claude", "cli": "claude"}, {"name": "gpt", "cli": "codex"}]

    def test_mention_order_and_default_all(self):
        o, spoke = self._chat(self.MEMBERS)
        o.chat_turns("@gpt 你先说,然后 @claude")
        self.assertEqual([r["role"] for r in o.chat.records()], ["user", "gpt", "claude"])
        self.assertEqual(o.state.run["status"], "idle")
        self.assertIn("@ 了你", spoke[0][1])
        o.chat_turns("大家怎么看")                       # no mention → everyone, in member order
        self.assertEqual([r["role"] for r in o.chat.records()][-2:], ["claude", "gpt"])
        o.chat_turns("@all 最后一轮")
        self.assertEqual([r["role"] for r in o.chat.records()][-2:], ["claude", "gpt"])
        # claude saw gpt's earlier answer in its delta (shared group chat)
        self.assertIn("GPT 的看法", spoke[1][1])

    def test_default_none_and_queued_messages(self):
        o, spoke = self._chat(self.MEMBERS, chat_default="none")
        o.chat_turns("随便说一句")
        self.assertEqual(len(spoke), 0)
        # a second message arrives (inbox) while claude talks: it's answered after the current queue
        o.inbox.write_text(json.dumps({"text": "@gpt 补充一下", "quote": None}) + "\n", encoding="utf-8")
        o.chat_turns("@claude 你说")
        self.assertEqual([who for who, _ in spoke], ["claude", "codex"])

    def test_member_can_edit_and_harness_commits(self):
        o, spoke = self._chat(self.MEMBERS)
        head0 = subprocess.run(["git", "rev-parse", "HEAD"], cwd=o.ws, capture_output=True, text=True).stdout
        o.chat_turns("@gpt 动手加一个 shout 函数 SHOUT_PLEASE")
        recs = o.chat.records()
        self.assertEqual([r["role"] for r in recs][:2], ["user", "gpt"])
        ev = [r for r in recs if r["kind"] == "evidence"]
        self.assertEqual(len(ev), 1)
        self.assertIn("def shout", ev[0]["evidence"]["git"]["diff"])
        log = subprocess.run(["git", "log", "-1", "--format=%s"], cwd=o.ws, capture_output=True, text=True).stdout
        self.assertIn("add shout helper", log)
        self.assertNotEqual(head0, subprocess.run(["git", "rev-parse", "HEAD"], cwd=o.ws, capture_output=True, text=True).stdout)

    def test_read_only_member_gets_read_only_permissions(self):
        from agentchat.sessions import apply_chat
        cfg = load_config(self.tmp / "config.toml")
        apply_chat(cfg, {"members": [{"name": "c", "cli": "claude", "can_edit": False},
                                     {"name": "g", "cli": "codex", "can_edit": False},
                                     {"name": "w", "cli": "codex"}]})
        self.assertEqual(backends.codex_sandbox(cfg.agents["g"].kind), "read-only")
        self.assertEqual(backends.codex_sandbox(cfg.agents["w"].kind), "workspace-write")
        tools, _ = backends.claude_permissions(cfg.agents["c"], cfg.agents["c"].kind, None)
        self.assertNotIn("Edit", tools)


if __name__ == "__main__":
    unittest.main()
