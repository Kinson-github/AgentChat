"""agentchat: a local multi-agent "group chat" harness over official coding-agent CLIs."""
import sys

__version__ = "0.1.0"

# Windows consoles often default to GBK/cp936; never crash on output.
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
