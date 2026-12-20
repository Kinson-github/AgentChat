"""Unified CLI entry point for AgentChat (`agentchat ui`, `agentchat doctor`, `agentchat run`, ...)."""
from __future__ import annotations

import argparse
import importlib.util
import os
import shutil
import sys
from pathlib import Path


def _doctor() -> int:
    print("AgentChat Environment Check\n" + "-" * 40)
    py_ok = sys.version_info >= (3, 11)
    print(f"  [{'OK' if py_ok else '!!'}] Python      : {sys.version.split()[0]} (requires >= 3.11)")

    git_bin = shutil.which("git")
    print(f"  [{'OK' if git_bin else '!!'}] git         : {git_bin or 'NOT FOUND (required for diff/checkpoints)'}")

    has_wv = importlib.util.find_spec("webview") is not None
    wv_msg = 'installed (native desktop window)' if has_wv else 'not installed (browser fallback; install with: pip install ".[desktop]")'
    print(f"  [{'OK' if has_wv else '--'}] pywebview   : {wv_msg}")

    clis = [
        ("claude", "Claude Code", "https://docs.anthropic.com/en/docs/claude-code"),
        ("codex", "Codex CLI", "npm i -g @openai/codex"),
        ("agy", "Antigravity", "https://antigravity.google"),
    ]
    found_any = False
    print("\nCoding CLIs (at least one recommended):")
    for binary, label, hint in clis:
        p = shutil.which(binary)
        if p:
            found_any = True
            print(f"  [OK] {label:<12}: {p}")
        else:
            print(f"  [--] {label:<12}: not found  ({hint})")

    print()
    if not py_ok or not git_bin:
        print("Status: Missing required prerequisites (Python 3.11+ and git).")
        return 1
    if not found_any:
        print("Status: Ready to launch UI, but no coding CLI was detected on PATH yet.")
        return 0
    print("Status: Ready! Run `agentchat ui` to launch AgentChat.")
    return 0


def _ui(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="agentchat ui", description="Start the AgentChat desktop/web UI")
    ap.add_argument("--port", type=int, default=8765, help="Local port to listen on (default: 8765)")
    ap.add_argument("--home", type=str, default=None, help="Data directory (default: ~/.agentchat or AGENTCHAT_HOME)")
    ap.add_argument("--no-browser", action="store_true", help="Start local server only without opening a window")
    ap.add_argument("--browser", action="store_true", help="Open in default web browser instead of native window")
    a = ap.parse_args(argv)
    if a.home:
        os.environ["AGENTCHAT_HOME"] = str(Path(a.home).expanduser())
    home = Path(os.environ.get("AGENTCHAT_HOME") or (Path.home() / ".agentchat"))
    from .webui import serve
    serve(a.port, open_browser=not a.no_browser, home=home, browser=a.browser)
    return 0


def main(argv: list[str] | None = None) -> None:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] == "ui":
        sys.exit(_ui(args[1:] if args and args[0] == "ui" else []))
    if args[0] == "doctor":
        sys.exit(_doctor())
    if args[0] in ("-h", "--help"):
        print(
            "usage: agentchat <command> [args]\n\n"
            "commands:\n"
            "  ui         Launch the desktop/web UI (default when no command given)\n"
            "  doctor     Check Python, git, pywebview, and installed coding CLIs\n"
            "  run        Start a multi-agent workflow session from CLI\n"
            "  chat       Send a message to a group-chat session\n"
            "  resume     Resume a paused or finished session\n"
            "  status     Show session progress and cursors\n"
            "  log        Print session chat transcript\n"
            "  check      Show effective permissions per configured agent\n"
        )
        return

    # Delegate remaining harness subcommands to harness.py
    root = Path(__file__).resolve().parents[1]
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    import harness
    old_argv = sys.argv
    try:
        sys.argv = ["agentchat", *args]
        harness.main()
    finally:
        sys.argv = old_argv


if __name__ == "__main__":
    main()
