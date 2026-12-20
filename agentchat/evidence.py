"""Evidence the harness collects itself (git state, diffs, test runs). Agents' own claims are
never used as evidence."""
from __future__ import annotations

import os
import re
import secrets
import subprocess
import tempfile
import time
from pathlib import Path

NOISY_PATH_RE = re.compile(
    r"(?:^|/)(?:package-lock\.json|pnpm-lock\.yaml|yarn\.lock|Cargo\.lock|poetry\.lock|uv\.lock|"
    r".*\.min\.(?:js|css)|.*\.map|.*\.snap)$",
    re.I,
)
TEST_FAIL_RE = re.compile(
    r"(?:^(?:FAIL|ERROR)(?::|\s)|^Traceback \(most recent call last\)|^FAILED\b|^AssertionError\b|"
    r"^===+\s*FAILURES\s*===+|^E\s{2,})",
    re.I,
)

PRE_PUSH_HOOK = """#!/bin/sh
echo "agentchat: push is disabled in this workspace" >&2
exit 1
"""


_NO_WIN = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}


def _run(cwd: Path, args: list[str], timeout: int = 120) -> tuple[int, str]:
    p = subprocess.run(args, cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=timeout, stdin=subprocess.DEVNULL, **_NO_WIN)
    return p.returncode, (p.stdout + p.stderr)


def git(ws: Path, *args: str) -> tuple[int, str]:
    return _run(ws, ["git", "-c", "core.quotepath=false", *args])


def clip(s: str, n: int) -> str:
    if len(s) <= n:
        return s
    half = n // 2
    return s[:half] + f"\n…[clipped {len(s) - n} chars]…\n" + s[-half:]


def _diff_path(section: str) -> str:
    first = section.split("\n", 1)[0]
    m = re.search(r" b/(.+)$", first)
    return m.group(1).strip() if m else first[:80]


