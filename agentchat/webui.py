"""Local web UI server (stdlib only). Binds 127.0.0.1; the API needs a token cookie.

Each session runs as its own `python harness.py -s <sid> run|resume --auto` process, so the UI can be
closed/reopened without disturbing running agents. Control goes through the session inbox file.
"""
from __future__ import annotations

import ctypes
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import evidence as E, library, web_locale
from .backends import _child_env, _resolve, claude_permissions, codex_sandbox
from .chat import ChatLog, State
from .config import AgentCfg, load_config
from .sessions import chat_members, new_session, read_meta, session_dir, sessions_root, write_meta
from .trace import TraceLog, eval_session, summarize_trace

HARNESS_DIR = Path(__file__).resolve().parents[1]
WEB_DIR = Path(__file__).resolve().parent / "web"
LEGACY = "_main"   # the single-run chat that `harness.py run` without --session writes
# Claude Code has no local model list: aliases (always the latest of that family) + pinned full IDs.
CLAUDE_MODELS = ["opus", "sonnet", "haiku", "fable",
                 "claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5", "claude-fable-5-2"]

_NATIVE_WIN = None  # Active pywebview window when running in native desktop mode


def _alive(pid: int | None) -> bool:
    if not pid:
        return False
    if os.name == "nt":
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, int(pid))   # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
        k32.CloseHandle(h)
        return bool(ok) and code.value == 259          # STILL_ACTIVE
    try:
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False


def _kill_tree(pid: int) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)],
                       capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
    else:
        try:
            os.killpg(int(pid), signal.SIGTERM)
        except OSError:
            pass


def codex_models() -> list[str]:
    p = Path.home() / ".codex" / "models_cache.json"
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return [m["slug"] for m in data.get("models", []) if m.get("visibility") != "hide" and m.get("slug")]
    except Exception:
        return []


_NO_WINDOW = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
AGY_MODELS_TTL = 6 * 3600
_agy_refresh = threading.Lock()


def _fetch_agy_models() -> list[str] | None:
    """Ask the signed-in Antigravity CLI for its model IDs (takes ~2-3 s). None when it can't answer."""
    try:
        result = subprocess.run(
            [_resolve("agy"), "models"], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=15,
            env=_child_env(AgentCfg(name="agy", kind="chat_ro", cli="agy")), creationflags=_NO_WINDOW,
        )
    except (OSError, RuntimeError, subprocess.TimeoutExpired):
        return None
    if result.returncode:
        return None
    models = []
    for line in result.stdout.splitlines():
        slug, separator, label = line.strip().partition("\t")
        if separator and label.strip() and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", slug):
            models.append(slug)
    return list(dict.fromkeys(models))


