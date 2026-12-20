"""Create a tiny demo workspace (demo_ws/) to try the harness on."""
import subprocess
from pathlib import Path

ws = Path(__file__).parent / "demo_ws"
if ws.exists():
    raise SystemExit(f"{ws} already exists; delete it yourself if you want a fresh demo.")
ws.mkdir()
(ws / "strutil.py").write_text('''"""Small string helpers."""


def word_count(text: str) -> int:
    """Number of whitespace-separated words."""
    return len(text.split())
''', encoding="utf-8")
(ws / "test_strutil.py").write_text('''import unittest

from strutil import word_count


class WordCountTest(unittest.TestCase):
    def test_basic(self):
        self.assertEqual(word_count("a b  c"), 3)

    def test_empty(self):
        self.assertEqual(word_count(""), 0)


if __name__ == "__main__":
    unittest.main()
''', encoding="utf-8")
subprocess.run(["git", "init", "-q"], cwd=ws, check=True)
for key, val in (("user.email", "agentchat@localhost"), ("user.name", "agentchat")):
    if subprocess.run(["git", "config", key], cwd=ws, capture_output=True).returncode != 0:
        subprocess.run(["git", "config", "--local", key, val], cwd=ws, check=True)
subprocess.run(["git", "add", "-A"], cwd=ws, check=True)
subprocess.run(["git", "commit", "-q", "-m", "demo: initial"], cwd=ws, check=True)
print(f"demo workspace ready: {ws}")
