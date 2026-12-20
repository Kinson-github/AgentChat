"""Web UI guards that need no browser: translation coverage, icon sizing, language choice,
honest environment status, and a model list that never blocks the first paint."""
import json
import re
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from agentchat import web_locale, webui

WEB = web_locale.WEB
CJK = re.compile(r"[㐀-鿿]")
UI_FILES = ("index.html", "app.js", "library.js")


class TranslationTests(unittest.TestCase):
    def test_every_ui_string_has_an_english_entry(self):
        catalog = json.loads((WEB / "en.json").read_text(encoding="utf-8"))
        missing = sorted({m[0] for f in UI_FILES
                          for m in web_locale.TEXT.finditer((WEB / f).read_text(encoding="utf-8"))
                          if m[0] not in catalog})
        self.assertEqual(missing, [], "add these to agentchat/web/en.json")
        self.assertEqual([k for k, v in catalog.items() if CJK.search(v)], [])

    def test_english_build_has_no_chinese_left(self):
        for f in UI_FILES:
            out = web_locale.render(f, "en").decode("utf-8")
            left = [line.strip()[:80] for line in out.splitlines() if CJK.search(line)]
            self.assertEqual(left, [], f)

    def test_language_menu_choice_wins_else_system_language(self):
        with patch.object(web_locale, "system_locale", return_value="zh-CN"):
            self.assertEqual(web_locale.locale_from_cookie(""), "zh-CN")
            self.assertEqual(web_locale.locale_from_cookie("agentchat_locale=en"), "en")
        with patch.object(web_locale, "system_locale", return_value="en"):
            self.assertEqual(web_locale.locale_from_cookie("agentchat_locale=zh-CN"), "zh-CN")
            self.assertEqual(web_locale.locale_from_cookie("agentchat_locale=fr"), "en")
        self.assertIn(web_locale.system_locale(), ("en", "zh-CN"))


class MarkupTests(unittest.TestCase):
    def test_icons_carry_a_default_size(self):
        """An <svg> without width/height fills its container (a book icon once rendered at 808x808 px)."""
        js = (WEB / "app.js").read_text(encoding="utf-8")
        block = js[js.index("const ICON = {"):js.index("\n};", js.index("const ICON = {"))]
        unsized = [tag[:60] for tag in re.findall(r"<svg [^>]*>", block) if " width=" not in tag]
        self.assertEqual(unsized, [])


class EnvironmentTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        webui._probe_cache.update(ts=0.0, result={})

    def test_without_probe_nothing_claims_ready(self):
        env = webui.detect_environment(self.home)
        for c in env["clis"]:
            self.assertIn(c["status"], ("installed", "missing"), c)

    def test_probe_reports_sign_in_and_unreachable_endpoints(self):
        answers = {"claude": ("ready", "claude.ai"), "codex": ("needs_login", ""), "agy": ("error", "boom")}
        with patch("shutil.which", side_effect=lambda b: None if b == "agy" else f"/bin/{b}"), \
             patch.object(webui, "_probe_cli", side_effect=lambda cid: answers[cid]), \
             patch.dict("os.environ", {"AGENTCHAT_API_BASE": "http://127.0.0.1:9/v1"}, clear=False):
            env = webui.detect_environment(self.home, probe=True, force=True)
        st = {c["id"]: c["status"] for c in env["clis"]}
        self.assertEqual(st, {"claude": "ready", "agy": "missing", "codex": "needs_login", "api": "unreachable"})

    def test_local_endpoint_that_listens_is_ready(self):
        import socket
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        self.addCleanup(srv.close)
        port = srv.getsockname()[1]
        self.assertEqual(webui._probe_api(f"http://127.0.0.1:{port}/v1", False)[0], "ready")
        self.assertEqual(webui._probe_api("https://api.example.com/v1", False)[0], "needs_login")
        self.assertEqual(webui._probe_api("https://api.example.com/v1", True)[0], "ready")

    def test_model_list_never_blocks(self):
        slow = threading.Event()

        def fetch():
            slow.wait(2)
            return ["model-a", "model-b"]
        with patch("shutil.which", return_value="/bin/agy"), patch.object(webui, "_fetch_agy_models", side_effect=fetch):
            t = time.time()
            self.assertEqual(webui.agy_models(self.home), [])          # cold: answers at once
            self.assertLess(time.time() - t, 0.5)
            slow.set()
            for _ in range(50):
                if (self.home / "cache" / "agy_models.json").exists():
                    break
                time.sleep(0.05)
            self.assertEqual(webui.agy_models(self.home), ["model-a", "model-b"])   # then from the cache


if __name__ == "__main__":
    unittest.main()