def agy_models(home: Path) -> list[str]:
    """Never blocks a request: answer from the on-disk cache and refresh it in the background when stale."""
    cache = home / "cache" / "agy_models.json"
    try:
        data = json.loads(cache.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if time.time() - float(data.get("ts") or 0) > AGY_MODELS_TTL:
        refresh_agy_models(home)
    return [m for m in data.get("models") or [] if isinstance(m, str)]


def refresh_agy_models(home: Path) -> None:
    import shutil
    if not shutil.which("agy") or not _agy_refresh.acquire(blocking=False):
        return

    def work():
        try:
            models = _fetch_agy_models()
            if models is not None:
                cache = home / "cache" / "agy_models.json"
                cache.parent.mkdir(parents=True, exist_ok=True)
                tmp = cache.with_suffix(".tmp")
                tmp.write_text(json.dumps({"ts": time.time(), "models": models}), encoding="utf-8")
                os.replace(tmp, cache)
        finally:
            _agy_refresh.release()
    threading.Thread(target=work, name="agy-models", daemon=True).start()


API_MODELS = ["gpt-4o-mini", "gpt-4o", "deepseek-chat", "llama3.2", "qwen2.5-coder"]


def _probe_cli(cid: str) -> tuple[str, str]:
    """Ask the CLI itself whether it is signed in. Uses each CLI's own status command; never reads token files.
    Returns (status, detail): ready | needs_login | error."""
    cmds = {"claude": ["auth", "status"], "codex": ["login", "status"], "agy": ["models"]}
    try:
        r = subprocess.run([_resolve(cid), *cmds[cid]], capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=20, stdin=subprocess.DEVNULL, creationflags=_NO_WINDOW,
                           env=_child_env(AgentCfg(name=cid, kind="chat_ro", cli=cid)))
    except subprocess.TimeoutExpired:
        return "error", "timeout"
    except (OSError, RuntimeError) as e:
        return "error", str(e)[:120]
    out = (r.stdout + "\n" + r.stderr).strip()
    if cid == "claude":
        try:
            info = json.loads(r.stdout)
        except ValueError:
            info = {}
        if info.get("loggedIn") is True:
            return "ready", str(info.get("authMethod") or "")
        return ("needs_login", "") if r.returncode == 0 or "loggedIn" in out else ("error", out[-160:])
    if r.returncode == 0:
        return "ready", out.splitlines()[-1][:80] if cid == "codex" and out else ""
    return ("needs_login", "") if re.search(r"not logged in|log ?in|sign ?in|auth", out, re.I) else ("error", out[-160:])


def _probe_api(base: str, has_key: bool) -> tuple[str, str]:
    """Local endpoints (Ollama): is anything listening? Remote endpoints aren't called — a key is all we can check."""
    import socket
    u = urlparse(base)
    host, port = u.hostname or "", u.port or (443 if u.scheme == "https" else 80)
    if host not in ("127.0.0.1", "localhost", "::1"):
        return ("ready", "key set") if has_key else ("needs_login", "no key")
    try:
        with socket.create_connection((host, port), timeout=1.5):
            return "ready", ""
    except OSError:
        return "unreachable", f"{host}:{port}"


_probe_cache: dict = {"ts": 0.0, "result": {}}


def detect_environment(home: Path, probe: bool = False, force: bool = False) -> dict:
    """Detect installed coding CLIs, prerequisites, and optional local history DB.
    Each CLI gets a `status`: missing | installed (not verified) | ready | needs_login | unreachable | error.
    probe=True actually asks every CLI whether it is signed in (in parallel, cached for a minute)."""
    import importlib.util
    import shutil
    from concurrent.futures import ThreadPoolExecutor

    cli_specs = [
        ("claude", "Claude Code", "claude", "npm i -g @anthropic-ai/claude-code"),
        ("agy", "Antigravity", "agy", "https://antigravity.google"),
        ("codex", "Codex CLI", "codex", "npm i -g @openai/codex"),
    ]
    has_key = bool(os.environ.get("AGENTCHAT_API_KEY") or os.environ.get("OPENAI_API_KEY"))
    api_base = os.environ.get("AGENTCHAT_API_BASE") or ("https://api.openai.com/v1" if has_key else "http://127.0.0.1:11434/v1")
    clis = []
    for cid, label, binary, hint in cli_specs:
        found = shutil.which(binary)
        clis.append({
            "id": cid, "label": label, "binary": binary, "status": "installed" if found else "missing",
            "available": bool(found), "path": found or "", "install_hint": hint,
        })
    clis.append({
        "id": "api", "label": "API / Ollama (BYOK)", "binary": "http", "status": "installed",
        "available": True,   # an endpoint is configured (or the Ollama default); `status` says whether it answers
        "path": api_base,
        "install_hint": "OPENAI_API_KEY / AGENTCHAT_API_BASE / Ollama",
    })
    if probe:
        fresh = not force and time.time() - _probe_cache["ts"] < 60
        if not fresh:
            todo = {c["id"]: c for c in clis if c["status"] != "missing"}
            with ThreadPoolExecutor(max_workers=4) as pool:
                futs = {cid: pool.submit(_probe_api, api_base, has_key) if cid == "api" else pool.submit(_probe_cli, cid)
                        for cid in todo}
                _probe_cache.update(ts=time.time(), result={cid: f.result() for cid, f in futs.items()})
        for c in clis:
            if c["id"] in _probe_cache["result"] and c["status"] != "missing":
                c["status"], c["detail"] = _probe_cache["result"][c["id"]]
    git_path = shutil.which("git")
    return {
        "python": {"version": sys.version.split()[0], "ok": sys.version_info >= (3, 11)},
        "git": {"available": bool(git_path), "path": git_path or ""},
        "pywebview": {"available": importlib.util.find_spec("webview") is not None},
        "has_history": (home / "history.sqlite").exists(),
        "clis": clis,
    }


def default_members(cfg) -> list[dict]:
    """Auto-detect installed CLIs and build default members with web search & editing enabled."""
    import shutil

    candidates = [
        ("claude", {'name': 'Claude', 'cli': 'claude', 'model': '', 'can_edit': True, 'web_search': True, 'explicit_only': False}),
        ("agy", {"name": "Gemini", "cli": "agy", "model": "", "web_search": True, "can_edit": True}),
        ("codex", {"name": "GPT", "cli": "codex", "model": "", "web_search": True, "can_edit": True}),
    ]
    available = [m for binary, m in candidates if shutil.which(binary)]
    if available:
        return available
    return [{"name": "assistant", "cli": "api", "model": "", "web_search": False, "can_edit": False}]


class SessionActiveError(ValueError):
    pass


class App:
    def __init__(self, home: Path):
        self.home = home
        home.mkdir(parents=True, exist_ok=True)
        self.app_file = home / "app.json"
        tok = home / "token"
        if not tok.exists():
            tok.write_text(secrets.token_urlsafe(24), encoding="utf-8")
        self.token = tok.read_text(encoding="utf-8").strip()
        self.lock = threading.RLock()
        self.logs = {}
        self.procs: dict[str, subprocess.Popen] = {}
        self.data = {"projects": []}
        if self.app_file.exists():
            self.data.update(json.loads(self.app_file.read_text(encoding="utf-8")))
        # Seed the example project on first launch only: a list the user emptied on purpose stays empty.
        if not self.app_file.exists() and (HARNESS_DIR / "config.toml").exists():
            try:
                self.add_project({"path": str(HARNESS_DIR / "config.toml")})
            except Exception:
                pass

    def limits(self, seen: dict | None = None) -> dict:
        """Newest subscription-quota reading per CLI across every chat, kept in <home>/limits.json.
        Quota belongs to the account, so a reading taken in one chat is the best answer in all of them."""
        path = self.home / "limits.json"
        with self.lock:
            try:
                best = json.loads(path.read_text(encoding="utf-8"))
                best = best if isinstance(best, dict) else {}
            except (OSError, ValueError):
                best = {}
            changed = False
            for cli, v in (seen or {}).items():
                if isinstance(v, dict) and (v.get("at") or 0) > ((best.get(cli) or {}).get("at") or 0):
                    best[cli] = v
                    changed = True
            if changed:
                tmp = path.with_suffix(".tmp")
                tmp.write_text(json.dumps(best), encoding="utf-8")
                os.replace(tmp, path)
            return best

    def save(self) -> None:
        tmp = self.app_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.app_file)

    # ------------------------------------------------------------------ projects
    def project(self, pid: str) -> dict:
        for p in self.data["projects"]:
            if p["id"] == pid:
                return p
        raise KeyError("no such project")

    def cfg(self, pid: str):
        return load_config(self.project(pid)["config"])

    def add_project(self, body: dict) -> dict:
        raw = Path(os.path.expanduser(body.get("path", "").strip().strip('"')))
        if not raw.is_absolute():
            raise ValueError("请填写绝对路径")
        if raw.is_file() and raw.suffix == ".toml":
            config = raw
        elif raw.is_dir():
            config = next((c for c in (raw / "agentchat.toml", raw / ".agentchat" / "config.toml") if c.exists()), None)
            if config is None:
                if not E.is_repo(raw) and not body.get("init_git"):
                    raise ValueError("这个目录还不是 git 仓库。勾选「初始化 git」后,第一次运行会把现有文件提交为基线。")
                config = raw / ".agentchat" / "config.toml"
                config.parent.mkdir(parents=True, exist_ok=True)
                config.write_text(self._template(body.get("test_cmd", "")), encoding="utf-8")
        else:
            raise ValueError("路径不存在")
        cfg = load_config(config)
        E.ensure_exclude(cfg.workspace, cfg.chat_dirname)
        with self.lock:
            for p in self.data["projects"]:
                if Path(p["config"]) == config.resolve():
                    return p
            p = {"id": secrets.token_hex(4), "name": body.get("name") or cfg.workspace.name,
                 "config": str(config.resolve()), "pinned": False, "added": datetime.now().isoformat(timespec="seconds")}
            self.data["projects"].append(p)
            self.save()
            return p

    @staticmethod
    def pick_folder(start: str = "") -> dict:
        """Open a modern native OS folder dialog (WebView2 / Win11 Explorer dialog first, Tk fallback)."""
        start = start if start and Path(start).is_dir() else str(Path.home())
        path = ""
        if _NATIVE_WIN is not None:
            try:
                import webview
                dlg_type = getattr(getattr(webview, "FileDialog", None), "FOLDER",
                                   getattr(webview, "FOLDER_DIALOG", 20))
                res = _NATIVE_WIN.create_file_dialog(dlg_type, directory=start)
                if isinstance(res, (list, tuple)):
                    path = res[0] if res else ""
                elif isinstance(res, str):
                    path = res
            except Exception as error:
                raise RuntimeError("Folder picker could not open") from error
        elif os.name == "nt":
            # Modern Windows 10/11 Explorer folder picker via .NET AutoUpgradeEnabled FolderBrowserDialog
            quoted_start = "'" + start.replace("'", "''") + "'"
            ps = (
                "$ErrorActionPreference = 'Stop'; "
                "Add-Type -AssemblyName System.Windows.Forms; "
                "[System.Windows.Forms.Application]::EnableVisualStyles(); "
                "$d = New-Object System.Windows.Forms.FolderBrowserDialog; "
                "$d.Description = '选择一个文件夹作为 AgentChat 项目工作区'; "
                "$d.UseDescriptionForTitle = $true; "
                "$d.AutoUpgradeEnabled = $true; "
                f"$d.SelectedPath = {quoted_start}; "
                "$owner = New-Object System.Windows.Forms.Form; "
                "$owner.TopMost = $true; $owner.ShowInTaskbar = $false; $owner.Opacity = 0; "
                "try { $owner.Show(); $owner.Activate(); "
                "if ($d.ShowDialog($owner) -eq [System.Windows.Forms.DialogResult]::OK) { "
                "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false); "
                "Write-Output $d.SelectedPath } } finally { $owner.Dispose(); $d.Dispose() }"
            )
            r = subprocess.run(["powershell", "-NoProfile", "-STA", "-Command", ps],
                               capture_output=True, timeout=600, creationflags=0x08000000)
            if r.returncode:
                raise RuntimeError("Windows folder picker could not open")
            path = r.stdout.decode("utf-8-sig", "replace").strip()
        elif sys.platform == "darwin":
            script = f'POSIX path of (choose folder with prompt "Select a project folder for AgentChat" default location POSIX file {json.dumps(start)})'
            r = subprocess.run(["osascript", "-e", script], capture_output=True, timeout=600)
            if r.returncode == 0:
                path = r.stdout.decode("utf-8", "replace").strip()
            else:
                path = ""
        else:
            import shutil
            if shutil.which("zenity"):
                r = subprocess.run(["zenity", "--file-selection", "--directory", f"--filename={start}/",
                                    "--title=Select a project folder"], capture_output=True, timeout=600)
                path = r.stdout.decode("utf-8", "replace").strip() if r.returncode == 0 else ""
            elif shutil.which("kdialog"):
                r = subprocess.run(["kdialog", "--getexistingdirectory", start], capture_output=True, timeout=600)
                path = r.stdout.decode("utf-8", "replace").strip() if r.returncode == 0 else ""
            else:
                code = ("import sys,tkinter as tk\n"
                        "from tkinter import filedialog\n"
                        "r=tk.Tk();r.withdraw();r.attributes('-topmost',True)\n"
                        "p=filedialog.askdirectory(parent=r,title='选择一个文件夹作为项目',initialdir=sys.argv[1] or None,mustexist=True)\n"
                        "sys.stdout.buffer.write((p or '').encode('utf-8'))")
                r = subprocess.run([sys.executable, "-c", code, start], capture_output=True, timeout=600)
                if r.returncode:
                    raise RuntimeError("Folder picker could not open")
                path = r.stdout.decode("utf-8", "replace").strip()
        if not path:
            return {"path": None}
        path = str(Path(path).resolve())
        return {"path": path, "is_repo": E.is_repo(Path(path)),
                "has_config": any((Path(path) / c).exists() for c in ("agentchat.toml", ".agentchat/config.toml"))}

    @staticmethod
    def _template(test_cmd: str) -> str:
        t = (HARNESS_DIR / "config.example.toml").read_text(encoding="utf-8")
        t = re.sub(r'^dir = .*$', 'dir = ".."                         # 配置文件在 <项目>/.agentchat/ 下', t, count=1, flags=re.M)
        if test_cmd.strip():
            t = re.sub(r'^test_cmd = .*$', f'test_cmd = {json.dumps(test_cmd.strip(), ensure_ascii=False)}', t, count=1, flags=re.M)
        else:
            t = re.sub(r'^test_cmd = .*$', '# test_cmd = "python -m pytest -q"', t, count=1, flags=re.M)
        return t

    def update_project(self, pid: str, body: dict) -> dict:
        with self.lock:
            p = self.project(pid)
            if "pinned" in body:
                p["pinned"] = bool(body["pinned"])
            if body.get("name"):
                p["name"] = str(body["name"])[:80]
            if body.get("remove"):
                self.data["projects"].remove(p)
            self.save()
            return p

    def project_info(self, pid: str) -> dict:
        cfg = self.cfg(pid)
        agents = []
        for a in cfg.agents.values():
            perms = {}
            if a.cli == "claude":
                tools, allow = claude_permissions(a, a.kind, cfg.test_cmd, checks=cfg.checks)
                perms = {"tools": tools, "allow": allow}
            else:
                perms = {"sandbox": codex_sandbox(a.kind), "web_search": a.web_search}
            agents.append({"name": a.name, "kind": a.kind, "cli": a.cli, "model": a.model,
                           "web_search": a.web_search, "auth": a.auth, "perms": perms})
        return {"workspace": str(cfg.workspace), "config": str(cfg.path), "test_cmd": cfg.test_cmd,
                "checks": cfg.checks,
                "steps": cfg.steps, "on_reject_goto": cfg.on_reject_goto, "max_rounds": cfg.max_rounds,
                "reviewer_independent_pass": cfg.reviewer_independent_pass, "agents": agents,
                "is_repo": E.is_repo(cfg.workspace),
                "models": {"claude": CLAUDE_MODELS, "codex": codex_models(), "agy": agy_models(self.home), "api": API_MODELS},
                "chat_members": default_members(cfg)}

    # ------------------------------------------------------------------ sessions
    def _sdir(self, cfg, sid: str) -> Path:
        return cfg.chat_dir if sid == LEGACY else session_dir(cfg, sid)

    def _meta(self, cfg, sid: str) -> dict:
        d = self._sdir(cfg, sid)
        if sid == LEGACY:
            st = State(d / "state.json").data.get("run") or {}
            mf = d / "legacy_meta.json"
            extra = json.loads(mf.read_text(encoding="utf-8")) if mf.exists() else {}
            created = datetime.fromtimestamp((d / "chat.jsonl").stat().st_ctime).isoformat(timespec="seconds")
            return {"id": LEGACY, "title": (st.get("task") or "命令行运行").splitlines()[0][:60],
                    "goal": st.get("task", ""), "criteria": "", "overrides": {}, "created": created,
                    "pinned": False, "archived": False, "pid": None, "legacy": True, **extra}
        return read_meta(d)

    def _write_meta(self, cfg, sid: str, meta: dict) -> None:
        d = self._sdir(cfg, sid)
        if sid == LEGACY:
            keep = {k: meta[k] for k in ("title", "pinned", "archived", "pid") if k in meta}
            (d / "legacy_meta.json").write_text(json.dumps(keep, ensure_ascii=False), encoding="utf-8")
        else:
            write_meta(d, meta)

    def _status(self, meta: dict, run: dict | None) -> str:
        alive = self._proc_alive(meta)
        st = (run or {}).get("status") or ("starting" if alive else "new")
        if st in ("running", "sleeping") and not alive:
            return "stopped"
        if alive and st in ("idle","new","done","stopped"):
            return "starting"
        if st == "running" and (run or {}).get("waiting"):
            return "waiting"
        return st

    def _proc_alive(self, meta: dict) -> bool:
        p = self.procs.get(meta["id"])
        if p is not None:
            return p.poll() is None
        return _alive(meta.get("pid"))

    def list_sessions(self, pid: str) -> list[dict]:
        cfg = self.cfg(pid)
        out = []
        dirs = [(LEGACY, cfg.chat_dir)] if (cfg.chat_dir / "chat.jsonl").exists() else []
        root = sessions_root(cfg)
        if root.exists():
            dirs += [(d.name, d) for d in root.iterdir() if (d / "session.json").exists()]
        for sid, d in dirs:
            try:
                meta = self._meta(cfg, sid)
            except Exception:
                continue
            run = State(d / "state.json").data.get("run") if (d / "state.json").exists() else None
            chat = d / "chat.jsonl"
            updated = datetime.fromtimestamp(chat.stat().st_mtime if chat.exists() else (d / "session.json" if sid != LEGACY else chat).stat().st_mtime)
            out.append({"id": sid, "title": meta["title"], "pinned": meta.get("pinned", False),
                        "archived": meta.get("archived", False), "status": self._status(meta, run),
                        "updated": updated.isoformat(timespec="seconds"), "created": meta.get("created"),
                        "mode": (meta.get("overrides") or {}).get("mode") or "flow",
                        "rejections": (run or {}).get("rejections", 0), "cycle": (run or {}).get("cycle", 1)})
        out.sort(key=lambda s: s["updated"], reverse=True)
        return out

    def tree(self) -> dict:
        projects = []
        for p in self.data["projects"]:
            try:
                sessions = self.list_sessions(p["id"])
                err = None
            except Exception as e:  # config missing / invalid
                sessions, err = [], str(e)
            projects.append({**p, "sessions": sessions, "error": err})
        return {"projects": projects}

    def create_session(self, pid: str, body: dict) -> dict:
        cfg = self.cfg(pid)
        goal = (body.get("goal") or "").strip()
        if not goal:
            raise ValueError("目标不能为空")
        if body.get("force_stop"):
            for s in self.list_sessions(pid):
                if s["status"] in ("running", "waiting", "sleeping", "starting"):
                    self.act(pid, s["id"], "stop", {})
        self._ensure_idle(pid)
        ov = body.get("overrides") or {}
        if ov.get("mode") == "chat":
            members = chat_members(ov)
            if not members:
                raise ValueError("群聊至少要有一位成员(名字用英文字母开头)")
            ov = {"mode": "chat", "members": members,
                  "chat_default": "none" if ov.get("chat_default") == "none" else "all"}
            sid = new_session(cfg, goal, "", ov, body.get("title"))
            targets = body.get("targets") if isinstance(body.get("targets"), list) else None
            spawn_args = ["chat", "-m", goal]
            if targets:
                spawn_args += ["--targets", json.dumps([str(x) for x in targets], ensure_ascii=False)]
            self._spawn(pid, sid, spawn_args)
            return {"id": sid}
        sid = new_session(cfg, goal, body.get("criteria", ""), ov, body.get("title"))
        self._spawn(pid, sid, ["run"])
        return {"id": sid}

    def _ensure_idle(self, pid: str, except_sid: str | None = None) -> None:
        for s in self.list_sessions(pid):
            if s["id"] != except_sid and s["status"] in ("running", "waiting", "sleeping", "starting"):
                raise SessionActiveError(f"这个项目里已有会话在运行(「{s['title']}」)。可先进入该会话停止，或点击「停止旧会话并启动」。")

    def _spawn(self, pid: str, sid: str, args: list[str]) -> None:
        cfg = self.cfg(pid)
        d = self._sdir(cfg, sid)
        fresh = args[0] == "chat" and "-m" in args
        if fresh:
            message = args[args.index("-m") + 1]
            quote = json.loads(args[args.index("--quote") + 1]) if "--quote" in args else None
            targets = json.loads(args[args.index("--targets") + 1]) if "--targets" in args else None
            payload = dict(text=message, quote=quote)
            if targets:
                payload["targets"] = targets
            self._inbox(cfg, sid, json.dumps(payload, ensure_ascii=False))
            args = ["chat", "--fresh-queue"]
        cmd = [sys.executable, str(HARNESS_DIR / "harness.py"), "-c", str(cfg.path)]
        cmd += [args[0]] + (["-s", sid] if sid != LEGACY else []) + ["--auto"] + args[1:]
        log = open(d / "run.log", "a", encoding="utf-8")
        log.write(f"\n===== {datetime.now().isoformat(timespec='seconds')} {' '.join(args[:1])} =====\n")
        log.flush()
        kw = {}
        if os.name == "nt":
            kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | 0x08000000  # CREATE_NO_WINDOW
        else:
            kw["start_new_session"] = True
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
        p = subprocess.Popen(cmd, cwd=HARNESS_DIR, stdout=log, stderr=subprocess.STDOUT,
                             stdin=subprocess.DEVNULL, env=env, **kw)
        log.close()
        self.procs[sid] = p
        meta = self._meta(cfg, sid)
        meta["pid"] = p.pid
        self._write_meta(cfg, sid, meta)
        if args[0]=="chat":
            def finish_queue():
                # Handle messages accepted between the worker's final drain and process exit.
                if p.wait()!=0:
                    return
                with self.lock:
                    if self.procs.get(sid) is p and (d/"inbox.txt").exists():
                        self._ensure_idle(pid,sid)
                        self._spawn(pid,sid,["chat"])
            threading.Thread(target=finish_queue,daemon=True).start()

    def session(self, pid: str, sid: str, since: int) -> dict:
        cfg = self.cfg(pid)
        d = self._sdir(cfg, sid)
        meta = self._meta(cfg, sid)
        st = State(d / "state.json")
        run = st.data.get("run")
        with self.lock:
            if d not in self.logs:
                if len(self.logs)>=12:
                    self.logs.pop(next(iter(self.logs)))
                self.logs[d] = ChatLog(d, st)
            records = [r for r in self.logs[d].records() if r["id"] > since or (since == 0)]
        if since:
            records = [r for r in records if not r.get("carried_over")]
        archives = sorted((d / "archive").glob("chat.*.jsonl")) if (d / "archive").exists() else []
        log_tail = ""
        if (d / "run.log").exists():
            log_tail = (d / "run.log").read_text(encoding="utf-8", errors="replace")[-3000:]
        ov = meta.get("overrides") or {}
        return {"meta": meta, "context": st.data.get("context",{}), "limits": self.limits(st.data.get("limits")), "note": st.data.get("shared_note",""), "run": run, "status": self._status(meta, run), "records": records,
                "sessions": st.data.get("sessions", {}), "archives": len(archives),
                "settings": {"max_rounds": ov.get("max_rounds") or cfg.max_rounds,
                             "steps": ov.get("steps") or cfg.steps, "loop": ov.get("loop") or {},
                             "step_mode": bool(ov.get("step_mode")),
                             "mode": ov.get("mode") or "flow", "members": chat_members(ov),
                             "chat_default": "none" if ov.get("chat_default") == "none" else "all"},
                "log_tail": log_tail}

    def archived_records(self, pid: str, sid: str) -> list[dict]:
        cfg = self.cfg(pid)
        d = self._sdir(cfg, sid) / "archive"
        out = []
        for f in sorted(d.glob("chat.*.jsonl")) if d.exists() else []:
            out += [json.loads(l) for l in f.read_text(encoding="utf-8").splitlines() if l.strip()]
        return out

    def _inbox(self, cfg, sid: str, line: str) -> None:
        with open(self._sdir(cfg, sid) / "inbox.txt", "a", encoding="utf-8") as f:
            f.write(line + "\n")

    def _move_session(self, cfg, sid: str, *, restore: bool) -> dict:
        # The legacy CLI session shares the project state directory with other sessions.
        if sid == LEGACY:
            raise ValueError("命令行会话只支持归档")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", sid):
            raise ValueError("Invalid session ID")
        current = session_dir(cfg, sid)
        trash = cfg.chat_dir / "deleted-sessions"
        root = cfg.chat_dir.resolve()
        for directory in (current, trash):
            if directory.resolve() != root / directory.relative_to(cfg.chat_dir):
                raise ValueError("Invalid session storage path")
        deleted = trash / sid
        if deleted.resolve() != root / "deleted-sessions" / sid:
            raise ValueError("Invalid deleted session path")
        source, target = (deleted, current) if restore else (current, deleted)
        if target.exists():
            if not source.exists() and (target / "session.json").is_file():
                return {"ok": True}
            raise ValueError("同名会话已存在")
        if not (source / "session.json").is_file():
            raise ValueError("未找到会话")
        if not restore and self._proc_alive(read_meta(source)):
            raise ValueError("请先停止会话再删除")
        target.parent.mkdir(exist_ok=True)
        try:
            source.rename(target)
        except OSError as error:
            raise ValueError("会话暂时无法移动，请稍后重试") from error
        self.logs.pop(current, None)
        self.procs.pop(sid, None)
        return {"ok": True}

    def act(self, pid: str, sid: str, action: str, body: dict) -> dict:
        cfg = self.cfg(pid)
        if action in ("delete", "restore-deleted"):
            with self.lock:
                return self._move_session(cfg, sid, restore=action == "restore-deleted")
        d = self._sdir(cfg, sid)
        meta = self._meta(cfg, sid)
        run = State(d / "state.json").data.get("run")
        status = self._status(meta, run)
        live = status in ("running", "waiting", "sleeping", "starting")
        text = (body.get("text") or "").strip()
        if action == "members":
            ov = meta.get("overrides") or {}
            if ov.get("mode") != "chat" or sid == LEGACY:
                raise ValueError("此操作仅适用于群聊")
            if live or self._proc_alive(meta):
                raise ValueError("请等当前轮次完成后调整成员配置")
            old_map = {m["name"]: m for m in chat_members(ov)}
            if "members" in body:
                updated = chat_members({"members": body.get("members")})
                if not updated:
                    raise ValueError("至少需要保留一位有效成员（英文名开头）")
                ov["members"] = updated
            else:
                updated = list(old_map.values())
            if body.get("chat_default") in ("none", "all"):
                ov["chat_default"] = body["chat_default"]
            new_map = {m["name"]: m for m in updated}
            changed_names = set(old_map) ^ set(new_map)
            for name, nm in new_map.items():
                om = old_map.get(name)
                if om and any(om.get(k) != nm.get(k) for k in ("cli", "model", "can_edit", "web_search")):
                    changed_names.add(name)
            if changed_names:
                st = State(d / "state.json")
                for who in changed_names:
                    for field in ("cursors", "sessions", "profiles", "context"):
                        st.data.get(field, {}).pop(who, None)
                st.save()
            meta["overrides"] = ov
            self._write_meta(cfg, sid, meta)
            return {"members": chat_members(ov), "chat_default": ov.get("chat_default", "none")}
        if action == "dispatch":
            ov = meta.get("overrides") or {}
            if ov.get("mode") != "chat" or sid == LEGACY:
                raise ValueError("此操作仅适用于群聊")
            raw_targets = body.get("targets") if isinstance(body.get("targets"), list) else []
            mems = chat_members(ov)
            names = [m["name"] for m in mems]
            if "all" in raw_targets:
                resolved = names
            else:
                resolved = [str(t) for t in dict.fromkeys(raw_targets) if str(t) in names]
            if not resolved:
                raise ValueError("请选择至少一位回复成员")
            if live:
                raise ValueError("当前已有成员正在回复，请稍候或直接发消息排队")
            self._ensure_idle(pid, sid)
            st = State(d / "state.json")
            run_obj = st.data.get("run") or {"task": "", "mode": "chat"}
            run_obj["pending"] = resolved
            run_obj["status"] = "running"
            st.data["run"] = run_obj
            st.save()
            self._spawn(pid, sid, ["chat"])
            return {"dispatched": resolved}
        if action == "permissions":
            ov = meta.get("overrides") or {}
            if ov.get("mode") != "chat" or sid == LEGACY:
                raise ValueError("此操作仅适用于群聊")
            if live or self._proc_alive(meta):
                raise ValueError("请等当前轮次完成后修改权限")
            who = body.get("member")
            member = next((m for m in ov["members"] if m["name"]==who),None)
            if member is None or type(body.get("can_edit")) is not bool:
                raise ValueError("成员或权限参数无效")
            if member.get("can_edit",True)!=body["can_edit"]:
                member["can_edit"]=body["can_edit"]
                st=State(d/"state.json")
                for field in ("cursors","sessions","profiles","context"):
                    st.data.get(field,{}).pop(who,None)
                st.save()
                self._write_meta(cfg,sid,meta)
            return {"members":chat_members(ov)}
        if action == "compact":
            if live or self._proc_alive(meta):
                raise ValueError("请等当前轮次完成")
            st = State(d/"state.json")
            st.data.update(sessions={},cursors={},force_compact=list(
                m["name"] for m in chat_members(meta.get("overrides") or {})) or list(cfg.agents))
            st.save()
            return {"ok":True}
        if action == "note":
            if live or self._proc_alive(meta):
                raise ValueError("等当前发言结束后再修改共享约束")
            if len(text)>1600: raise ValueError("最多 1600 字")
            st = State(d/"state.json")
            st.data.update(shared_note=text,sessions={},cursors={})
            st.save()
            return {"ok":True}
        if action == "message":
            if not text:
                raise ValueError("消息为空")
            q = body.get("quote")
            quote = None
            if isinstance(q, dict) and isinstance(q.get("id"), int):
                quote = {"id": q["id"], "role": str(q.get("role") or "")[:40], "excerpt": str(q.get("excerpt") or "")[:600]}
            targets = [str(x) for x in body["targets"]] if isinstance(body.get("targets"), list) and body["targets"] else None
            if live:
                payload = {"text": text.replace("\r", ""), "quote": quote}
                if targets:
                    payload["targets"] = targets
                self._inbox(cfg, sid, json.dumps(payload, ensure_ascii=False))
                return {"queued": True}
            if status == "new":
                raise ValueError("会话还没开始")
            self._ensure_idle(pid, sid)
            if (meta.get("overrides") or {}).get("mode") == "chat":
                spawn_args = ["chat", "-m", text]
                if quote:
                    spawn_args += ["--quote", json.dumps(quote, ensure_ascii=False)]
                if targets:
                    spawn_args += ["--targets", json.dumps(targets, ensure_ascii=False)]
                self._spawn(pid, sid, spawn_args)
                return {"resumed": True}
            self._spawn(pid, sid, ["resume", "-m", text] + (["--quote", json.dumps(quote, ensure_ascii=False)] if quote else []))
            return {"resumed": True}
        if action == "continue" and (meta.get("overrides") or {}).get("mode")=="chat":
            if live: return {"ok":True}
            self._ensure_idle(pid,sid)
            self._spawn(pid,sid,["chat"]+(["-m",text] if text else []))
            return {"resumed":True}
        if action == "continue":
            if live:
                self._inbox(cfg, sid, "/continue")
                return {"ok": True}
            self._ensure_idle(pid, sid)
            if status == "done":
                raise ValueError("会话已结束;发一条跟进消息即可继续")
            extra = ["--rollback"] if body.get("rollback") else []
            self._spawn(pid, sid, ["resume"] + extra + (["-m", text] if text else []))
            return {"resumed": True}
        if action == "pause":
            if live:
                self._inbox(cfg, sid, "/pause")
            return {"ok": True}
        if action == "stop":
            p = self.procs.get(sid)
            pid_ = p.pid if p and p.poll() is None else meta.get("pid")
            if pid_ and _alive(pid_):
                _kill_tree(pid_)
                time.sleep(0.3)
            st = State(d / "state.json")
            if st.run and st.run.get("status") in ("running", "sleeping"):
                st.run.update(status="stopped", active=None, waiting=False)
                st.save()
                ChatLog(d, st).append("harness", "system", "用户停止了运行。当前发言被中断,工作区里可能留有未提交的改动。")
            return {"ok": True}
        if action == "rollback":
            if live or self._proc_alive(meta):
                raise ValueError("请先停止当前运行再回滚")
            target = (body.get("ref") or (run or {}).get("last_checkpoint") or "").strip()
            if not target:
                raise ValueError("没有可用的 checkpoint 可回滚")
            info = E.restore_checkpoint(cfg.workspace, target)
            TraceLog(d).record("rollback", target=target, commit=info["commit"],
                               safety_checkpoint=info.get("safety_checkpoint"))
            st = State(d / "state.json")
            ChatLog(d, st).append("harness", "system", f"已回滚到 checkpoint `{target}` (HEAD {info['head'][:9]})。")
            return info
        if action == "update":
            for k in ("pinned", "archived"):
                if k in body:
                    meta[k] = bool(body[k])
            if body.get("title"):
                meta["title"] = str(body["title"])[:80]
            self._write_meta(cfg, sid, meta)
            return {"ok": True}
        raise ValueError("unknown action")

    def trace_info(self, pid: str, sid: str) -> dict:
        cfg = self.cfg(pid)
        d = self._sdir(cfg, sid)
        run = State(d / "state.json").data.get("run") or {}
        return {
            "trace": summarize_trace(d),
            "eval": eval_session(d),
            "last_checkpoint": run.get("last_checkpoint"),
            "checkpoints": E.list_checkpoints(cfg.workspace, 15),
            "worktrees": E.list_worktrees(cfg.workspace),
        }

    def changes(self, pid: str, sid: str) -> dict:
        cfg = self.cfg(pid)
        d = self._sdir(cfg, sid)
        run = State(d / "state.json").data.get("run") or {}
        base = run.get("session_base") or run.get("base")
        ws = cfg.workspace
        if not base or not E.is_repo(ws):
            return {"base": None, "commits": [], "stat": "", "diff": "", "status": ""}
        log = E.git(ws, "log", "--format=%h\x1f%an\x1f%ar\x1f%s", f"{base}..HEAD")[1].strip()
        commits = [dict(zip(("sha", "author", "when", "subject"), l.split("\x1f"))) for l in log.splitlines() if l]
        return {"base": base[:9], "head": E.head(ws)[:9], "commits": commits,
                "stat": E.git(ws, "diff", "--stat", base, "HEAD")[1],
                "diff": E.clip(E.git(ws, "diff", base, "HEAD")[1], 400_000),
                "status": E.git(ws, "status", "--porcelain")[1],
                "uncommitted": E.clip(E.git(ws, "diff", "HEAD")[1], 100_000)}


