#!/usr/bin/env python3
"""Start the AgentChat desktop/web UI:  python ui.py [--port 8765] [--home DIR] [--browser|--no-browser]"""
import argparse
import os
import sys
from pathlib import Path


def main(argv=None):
    ap = argparse.ArgumentParser(description="Start the AgentChat UI")
    ap.add_argument("--port", type=int, default=8765, help="Local port to listen on (default: 8765)")
    ap.add_argument("--home", type=str, default=None, help="Data directory (default: ~/.agentchat or AGENTCHAT_HOME)")
    ap.add_argument("--no-browser", action="store_true", help="Start local server only without opening a window")
    ap.add_argument("--browser", action="store_true", help="Open in the default web browser instead of a native window")
    a = ap.parse_args(argv)

    if a.home:
        os.environ["AGENTCHAT_HOME"] = str(Path(a.home).expanduser())
    home = Path(os.environ.get("AGENTCHAT_HOME") or (Path.home() / ".agentchat"))

    if sys.stdout is None:  # started via pythonw: no console, log to <home>/ui.log
        home.mkdir(parents=True, exist_ok=True)
        sys.stdout = sys.stderr = open(home / "ui.log", "a", encoding="utf-8", buffering=1)

    import agentchat  # noqa: F401  (utf-8 console)
    from agentchat.webui import serve

    serve(a.port, open_browser=not a.no_browser, home=home, browser=a.browser)


if __name__ == "__main__":
    main()
