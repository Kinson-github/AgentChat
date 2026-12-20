"""Load and validate the TOML config."""
from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

KINDS = {"planner", "executor", "reviewer", "generic", "chat", "chat_ro"}
CLIS = {"claude", "codex", "agy", "api"}


@dataclass
class AgentCfg:
    name: str
    kind: str                      # planner | executor | reviewer | generic
    cli: str                       # claude | codex | agy | api
    model: str | None = None
    auth: str = "subscription"     # subscription | api_key
    api_key_env: str | None = None # env var that holds the key when auth = "api_key" or cli = "api"
    api_base: str | None = None    # OpenAI-compatible base URL when cli = "api" (e.g. Ollama / OpenAI / DeepSeek)
    web_search: bool = False
    allowed_bash: list[str] = field(default_factory=list)  # extra Claude Bash rule bodies, e.g. "python -m unittest *"
    explicit_only: bool = False
    instructions: str = ""         # extra role instructions (required for kind = generic)
    extra_args: list[str] = field(default_factory=list)    # appended verbatim to the CLI command
    timeout_sec: int = 1800
    codex_ignore_user_config: bool = True  # pass --ignore-user-config to codex (auth still read)
    codex_windows_sandbox: str | None = "unelevated"  # Windows only: mxc | elevated | unelevated


@dataclass
class Config:
    path: Path
    workspace: Path
    test_cmd: str | None
    test_timeout_sec: int
    agents: dict[str, AgentCfg]
    steps: list[str]
    on_reject_goto: str | None
    max_rounds: int
    reviewer_independent_pass: bool
    auto_commit: bool
    chat_dirname: str
    summarize_after_chars: int
    keep_recent: int
    summarizer: str
    max_evidence_chars: int
    claude_bin: str
    codex_bin: str
    checks: list[str] = field(default_factory=list)

    @property
    def chat_dir(self) -> Path:
        return self.workspace / self.chat_dirname


def _agent(name: str, d: dict) -> AgentCfg:
    known = set(AgentCfg.__dataclass_fields__) - {"name"}
    unknown = set(d) - known
    if unknown:
        raise ValueError(f"agents.{name}: unknown keys {sorted(unknown)}")
    a = AgentCfg(name=name, **d)
    if a.kind not in KINDS:
        raise ValueError(f"agents.{name}.kind must be one of {sorted(KINDS)}")
    if a.cli not in CLIS:
        raise ValueError(f"agents.{name}.cli must be one of {sorted(CLIS)}")
    if a.auth not in ("subscription", "api_key"):
        raise ValueError(f"agents.{name}.auth must be 'subscription' or 'api_key'")
    if a.auth == "api_key" and not a.api_key_env:
        raise ValueError(f"agents.{name}: auth = 'api_key' needs api_key_env (name of an env var)")
    if a.kind == "generic" and not a.instructions:
        raise ValueError(f"agents.{name}: kind = 'generic' needs instructions")
    return a


def load_config(path: str | Path) -> Config:
    path = Path(path).resolve()
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    ws = raw.get("workspace", {})
    flow = raw.get("flow", {})
    chat = raw.get("chat", {})
    bins = raw.get("bin", {})

    ws_dir = Path(ws.get("dir", ".")).expanduser()
    if not ws_dir.is_absolute():
        ws_dir = (path.parent / ws_dir).resolve()

    agents = {n: _agent(n, d) for n, d in raw.get("agents", {}).items()}
    if not agents:
        raise ValueError("config has no [agents.*] sections")

    steps = flow.get("steps") or []
    for s in steps:
        if s not in agents:
            raise ValueError(f"flow.steps references unknown agent '{s}'")
    goto = flow.get("on_reject_goto")
    if goto is not None and goto not in steps:
        raise ValueError("flow.on_reject_goto must be one of flow.steps")
    summarizer = chat.get("summarizer", steps[0] if steps else next(iter(agents)))
    if summarizer not in agents:
        raise ValueError("chat.summarizer must name an agent")

    raw_checks = ws.get("checks") or []
    if not isinstance(raw_checks, list):
        raise ValueError("workspace.checks must be a list of command strings")
    checks = [str(c).strip() for c in raw_checks if str(c).strip()]

    return Config(
        path=path,
        workspace=ws_dir,
        test_cmd=ws.get("test_cmd"),
        test_timeout_sec=int(ws.get("test_timeout_sec", 600)),
        agents=agents,
        steps=steps,
        on_reject_goto=goto,
        max_rounds=int(flow.get("max_rounds", 3)),
        reviewer_independent_pass=bool(flow.get("reviewer_independent_pass", True)),
        auto_commit=bool(flow.get("auto_commit", True)),
        chat_dirname=chat.get("dir", ".agentchat"),
        summarize_after_chars=int(chat.get("summarize_after_chars", 80_000)),
        keep_recent=int(chat.get("keep_recent", 6)),
        summarizer=summarizer,
        max_evidence_chars=int(chat.get("max_evidence_chars", 12_000)),
        claude_bin=bins.get("claude", "claude"),
        codex_bin=bins.get("codex", "codex"),
        checks=checks,
    )