# ---------------------------------------------------------------------------------------- HTTP
def make_handler(app: App, port: int):
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    class H(BaseHTTPRequestHandler):
        server_version = "agentchat"

        def log_message(self, fmt, *args):  # quiet
            pass

        # -------------------------------------------------- helpers
        def _send(self, code: int, body: bytes, ctype: str, headers: dict | None = None):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, code=200):
            self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

        def _stream_session(self, pid: str, sid: str, since: int):
            """Server-Sent Events stream pushing session updates & live token previews in real time."""
            cfg = app.cfg(pid)
            d = app._sdir(cfg, sid)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache, no-store")
            self.send_header("Connection", "keep-alive")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()

            def _sig():
                out = []
                for name in ("chat.jsonl", "state.json", "session.json"):
                    p = d / name
                    try:
                        st = p.stat()
                        out.append((st.st_mtime_ns, st.st_size))
                    except OSError:
                        out.append(None)
                return tuple(out)

            last_sig = None
            last_ping = time.monotonic()
            cur_since = since
            try:
                while True:
                    sig = _sig()
                    if sig != last_sig:
                        last_sig = sig
                        payload = app.session(pid, sid, cur_since)
                        if payload["records"]:
                            cur_since = max(cur_since, *(r["id"] for r in payload["records"]))
                        msg = f"event: update\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n".encode("utf-8")
                        self.wfile.write(msg)
                        self.wfile.flush()
                        last_ping = time.monotonic()
                    elif time.monotonic() - last_ping >= 15.0:
                        self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
                        last_ping = time.monotonic()
                    time.sleep(0.12)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                return

        def _authed(self) -> bool:
            if self.headers.get("Host") not in allowed_hosts:
                return False
            c = cookies.SimpleCookie(self.headers.get("Cookie", ""))
            v = c.get("agentchat_next")
            return bool(v) and secrets.compare_digest(v.value, app.token)

        def _locale(self) -> str:
            return web_locale.locale_from_cookie(self.headers.get("Cookie", ""))

        def _error(self, error):
            code = "session_active" if isinstance(error, SessionActiveError) else "request_error"
            message = web_locale.localize_error(str(error), self._locale(), code)
            return self._json({"error": message, "code": code}, 400)

        def _body(self) -> dict:
            n = int(self.headers.get("Content-Length") or 0)
            if n > 2_000_000:
                raise ValueError("body too large")
            return json.loads(self.rfile.read(n) or b"{}")

        # -------------------------------------------------- GET
        def do_GET(self):
            u = urlparse(self.path)
            if self.headers.get("Host") not in allowed_hosts:
                return self._send(403, b"bad host", "text/plain")
            if u.path == "/":
                q = parse_qs(u.query)
                if q.get("t") and secrets.compare_digest(q["t"][0], app.token):
                    return self._send(302, b"", "text/plain", {
                        "Location": "/",
                        "Set-Cookie": f"agentchat_next={app.token}; HttpOnly; SameSite=Strict; Path=/; Max-Age=31536000"})
                if not self._authed():
                    return self._send(401, "请使用启动 ui.py 时终端里打印的链接打开。".encode("utf-8"),
                                      "text/plain; charset=utf-8")
                return self._send(200, web_locale.render("index.html", self._locale()), "text/html; charset=utf-8",
                                  {"Content-Security-Policy": "default-src 'self'; script-src 'self' 'unsafe-inline'; "
                                   "style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; "
                                   "frame-ancestors 'none'", "Cache-Control": "no-store"})
            if u.path == "/styles.css" and self._authed():
                return self._send(200, (WEB_DIR / "styles.css").read_bytes(), "text/css; charset=utf-8", {"Cache-Control": "no-store"})
            if u.path == "/app.js" and self._authed():
                return self._send(200, web_locale.render("app.js", self._locale()), "application/javascript; charset=utf-8", {"Cache-Control": "no-store"})
            if u.path == "/library.js" and self._authed():
                return self._send(200, web_locale.render("library.js", self._locale()), "application/javascript; charset=utf-8", {"Cache-Control": "no-store"})
            if u.path == "/logo.svg":
                return self._send(200, (WEB_DIR / "logo.svg").read_bytes(), "image/svg+xml")
            if u.path == "/favicon.ico":   # raster icon: app windows use it for the title bar / taskbar
                return self._send(200, (WEB_DIR / "agentchat-mono.ico").read_bytes(), "image/x-icon")
            if not u.path.startswith("/api/") or not self._authed():
                return self._send(404 if not u.path.startswith("/api/") else 401, b"", "text/plain")
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            parts = u.path.strip("/").split("/")[1:]
            try:
                if parts == ["env"]:
                    return self._json(detect_environment(app.home, probe=q.get("probe") in ("1", "2"), force=q.get("probe") == "2"))
                if parts == ["library"]:
                    return self._json(library.search(app.home, q))
                if parts == ["tree"]:
                    return self._json(app.tree())
                if len(parts) == 3 and parts[0] == "projects" and parts[2] == "info":
                    return self._json(app.project_info(parts[1]))
                if len(parts) == 4 and parts[0] == "projects" and parts[2] == "sessions":
                    return self._json(app.session(parts[1], parts[3], int(q.get("since", 0))))
                if len(parts) == 5 and parts[0] == "projects" and parts[4] == "stream":
                    return self._stream_session(parts[1], parts[3], int(q.get("since", 0)))
                if len(parts) == 5 and parts[0] == "projects" and parts[4] == "changes":
                    return self._json(app.changes(parts[1], parts[3]))
                if len(parts) == 5 and parts[0] == "projects" and parts[4] == "trace":
                    return self._json(app.trace_info(parts[1], parts[3]))
                if len(parts) == 5 and parts[0] == "projects" and parts[4] == "archive":
                    return self._json({"records": app.archived_records(parts[1], parts[3])})
                return self._json({"error": "not found"}, 404)
            except (KeyError, ValueError, FileNotFoundError) as e:
                return self._error(e)

        # -------------------------------------------------- POST
        def do_POST(self):
            u = urlparse(self.path)
            if not self._authed() or self.headers.get("X-Agentchat") != "1":
                return self._json({"error": "unauthorized"}, 401)
            parts = u.path.strip("/").split("/")[1:]
            try:
                body = self._body()
                if parts == ["focus"]:
                    return self._json({"focused": focus_native_window()})
                if parts == ["library", "fork"]:
                    with app.lock:
                        return self._json(library.fork(app,body))
                if parts == ["projects"]:
                    return self._json(app.add_project(body))
                if parts == ["pick-folder"]:
                    return self._json(app.pick_folder(str(body.get("start") or "")))
                if len(parts) == 2 and parts[0] == "projects":
                    return self._json(app.update_project(parts[1], body))
                if len(parts) == 3 and parts[0] == "projects" and parts[2] == "sessions":
                    with app.lock:
                        return self._json(app.create_session(parts[1], body))
                if len(parts) == 5 and parts[0] == "projects" and parts[2] == "sessions":
                    with app.lock:
                        return self._json(app.act(parts[1], parts[3], parts[4], body))
                return self._json({"error": "not found"}, 404)
            except (KeyError, ValueError, FileNotFoundError, RuntimeError) as e:
                return self._error(e)

    return H