def smart_clip_diff(diff: str, max_chars: int) -> str:
    """Clip a unified diff by file: collapse noisy lock/minified/binary files first,
    preserve file/hunk headers, and list omitted or truncated paths explicitly."""
    if not diff or len(diff) <= max_chars:
        return diff
    parts = re.split(r"(?m)(?=^diff --git )", diff)
    sections = [p for p in parts if p.strip()]
    if len(sections) <= 1:
        return clip(diff, max_chars)

    collapsed: list[str] = []
    candidates: list[tuple[int, int, str, str]] = []
    for idx, sec in enumerate(sections):
        path = _diff_path(sec)
        if NOISY_PATH_RE.search(path) or "Binary files " in sec[:400]:
            collapsed.append(f"[collapsed noisy/binary file: {path} ({len(sec)} chars)]")
            continue
        is_test = bool(re.search(r"(?:^|/)test_|\.test\.|_test\.|/tests/", path, re.I))
        priority = (0 if not is_test else 1, len(sec))
        candidates.append((priority[0], priority[1], path, sec))

    if not candidates:
        return clip("\n".join(collapsed), max_chars)

    # Reserve a small tail budget for the summary of collapsed/truncated files.
    reserve = min(600, max_chars // 5)
    budget = max(200, max_chars - reserve)
    out: list[str] = []
    truncated: list[str] = []
    omitted: list[str] = []

    candidates.sort(key=lambda x: (x[0], x[1]))
    remaining_files = len(candidates)
    for _, _, path, sec in candidates:
        share = max(240, budget // max(1, remaining_files))
        remaining_files -= 1
        if budget < 160:
            omitted.append(path)
            continue
        if len(sec) <= share or len(sec) <= budget and remaining_files == 0:
            take = sec if len(sec) <= budget else clip(sec, budget)
            if len(take) < len(sec):
                truncated.append(path)
            out.append(take)
            budget -= len(take) + 1
        else:
            take = clip(sec, min(share, budget))
            truncated.append(path)
            out.append(take)
            budget -= len(take) + 1

    notes = []
    if collapsed:
        notes.extend(collapsed)
    if truncated:
        notes.append(f"[truncated files: {', '.join(truncated)}]")
    if omitted:
        notes.append(f"[omitted files (use git diff <path>): {', '.join(omitted)}]")
    body = "\n".join(out)
    if notes:
        tail = "\n" + "\n".join(notes)
        return (body + tail) if len(body) + len(tail) <= max_chars else clip(body, max(100, max_chars - len(tail) - 1)) + tail
    return body


def smart_clip_test_output(output: str, max_chars: int) -> str:
    """Keep failure/traceback blocks and the final summary when test logs exceed max_chars."""
    if not output or len(output) <= max_chars:
        return output
    lines = output.splitlines()
    keep: set[int] = set()
    # Always keep the tail summary lines.
    tail_n = min(20, max(5, len(lines) // 4))
    for i in range(max(0, len(lines) - tail_n), len(lines)):
        keep.add(i)
    # Capture failure/error blocks with a bit of surrounding context.
    for i, line in enumerate(lines):
        if TEST_FAIL_RE.search(line):
            for j in range(max(0, i - 1), min(len(lines), i + 10)):
                keep.add(j)
    if not keep or len(keep) == len(lines):
        return clip(output, max_chars)

    selected_lines = []
    prev = -2
    for i in sorted(keep):
        if i > prev + 1:
            selected_lines.append("…[lines omitted]…")
        selected_lines.append(lines[i])
        prev = i
    rendered = "\n".join(selected_lines)
    return rendered if len(rendered) <= max_chars else clip(rendered, max_chars)


def ensure_repo(ws: Path, chat_dirname: str) -> str:
    """Make sure ws is a git repo with at least one commit; install guards. Returns HEAD."""
    ws.mkdir(parents=True, exist_ok=True)
    if git(ws, "rev-parse", "--is-inside-work-tree")[0] != 0:
        git(ws, "init", "-q")
    gitdir = Path(git(ws, "rev-parse", "--absolute-git-dir")[1].strip())
    # Commits need an identity; if none is configured anywhere, set one for this repo only.
    if not git(ws, "config", "user.email")[1].strip():
        git(ws, "config", "--local", "user.email", "agentchat@localhost")
    if not git(ws, "config", "user.name")[1].strip():
        git(ws, "config", "--local", "user.name", "agentchat")
    ensure_exclude(ws, chat_dirname)
    # Block pushes from this workspace no matter who tries.
    hook = gitdir / "hooks" / "pre-push"
    hook.parent.mkdir(parents=True, exist_ok=True)
    if not hook.exists() or "agentchat" not in hook.read_text(encoding="utf-8", errors="replace"):
        hook.write_text(PRE_PUSH_HOOK, encoding="utf-8", newline="\n")
    if git(ws, "rev-parse", "--verify", "HEAD")[0] != 0:
        git(ws, "add", "-A")
        code, out = git(ws, "commit", "-q", "--allow-empty", "-m", "[harness] baseline")
        if code != 0:
            raise RuntimeError("could not create baseline commit (is git user.name/email set?)\n" + out)
    return head(ws)


def is_repo(ws: Path) -> bool:
    return ws.is_dir() and git(ws, "rev-parse", "--is-inside-work-tree")[0] == 0


def ensure_exclude(ws: Path, chat_dirname: str) -> None:
    """Keep harness files and caches out of commits (and out of `git status`)."""
    if not is_repo(ws):
        return
    gitdir = Path(git(ws, "rev-parse", "--absolute-git-dir")[1].strip())
    excl = gitdir / "info" / "exclude"
    excl.parent.mkdir(parents=True, exist_ok=True)
    current = excl.read_text(encoding="utf-8") if excl.exists() else ""
    want = [f"/{chat_dirname}/", "__pycache__/", ".pytest_cache/"]
    add = [w for w in want if w not in current.splitlines()]
    if add:
        excl.write_text(current.rstrip("\n") + "\n" + "\n".join(add) + "\n", encoding="utf-8")


def head(ws: Path) -> str:
    return git(ws, "rev-parse", "HEAD")[1].strip()


def remotes(ws: Path) -> str:
    return git(ws, "remote", "-v")[1].strip()


def snapshot(ws: Path) -> dict:
    return {"head": head(ws), "status": git(ws, "status", "--porcelain")[1], "remotes": remotes(ws)}


def is_dirty(ws: Path) -> bool:
    return bool(git(ws, "status", "--porcelain")[1].strip())


def collect(ws: Path, before: dict, max_chars: int) -> dict:
    """What actually changed in the repo since `before`."""
    now = snapshot(ws)
    ev: dict = {"head_before": before["head"], "head_after": now["head"]}
    if now["head"] != before["head"]:
        ev["commits"] = git(ws, "log", "--format=%h %an: %s", f"{before['head']}..{now['head']}")[1].strip()
        ev["diffstat"] = git(ws, "diff", "--stat", before["head"], now["head"])[1].strip()
        ev["diff"] = smart_clip_diff(git(ws, "diff", before["head"], now["head"])[1], max_chars)
    if now["status"].strip():
        ev["uncommitted_status"] = now["status"].strip()
        ev["uncommitted_diff"] = smart_clip_diff(git(ws, "diff", "HEAD")[1], max_chars // 2)
    if now["remotes"] != before["remotes"]:
        ev["violation_remotes_changed"] = {"before": before["remotes"], "after": now["remotes"]}
    ev["changed"] = bool(ev.get("commits") or ev.get("uncommitted_status"))
    return ev


def auto_commit(ws: Path, message: str) -> str | None:
    if not is_dirty(ws):
        return None
    git(ws, "add", "-A")
    code, out = git(ws, "commit", "-q", "-m", message)
    return head(ws) if code == 0 else None


def diff_range(ws: Path, a: str, b: str = "HEAD", max_chars: int = 12_000) -> dict:
    return {"range": f"{a[:9]}..{b[:9] if b != 'HEAD' else 'HEAD'}",
            "stat": git(ws, "diff", "--stat", a, b)[1].strip(),
            "diff": smart_clip_diff(git(ws, "diff", a, b)[1], max_chars)}


def run_tests(ws: Path, cmd: str, timeout: int, max_chars: int) -> dict:
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    t0 = time.time()
    try:
        p = subprocess.run(cmd, cwd=ws, shell=True, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout, env=env, stdin=subprocess.DEVNULL, **_NO_WIN)
        code, out = p.returncode, p.stdout + p.stderr
    except subprocess.TimeoutExpired as e:
        code, out = -1, f"TIMEOUT after {timeout}s\n{e.stdout or ''}{e.stderr or ''}"
    return {"cmd": cmd, "head": head(ws), "exit_code": code, "passed": code == 0,
            "duration_s": round(time.time() - t0, 1), "output_tail": smart_clip_test_output(out, max_chars // 2)}


def run_checks(ws: Path, cmds: list[str], timeout: int, max_chars: int) -> list[dict]:
    """Run an ordered verification pipeline (e.g. lint, typecheck, test). Stops on first failure."""
    if not cmds:
        return []
    per_cmd_chars = max(1200, max_chars // max(1, len(cmds)))
    results: list[dict] = []
    for cmd in cmds:
        r = run_tests(ws, cmd, timeout, per_cmd_chars)
        results.append(r)
        if not r["passed"]:
            break
    return results


# ------------------------------------------------------------------ checkpoints & worktrees
def _safe_name(s: str) -> str:
    return re.sub(r"[^a-zA-Z0-9._-]+", "-", s).strip("-")[:48] or "cp"


def create_checkpoint(ws: Path, label: str = "turn") -> dict | None:
    """Create a git commit snapshot (tracked + untracked files) under refs/agentchat/checkpoints/
    without modifying the real index, working tree, HEAD, or git stash stack."""
    if not is_repo(ws) or git(ws, "rev-parse", "--verify", "HEAD")[0] != 0:
        return None
    base_head = head(ws)
    dirty = is_dirty(ws)
    ts = time.strftime("%Y%m%d-%H%M%S")
    ref = f"refs/agentchat/checkpoints/{ts}-{secrets.token_hex(2)}-{_safe_name(label)}"
    if not dirty:
        code, _ = git(ws, "update-ref", ref, base_head)
        if code != 0:
            return None
        return {"ref": ref, "commit": base_head, "head": base_head, "dirty": False, "label": label, "ts": ts}

    with tempfile.TemporaryDirectory(prefix="agentchat-idx-") as td:
        idx = Path(td) / "index"
        env = dict(os.environ, GIT_INDEX_FILE=str(idx))
        # Seed temporary index from HEAD, then stage all tracked/untracked (respecting .gitignore/exclude).
        p = subprocess.run(["git", "read-tree", base_head], cwd=ws, env=env, capture_output=True, text=True, **_NO_WIN)
        if p.returncode != 0:
            return None
        p = subprocess.run(["git", "add", "-A"], cwd=ws, env=env, capture_output=True, text=True, **_NO_WIN)
        if p.returncode != 0:
            return None
        p = subprocess.run(["git", "write-tree"], cwd=ws, env=env, capture_output=True, text=True, **_NO_WIN)
        if p.returncode != 0:
            return None
        tree = p.stdout.strip()
    msg = f"[agentchat checkpoint] {label} @ {base_head[:9]}"
    code, out = git(ws, "commit-tree", tree, "-p", base_head, "-m", msg)
    if code != 0:
        return None
    commit = out.strip()
    code, _ = git(ws, "update-ref", ref, commit)
    if code != 0:
        return None
    return {"ref": ref, "commit": commit, "head": base_head, "dirty": True, "label": label, "ts": ts}


def list_checkpoints(ws: Path, limit: int = 20) -> list[dict]:
    if not is_repo(ws):
        return []
    code, out = git(ws, "for-each-ref", "--sort=-refname", f"--count={limit}",
                    "--format=%(refname)\t%(objectname)\t%(subject)", "refs/agentchat/checkpoints")
    if code != 0:
        return []
    items = []
    for line in out.splitlines():
        parts = line.split("\t", 2)
        if len(parts) == 3:
            items.append({"ref": parts[0], "commit": parts[1], "subject": parts[2]})
    return items


def restore_checkpoint(ws: Path, ref_or_commit: str) -> dict:
    """Restore workspace tracked files (and remove untracked files created after checkpoint)
    to the snapshot stored at `ref_or_commit`."""
    if not is_repo(ws):
        raise RuntimeError(f"not a git repository: {ws}")
    code, sha_out = git(ws, "rev-parse", "--verify", f"{ref_or_commit}^{{commit}}")
    if code != 0:
        raise RuntimeError(f"checkpoint not found: {ref_or_commit}")
    commit = sha_out.strip()
    # Save a safety checkpoint before rolling back.
    safety = create_checkpoint(ws, "before-rollback")
    code, msg_out = git(ws, "log", "-1", "--format=%s", commit)
    was_dirty_cp = code == 0 and msg_out.strip().startswith("[agentchat checkpoint]")
    target_head = commit
    if was_dirty_cp:
        pcode, parent = git(ws, "rev-parse", "--verify", f"{commit}^1")
        if pcode == 0:
            target_head = parent.strip()
    rc, out = git(ws, "reset", "--hard", target_head)
    if rc != 0:
        raise RuntimeError(f"git reset failed: {out}")
    # Remove untracked files that are not ignored (keeps .agentchat/ intact via info/exclude).
    git(ws, "clean", "-fd")
    if was_dirty_cp:
        # Remove tracked files that were deleted in the checkpoint snapshot.
        dcode, deleted = git(ws, "diff", "--name-only", "--diff-filter=D", target_head, commit)
        if dcode == 0:
            for rel in deleted.splitlines():
                rel = rel.strip()
                if rel:
                    p = ws / rel
                    if p.exists() or p.is_symlink():
                        p.unlink()
        rc, out = git(ws, "checkout", commit, "--", ".")
        if rc != 0:
            raise RuntimeError(f"git checkout snapshot failed: {out}")
    return {"restored": ref_or_commit, "commit": commit, "head": head(ws),
            "safety_checkpoint": safety["ref"] if safety else None}


def drop_checkpoint(ws: Path, ref: str) -> bool:
    if not ref.startswith("refs/agentchat/checkpoints/"):
        raise ValueError("ref must start with refs/agentchat/checkpoints/")
    return git(ws, "update-ref", "-d", ref)[0] == 0


def create_worktree(ws: Path, name: str, base_ref: str = "HEAD", chat_dirname: str = ".agentchat",
                    root: Path | None = None) -> dict:
    """Create an isolated git worktree so a task or parallel agent runs without touching `ws`."""
    if not is_repo(ws):
        raise RuntimeError(f"not a git repository: {ws}")
    ensure_exclude(ws, chat_dirname)
    safe = _safe_name(name)
    base_dir = Path(root) if root else (ws / chat_dirname / "worktrees")
    base_dir.mkdir(parents=True, exist_ok=True)
    wt_path = (base_dir / safe).resolve()
    branch = f"agentchat/wt/{safe}"
    if git(ws, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}")[0] == 0:
        branch = f"agentchat/wt/{safe}-{secrets.token_hex(2)}"
    code, out = git(ws, "worktree", "add", "-b", branch, str(wt_path), base_ref)
    if code != 0:
        raise RuntimeError(f"git worktree add failed: {out.strip()}")
    return {"name": safe, "path": str(wt_path), "branch": branch, "base": base_ref}


def list_worktrees(ws: Path) -> list[dict]:
    if not is_repo(ws):
        return []
    code, out = git(ws, "worktree", "list", "--porcelain")
    if code != 0:
        return []
    items: list[dict] = []
    cur: dict = {}
    for line in out.splitlines() + [""]:
        if not line.strip():
            if cur:
                items.append(cur)
                cur = {}
            continue
        k, _, v = line.partition(" ")
        cur[k] = v
    return items


def remove_worktree(ws: Path, wt_path: str | Path, force: bool = False, delete_branch: bool = False) -> bool:
    target = Path(wt_path).resolve()
    branch = None
    if delete_branch:
        for item in list_worktrees(ws):
            if Path(item.get("worktree", "")).resolve() == target:
                b = item.get("branch", "")
                if b.startswith("refs/heads/agentchat/wt/"):
                    branch = b.removeprefix("refs/heads/")
                break
    args = ["worktree", "remove"]
    if force:
        args.append("--force")
    args.append(str(wt_path))
    code, _ = git(ws, *args)
    git(ws, "worktree", "prune")
    if code == 0 and branch:
        git(ws, "branch", "-D" if force else "-d", branch)
    return code == 0
