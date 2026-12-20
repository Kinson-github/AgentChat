"""Unit tests for checkpoints, worktrees, smart evidence clipping, structured memory, trace/eval, and crash recovery."""
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agentchat import evidence as E, memory
from agentchat.backends import TurnResult
from agentchat.config import load_config
from agentchat.orchestrator import Orchestrator
from agentchat.trace import TraceLog, eval_session, summarize_trace


class HarnessUpgradesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.ws = self.root / "ws"
        self.ws.mkdir()
        (self.ws / "app.py").write_text("x = 1\n", encoding="utf-8")
        E.ensure_repo(self.ws, ".agentchat")
        (self.root / "config.toml").write_text(
            '[workspace]\ndir = "ws"\ntest_cmd = "python -c \\"print(1)\\""\n'
            '[flow]\nsteps = ["planner", "executor", "reviewer"]\non_reject_goto = "executor"\nmax_rounds = 2\n'
            '[chat]\nsummarize_after_chars = 4096\nkeep_recent = 3\n'
            '[agents.planner]\nkind = "planner"\ncli = "claude"\n'
            '[agents.executor]\nkind = "executor"\ncli = "codex"\n'
            '[agents.reviewer]\nkind = "reviewer"\ncli = "claude"\n',
            encoding="utf-8",
        )

    def test_checkpoint_and_restore_dirty_and_untracked(self):
        # Dirty tracked file + new untracked file before checkpoint.
        (self.ws / "app.py").write_text("x = 2\n", encoding="utf-8")
        (self.ws / "keep_me.txt").write_text("before\n", encoding="utf-8")
        cp = E.create_checkpoint(self.ws, "before-exec")
        self.assertIsNotNone(cp)
        self.assertTrue(cp["dirty"])
        self.assertTrue(any(c["ref"] == cp["ref"] for c in E.list_checkpoints(self.ws)))

        # Simulate destructive/partial agent edits.
        (self.ws / "app.py").write_text("x = 999\n", encoding="utf-8")
        (self.ws / "junk.txt").write_text("garbage\n", encoding="utf-8")
        (self.ws / "keep_me.txt").unlink()

        info = E.restore_checkpoint(self.ws, cp["ref"])
        self.assertEqual((self.ws / "app.py").read_text(encoding="utf-8"), "x = 2\n")
        self.assertEqual((self.ws / "keep_me.txt").read_text(encoding="utf-8"), "before\n")
        self.assertFalse((self.ws / "junk.txt").exists())
        self.assertIsNotNone(info["safety_checkpoint"])
        self.assertTrue(E.drop_checkpoint(self.ws, cp["ref"]))

    def test_checkpoint_restores_deleted_tracked_file(self):
        (self.ws / "old.py").write_text("old = 1\n", encoding="utf-8")
        subprocess.run(["git", "add", "old.py"], cwd=self.ws, check=True)
        subprocess.run(["git", "commit", "-qm", "add old.py"], cwd=self.ws, check=True)
        (self.ws / "old.py").unlink()
        cp = E.create_checkpoint(self.ws, "deleted-old")
        self.assertTrue(cp["dirty"])
        # Recreate old.py, then roll back to snapshot where it was deleted.
        (self.ws / "old.py").write_text("recreated = True\n", encoding="utf-8")
        E.restore_checkpoint(self.ws, cp["ref"])
        self.assertFalse((self.ws / "old.py").exists())

    def test_worktree_create_list_remove(self):
        wt = E.create_worktree(self.ws, "wt-alpha", chat_dirname=".agentchat")
        wt_path = Path(wt["path"])
        self.assertTrue(wt_path.is_dir())
        listed = E.list_worktrees(self.ws)
        self.assertTrue(any(Path(x["worktree"]).resolve() == wt_path.resolve() for x in listed))
        self.assertTrue(E.remove_worktree(self.ws, wt_path, force=True, delete_branch=True))
        self.assertFalse(wt_path.exists())
        # Branch was cleaned up too.
        self.assertNotEqual(E.git(self.ws, "show-ref", "--verify", "--quiet", f"refs/heads/{wt['branch']}")[0], 0)

    def test_checkpoint_same_second_unique_and_checks_pipeline(self):
        cp1 = E.create_checkpoint(self.ws, "same")
        cp2 = E.create_checkpoint(self.ws, "same")
        self.assertNotEqual(cp1["ref"], cp2["ref"])
        results = E.run_checks(
            self.ws,
            ["python -c \"print('ok1')\"", "python -c \"import sys; sys.exit(2)\"", "python -c \"print('never')\""],
            timeout=30,
            max_chars=4000,
        )
        self.assertEqual(len(results), 2)
        self.assertTrue(results[0]["passed"])
        self.assertFalse(results[1]["passed"])

    def test_claude_permissions_include_checks_and_webui_trace_info(self):
        from agentchat.backends import claude_permissions
        from agentchat.webui import App
        cfg = load_config(self.root / "config.toml")
        _, allow = claude_permissions(cfg.agents["executor"], "executor", cfg.test_cmd, checks=["ruff check ."])
        self.assertIn("Bash(ruff check .)", allow)
        app = App(self.root / "home")
        p = app.add_project({"path": str(self.root / "config.toml")})
        info = app.trace_info(p["id"], "_main")
        self.assertIn("eval", info)
        self.assertIn("checkpoints", info)
        self.assertIn("worktrees", info)

    def test_smart_clip_diff_collapses_noisy_files(self):
        lock_diff = (
            "diff --git a/package-lock.json b/package-lock.json\n"
            "index 111..222 100644\n--- a/package-lock.json\n+++ b/package-lock.json\n"
            "@@ -1,5 +1,5 @@\n" + ("+  \"dep\": \"1.0.0\",\n" * 200)
        )
        src_diff = (
            "diff --git a/core.py b/core.py\n"
            "index 333..444 100644\n--- a/core.py\n+++ b/core.py\n"
            "@@ -1,2 +1,3 @@\n def f():\n-    return 1\n+    return 42\n"
        )
        clipped = E.smart_clip_diff(lock_diff + src_diff, 1200)
        self.assertLessEqual(len(clipped), 1200)
        self.assertIn("return 42", clipped)
        self.assertIn("collapsed noisy/binary file: package-lock.json", clipped)

    def test_smart_clip_test_output_keeps_middle_failure(self):
        head = "\n".join(f"test_ok_{i} ... ok" for i in range(120))
        fail = (
            "\nFAIL: test_edge_case (test_mod.MyTest)\n"
            "Traceback (most recent call last):\n"
            "  File \"test_mod.py\", line 12, in test_edge_case\n"
            "    self.assertEqual(1, 2)\n"
            "AssertionError: 1 != 2\n"
        )
        tail = "\n" + "\n".join(f"test_more_{i} ... ok" for i in range(120)) + "\nFAILED (failures=1)\n"
        clipped = E.smart_clip_test_output(head + fail + tail, 900)
        self.assertLessEqual(len(clipped), 900)
        self.assertIn("FAIL: test_edge_case", clipped)
        self.assertIn("AssertionError: 1 != 2", clipped)
        self.assertIn("FAILED (failures=1)", clipped)

    def test_structured_memory_extraction(self):
        rows = [
            {"id": 1, "ts": "t", "role": "user", "kind": "task", "text": "实现缓存层"},
            {"id": 2, "ts": "t", "role": "planner", "kind": "message", "text": "决定：必须使用 LRU，禁止引入第三方依赖"},
            {
                "id": 3, "ts": "t", "role": "harness", "kind": "evidence", "text": "",
                "evidence": {
                    "git": {"changed": True, "commits": "abc123 add cache", "diffstat": "cache.py | 20 ++++\n"},
                    "tests": {"cmd": "pytest", "head": "abc123456", "exit_code": 0, "passed": True, "duration_s": 0.2, "output_tail": "OK"},
                },
            },
            {"id": 4, "ts": "t", "role": "reviewer", "kind": "review", "text": "VERDICT: PASS", "verdict": "PASS"},
        ]
        s = memory.extract_structured_memory(rows)
        self.assertIn("### 目标", s)
        self.assertIn("实现缓存层", s)
        self.assertIn("必须使用 LRU", s)
        self.assertIn("cache.py", s)
        self.assertIn("exit=0 (通过)", s)
        self.assertIn("PASS", s)

    def test_trace_eval_and_interrupt_recovery(self):
        cfg = load_config(self.root / "config.toml")
        o = Orchestrator(cfg, interactive=False)
        o.chat.echo = None
        base = E.head(self.ws)
        cp = o._save_checkpoint("before-crash")
        # Simulate an interrupted executor turn leaving dirty workspace and stale running state.
        (self.ws / "app.py").write_text("broken = True\n", encoding="utf-8")
        o.state.run = {
            "task": "fix app", "base": base, "step": 1, "rejections": 0, "cycle": 1,
            "status": "running", "last_review_head": base, "active": {"agent": "executor"},
            "live": [], "session_base": base, "last_checkpoint": cp["ref"],
        }
        o.state.data["sessions"]["executor"] = "stale-sid"
        o.state.data["cursors"]["executor"] = 5
        o.state.save()

        def fake_run(agent, kind, prompt, system, cwd, **kw):
            if agent.kind == "executor":
                return TurnResult(True, "fixed", "exec-sid", meta={"usage": {"input_tokens": 100, "output_tokens": 50}, "cost_usd": 0.01})
            return TurnResult(True, "looks good\nVERDICT: PASS", "rev-sid", meta={"usage": {"input_tokens": 80, "output_tokens": 20}, "cost_usd": 0.005})

        with patch("agentchat.orchestrator.run_agent", side_effect=fake_run):
            o.resume(rollback=True)

        self.assertEqual(o.state.run["status"], "done")
        # Workspace was rolled back before executor ran, so broken edit is gone.
        self.assertEqual((self.ws / "app.py").read_text(encoding="utf-8"), "x = 1\n")
        summary = summarize_trace(o.dir)
        self.assertEqual(summary["recoveries"], 1)
        self.assertEqual(summary["checkpoints"], 2)
        self.assertEqual(summary["final_verdict"], "PASS")
        self.assertEqual(summary["total_tokens"], 350)
        self.assertAlmostEqual(summary["cost_usd"], 0.02, places=6)

        ev = eval_session(o.dir, {
            "status": "done",
            "require_tests_passed": True,
            "no_failed_turns": True,
            "max_turns": 5,
            "max_cost_usd": 0.1,
            "final_verdict": "PASS",
        })
        self.assertTrue(ev["passed"], ev)