class _ExclusiveServer(ThreadingHTTPServer):
    """On Windows SO_REUSEADDR lets a second process bind the same port; refuse that instead."""
    allow_reuse_address = os.name != "nt"

    def server_bind(self):
        import socket
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def _app_browser() -> str | None:
    """Fallback Chromium browser supporting --app windows across Windows, macOS, and Linux."""
    import shutil
    if os.name == "nt":
        cands = []
        for env in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
            base = os.environ.get(env)
            if base:
                cands += [Path(base) / "Google/Chrome/Application/chrome.exe",
                          Path(base) / "Microsoft/Edge/Application/msedge.exe"]
        return next((str(p) for p in cands if p.exists()), None)
    if sys.platform == "darwin":
        cands = [
            Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
            Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
            Path("/Applications/Chromium.app/Contents/MacOS/Chromium"),
        ]
        return next((str(p) for p in cands if p.exists()), None)
    for name in ("google-chrome", "chromium", "chromium-browser", "microsoft-edge"):
        p = shutil.which(name)
        if p:
            return p
    return None


def focus_native_window() -> bool:
    """Restore and foreground the active pywebview native desktop window if running."""
    win = _NATIVE_WIN
    if win is None:
        return False
    try:
        win.restore()
        win.show()
    except Exception:
        pass
    if os.name == "nt":
        try:
            u32 = ctypes.windll.user32
            hwnd = u32.FindWindowW(None, "AgentChat")
            if hwnd:
                u32.ShowWindow(hwnd, 9)  # SW_RESTORE
                u32.SetForegroundWindow(hwnd)
        except Exception:
            pass
    return True


