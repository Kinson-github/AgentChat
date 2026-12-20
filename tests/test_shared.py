import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from agentchat.config import load_config
from agentchat.orchestrator import Orchestrator
from agentchat.backends import TurnResult
from agentchat.sessions import apply_chat, session_dir
from agentchat import memory, library
from agentchat.webui import App

class SharedTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        p=self.root/"config.toml"
        p.write_text('[chat]\nsummarize_after_chars=4096\n[agents.test]\nkind="chat"\ncli="codex"\n',encoding='utf8')
        cfg=load_config(p)
        apply_chat(cfg,{"members":[{"name":"a","cli":"codex"},{"name":"b","cli":"agy"}]})
        self.o=Orchestrator(cfg,False)
        self.o.chat.echo=None
        self.a=cfg.agents["a"]

    def test_mentions(self):
        self.assertEqual(self.o.mentions_in("me@a.net @b分析 @a执行"),["b","a"])
        self.assertEqual(self.o.cfg.agents["b"].kind,"chat_ro")
        apply_chat(self.o.cfg, {"members": [{"name": "a", "cli": "codex"},
                                           {"name": "claude", "cli": "claude", "explicit_only": True}]})
        all_message = self.o.user_message("@all 看一下")
        self.assertEqual(self.o.speakers_for(all_message), ["a", "claude"])

    def test_memory_cache(self):
        o=self.o
        o.state.data["shared_note"]="固定规则"
        o.user_message("保留原始目标")
        for i in range(20):
            o.chat.append("b","message","word "*110)
        o.user_message("@a最后的问题")
        before=o.chat.path.read_bytes()
        prompt=memory.build(o,self.a,"go")
        self.assertLessEqual(len(prompt),4096)
        for t in ("保留原始目标","最后的问题","固定规则"):
            self.assertIn(t,prompt)
        self.assertEqual(memory.build(o,self.a,"go"),prompt)
        self.assertTrue(o.state.data["context"]["a"]["cache_hit"])
        self.assertEqual(before,o.chat.path.read_bytes())
        (o.dir/"memory.json").write_text("bad")
        self.assertEqual(memory.build(o,self.a,"go"),prompt)

    def test_retry_and_model_change(self):
        o=self.o
        with patch("agentchat.orchestrator.run_agent",side_effect=[
            TurnResult(False,"",None,error="network"),TurnResult(True,"success","sid"),
            TurnResult(True,"again","sid"),TurnResult(True,"new","sid2")]) as runner:
            o.chat_turns("@a ORIGINAL")
            self.assertNotIn("a",o.state.data["cursors"])
            o.chat_turns("@a retry")
            self.assertIn("ORIGINAL",runner.call_args.args[2])
            o.chat_turns("@a next")
            self.assertNotIn("ORIGINAL",runner.call_args.args[2])
            self.assertEqual("sid",runner.call_args.kwargs["session_id"])
            self.a.model="different"
            o.chat_turns("@a model change")
            self.assertIn("ORIGINAL",runner.call_args.args[2])
            self.assertIsNone(runner.call_args.kwargs["session_id"])

    def test_import_and_fork(self):
        d=self.root
        (d/"Chats").mkdir()
        (d/"Chats/a.md").write_text("## 用户  2026-12-18T12:10:12Z\n\n测试记录",encoding="utf8")
        (d/"all-index.json").write_text(json.dumps([["2026-12-18","Claude Code","title","",1,"a.md"]]))
        library.ingest(d,d)
        library.ingest(d,d)
        self.assertEqual(library.search(d,{"q":"测试记录","day":"2026-12-18"})["total"],1)
        app=App(d)
        app.data["projects"]=[dict(id="test",config=str(d/"config.toml"))]
        with patch.object(app,"_spawn") as runner:
            sid=library.fork(app,dict(id="a",project="test"))["id"]
            runner.assert_not_called()
        doc=app.session("test",sid,0)
        self.assertEqual(doc["status"],"idle")
        self.assertEqual(doc["records"][0]["kind"],"reference")
        self.assertEqual(doc["settings"]["chat_default"],"none")
        self.assertEqual(doc["sessions"],{})
        self.assertFalse(any(m["can_edit"] for m in doc["settings"]["members"]))

    def test_sticky_targets_and_inline_override(self):
        o = self.o
        with patch("agentchat.orchestrator.run_agent", side_effect=[
            TurnResult(True, "A replied", "sid-a"),
            TurnResult(True, "B replied", "sid-b"),
        ]) as runner:
            # No @ in text, routed via sticky targets
            o.chat_turns("不带艾特直接提问", targets=["a"])
            recs = o.chat.records()
            self.assertEqual(recs[0]["routed"], ["a"])
            self.assertEqual([r["role"] for r in recs], ["user", "a"])
            # Inline @b overrides sticky targets=["a"]
            o.chat_turns("@b 这次指定你回答", targets=["a"])
            recs = o.chat.records()
            self.assertEqual(recs[-1]["role"], "b")
            self.assertEqual(runner.call_count, 2)

    def test_members_and_dispatch_actions(self):
        d = self.root
        app = App(d)
        app.data["projects"] = [dict(id="test", config=str(d / "config.toml"))]
        with patch.object(app, "_spawn") as spawner:
            sid = app.create_session("test", {
                "goal": "开始讨论",
                "targets": ["a"],
                "overrides": {"mode": "chat", "chat_default": "none",
                              "members": [{"name": "a", "cli": "codex", "can_edit": False}]},
            })["id"]
            self.assertIn("--targets", spawner.call_args.args[2])
            # Update member model + add second member mid-session
            res = app.act("test", sid, "members", {"members": [
                {"name": "a", "cli": "codex", "model": "o3", "can_edit": True},
                {"name": "c", "cli": "claude", "can_edit": False, "explicit_only": True},
            ]})
            self.assertEqual([m["name"] for m in res["members"]], ["a", "c"])
            self.assertTrue(res["members"][0]["can_edit"])
            # One-click dispatch for unanswered message
            disp = app.act("test", sid, "dispatch", {"targets": ["all"]})
            self.assertEqual(disp["dispatched"], ["a", "c"])


    def test_sandwich_mentions_run_in_order(self):
        o = self.o
        seen = []

        def fake_run(agent, kind, prompt, system, cwd, **kw):
            seen.append((agent.name, kw.get("session_id"), prompt))
            n = sum(1 for who, _, _ in seen if who == agent.name)
            return TurnResult(True, f"{agent.name}-reply-{n}", f"sid-{agent.name}")

        with patch("agentchat.orchestrator.run_agent", side_effect=fake_run):
            o.chat_turns("@a 先分析 @b 给意见 @a 最后拍板")
            self.assertEqual([who for who, _, _ in seen], ["a", "b", "a"])
            # Second turn of `a` resumed its session, saw `b`'s reply, and got the handoff hint.
            self.assertEqual(seen[2][1], "sid-a")
            self.assertIn("b-reply-1", seen[2][2])
            self.assertIn("再次点名接力", seen[2][2])
            # Back-to-back duplicate mentions still collapse to one turn.
            seen.clear()
            o.chat_turns("@a @a 确认一下")
            self.assertEqual([who for who, _, _ in seen], ["a"])

    def test_claude_cache_tokens_trigger_reset_and_trace_accounting(self):
        from agentchat.trace import summarize_trace
        # Claude splits cache_read/cache_creation out of input_tokens; Codex includes cached_input_tokens in input_tokens.
        claude_u = {"input_tokens": 18, "cache_read_input_tokens": 35000,
                    "cache_creation_input_tokens": 2000, "output_tokens": 500}
        codex_u = {"input_tokens": 20000, "cached_input_tokens": 18000, "output_tokens": 300}
        self.assertEqual(memory.usage_tokens(claude_u), (37018, 500, 37518))
        self.assertEqual(memory.usage_tokens(codex_u), (20000, 300, 20300))

        o = self.o
        with patch("agentchat.orchestrator.run_agent", side_effect=[
            TurnResult(True, "first", "sid-claude", meta={"usage": claude_u}),
            TurnResult(True, "second", "sid-claude-2", meta={"usage": {"input_tokens": 100, "output_tokens": 40}}),
        ]) as runner:
            o.chat_turns("@a 第一轮读取大量缓存上下文")
            self.assertEqual(o.state.data["sessions"].get("a"), "sid-claude")
            o.chat_turns("@a 第二轮应触发上下文重置")
            # Because 37518 >= max(32000, 4096), session_id was reset before the second call.
            self.assertIsNone(runner.call_args.kwargs["session_id"])
            self.assertGreaterEqual(o.state.data["context"]["a"]["resets"], 1)

        tr = summarize_trace(o.dir)
        self.assertEqual(tr["input_tokens"], 37018 + 100)
        self.assertEqual(tr["total_tokens"], 37518 + 140)

    def test_chinese_terms_and_size_chars_exclude_hidden_results(self):
        toks = memory.terms("如果在这个项目里修改了缓存沙箱的配置")
        for expected in ("项目", "修改", "缓存", "沙箱", "配置"):
            self.assertIn(expected, toks)
        for noise in ("在", "了", "的", "里", "这个", "如果"):
            self.assertNotIn(noise, toks)

        o = self.o
        o.chat.append("a", "message", "简短结论",
                      actions=[{"tool": "Read", "input": "f.py", "result": "X" * 600} for _ in range(15)])
        raw_bytes = o.chat.path.stat().st_size
        self.assertGreater(raw_bytes, 9000)
        self.assertLess(o.chat.size_chars(), raw_bytes - 8500)

    def test_http_api_streaming_and_env_detect(self):
        import os, threading
        from http.server import BaseHTTPRequestHandler, HTTPServer
        from agentchat.config import AgentCfg
        from agentchat.http_backend import run_http_api
        from agentchat.webui import detect_environment, default_members

        received = {}

        class MockOpenAI(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                received["auth"] = self.headers.get("Authorization")
                received["body"] = json.loads(self.rfile.read(n))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for chunk in ("Hello ", "from BYOK!"):
                    line = "data: " + json.dumps({"choices": [{"delta": {"content": chunk}}]}) + "\n\n"
                    self.wfile.write(line.encode("utf-8"))
                self.wfile.write(b"data: [DONE]\n\n")

        srv = HTTPServer(("127.0.0.1", 0), MockOpenAI)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            previews = []
            live = lambda s: None
            live.preview = previews.append
            with patch.dict(os.environ, {"TEST_BYOK_KEY": "sk-unit-test"}):
                ag = AgentCfg(name="local", kind="chat_ro", cli="api", model="llama3.2",
                              api_base=f"http://127.0.0.1:{port}/v1", api_key_env="TEST_BYOK_KEY")
                res = run_http_api(ag, "chat_ro", "hi", "sys", self.root, live=live)
            self.assertTrue(res.ok, res.error)
            self.assertEqual(res.text, "Hello from BYOK!")
            self.assertEqual(received["auth"], "Bearer sk-unit-test")
            self.assertTrue(any("Hello" in p for p in previews))
        finally:
            srv.shutdown()
            srv.server_close()

        env = detect_environment(self.root)
        self.assertFalse(env["has_history"])
        self.assertTrue(any(c["id"] == "api" and c["available"] for c in env["clis"]))
        with patch("shutil.which", return_value=None):
            fallback = default_members(None)
            self.assertEqual(fallback[0]["cli"], "api")

    def test_sse_stream_and_static_assets(self):
        import threading, urllib.request
        from agentchat import webui

        app = App(self.root / "sse-home")
        app.data["projects"] = [dict(id="p1", name="demo", config=str(self.root / "config.toml"))]
        with patch.object(app, "_spawn"):
            sid = app.create_session("p1", {
                "goal": "hello sse",
                "overrides": {"mode": "chat", "members": [{"name": "a", "cli": "codex"}]},
            })["id"]
        srv = webui._ExclusiveServer(("127.0.0.1", 0), webui.make_handler(app, 0))
        port = srv.server_address[1]
        # Rebind handler with exact ephemeral port so Host check passes
        srv.RequestHandlerClass = webui.make_handler(app, port)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        hdr = {"Cookie": f"agentchat_next={app.token}"}
        try:
            for path, needle in (("/", b"/styles.css"), ("/styles.css", b"--accent"), ("/app.js", b"EventSource")):
                with urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers=hdr), timeout=5) as r:
                    self.assertEqual(r.status, 200)
                    self.assertIn(needle, r.read())
            with urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{port}/api/projects/p1/sessions/{sid}/stream?since=0", headers=hdr), timeout=5) as r:
                self.assertIn("text/event-stream", r.headers.get("Content-Type", ""))
                ev_line = r.readline().decode("utf-8")
                data_line = r.readline().decode("utf-8")
                self.assertEqual(ev_line.strip(), "event: update")
                self.assertTrue(data_line.startswith("data: "))
                payload = json.loads(data_line[6:])
                self.assertEqual(payload["meta"]["id"], sid)
        finally:
            srv.shutdown()
            srv.server_close()