class QuotaTests(unittest.TestCase):
    """5h subscription quota: parsed from what each CLI reports, never from credential files."""

    # Trimmed from a real `claude -p --output-format stream-json --verbose` run (2026-12-20).
    CLAUDE_EVENT = {"status": "allowed", "resetsAt": 1797809400, "rateLimitType": "five_hour",
                    "unifiedWindows": {"five_hour": {"utilization": 0.09, "resetsAt": 1797809400, "status": "allowed"},
                                       "seven_day": {"utilization": 0.54, "resetsAt": 1798261200, "status": "allowed"}}}

    def test_claude_rate_limit_event(self):
        from agentchat.backends import claude_limits
        got = claude_limits(self.CLAUDE_EVENT)
        self.assertEqual(got["five_hour"], {"pct": 9.0, "resets_at": 1797809400, "status": "allowed"})
        self.assertEqual(got["weekly"]["pct"], 54.0)
        self.assertIsNone(claude_limits({"status": "allowed"}))

    def test_codex_rollout_newest_reading_wins(self):
        import datetime
        from agentchat.backends import codex_limits
        tid = "01a28cbf-b9ac-7650-82cc-ec71b040ec17"
        with tempfile.TemporaryDirectory() as tmp:
            day = Path(tmp) / f"{datetime.date.today():%Y/%m/%d}"
            day.mkdir(parents=True)
            def ev(pct):
                return json.dumps({"type": "event_msg", "payload": {"type": "token_count", "rate_limits": {
                    "limit_id": "codex", "primary": {"used_percent": pct, "window_minutes": 300, "resets_at": 1797755369},
                    "secondary": {"used_percent": 31.0, "window_minutes": 10080, "resets_at": 1798323202}}}})
            premium = json.dumps({"type": "event_msg", "payload": {"type": "token_count",
                                  "rate_limits": {"limit_id": "premium", "primary": None, "secondary": None}}})
            (day / f"rollout-2026-12-20T00-00-00-{tid}.jsonl").write_text(
                "\n".join([ev(40.0), ev(62.0), premium]) + "\n", encoding="utf-8")
            got = codex_limits(tid, root=Path(tmp))
            self.assertEqual(got["five_hour"], {"pct": 62.0, "resets_at": 1797755369})
            self.assertEqual(got["weekly"]["pct"], 31.0)
            self.assertIsNone(codex_limits("other-thread", root=Path(tmp)))
            self.assertIsNone(codex_limits("../*", root=Path(tmp)))


if __name__ == "__main__":
    unittest.main()