def _ping_existing_window(port: int, token: str) -> bool:
    """Ask an already-running local AgentChat instance to bring its native window to front."""
    import urllib.request
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/focus",
        data=b"{}",
        method="POST",
        headers={
            "Content-Type": "application/json",
            "X-Agentchat": "1",
            "Cookie": f"agentchat_next={token}",
            "Host": f"127.0.0.1:{port}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=1.5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return bool(data.get("focused"))
    except Exception:
        return False


def _run_native_webview(url: str, home: Path) -> bool:
    """Run a genuine native OS desktop window via pywebview (WebView2 on Windows).
    Returns True if pywebview ran (blocks until window is closed), False if unavailable."""
    global _NATIVE_WIN
    try:
        import webview
    except ImportError:
        return False
    if os.name == "nt":
        from .windows_taskbar import APP_ID, set_taskbar_properties

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    storage = home / "webview-storage"
    storage.mkdir(parents=True, exist_ok=True)
    icon_path = WEB_DIR / "agentchat-black-ring.ico"
    win = webview.create_window(
        "AgentChat",
        url,
        width=1360,
        height=890,
        min_size=(880, 580),
        text_select=True,
        zoomable=True,
        background_color="#0e1016",
    )
    _NATIVE_WIN = win
    if os.name == "nt":
        def register_taskbar_window():
            try:
                hwnd = win.native.Handle.ToInt64()
                set_taskbar_properties(hwnd, icon_path, HARNESS_DIR / "ui.py")
                print("AgentChat original black ring registered for native window.", flush=True)
            except (AttributeError, OSError) as error:
                print(f"AgentChat taskbar registration failed: {error}", flush=True)

        win.events.shown += register_taskbar_window
    try:
        webview.start(
            private_mode=False,
            storage_path=str(storage),
            icon=str(icon_path) if icon_path.exists() else None,
        )
    finally:
        _NATIVE_WIN = None
    return True


def open_window(url: str, home: Path, browser: bool = False) -> None:
    """Open the UI in the default browser (when browser=True) or a fallback app window."""
    exe = None if browser else _app_browser()
    if exe:
        profile = home / "window-profile"
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        try:
            subprocess.Popen([exe, f"--app={url}", f"--user-data-dir={profile}", "--window-size=1360,890",
                              "--no-first-run", "--no-default-browser-check"],
                             creationflags=flags, close_fds=True)
            return
        except OSError:
            pass
    import webbrowser
    webbrowser.open(url)


def serve(port: int = 8765, open_browser: bool = True, home: Path | None = None, browser: bool = False) -> None:
    home = home or Path(os.environ.get("AGENTCHAT_HOME") or (Path.home() / ".agentchat"))
    app = App(home)
    agy_models(home)   # warms/refreshes the cached model list in the background (agy takes seconds to answer)
    url = f"http://127.0.0.1:{port}/?t={app.token}"
    try:
        srv = _ExclusiveServer(("127.0.0.1", port), make_handler(app, port))
    except OSError:
        print(f"端口 {port} 已被占用，尝试唤醒已打开的 AgentChat 窗口…", flush=True)
        if not open_browser:
            return
        if browser:
            open_window(url, home, browser=True)
            return
        if _ping_existing_window(port, app.token):
            return
        # Existing server had no native window attached: attach a native window now.
        if not _run_native_webview(url, home):
            open_window(url, home, browser=False)
        return

    print(f"agentchat UI: {url if sys.stdout.isatty() else port}\n(只监听本机；运行中的会话进程独立于窗口。)", flush=True)
    if open_browser and not browser:
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            ran = _run_native_webview(url, home)
        finally:
            if "_NATIVE_WIN" in globals():
                srv.shutdown()
                srv.server_close()
        if not ran:
            # Fallback if pywebview is not installed: restart server loop and open browser window
            srv = _ExclusiveServer(("127.0.0.1", port), make_handler(app, port))
            threading.Timer(0.4, lambda: open_window(url, home, browser=False)).start()
            try:
                srv.serve_forever()
            except KeyboardInterrupt:
                pass
        return

    if open_browser:
        threading.Timer(0.5, lambda: open_window(url, home, browser=True)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
