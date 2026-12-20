"""Append-only group chat log (chat.jsonl) plus per-agent cursors/sessions (state.json)."""
from __future__ import annotations

import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


class State:
    """Mutable harness state: cursors, session ids, run progress. Not the chat itself."""

    def __init__(self, path: Path):
        self.path = path
        self.data = {"next_id": 1, "cursors": {}, "sessions": {}, "run": None, "archives": 0}
        if path.exists():
            self.data.update(json.loads(path.read_text(encoding="utf-8")))

    def save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    @property
    def run(self) -> dict | None:
        return self.data.get("run")

    @run.setter
    def run(self, v: dict | None) -> None:
        self.data["run"] = v


class ChatLog:
    """chat.jsonl is only ever appended to. When it gets too long it is *moved* intact into
    archive/ and a new chat.jsonl starts with a summary record (ids keep increasing)."""

    def __init__(self, chat_dir: Path, state: State, echo=None):
        self.dir = chat_dir
        self.path = chat_dir / "chat.jsonl"
        self.archive_dir = chat_dir / "archive"
        self.state = state
        self.echo = echo
        self._stamp = self._rows = None
        if self.path.exists():
            last = max((r["id"] for r in self.records()), default=0)
            self.state.data["next_id"] = max(last+1, self.state.data["next_id"])

    def append(self, role: str, kind: str, text: str, **extra) -> dict:
        rec = {"id": self.state.data["next_id"], "ts": now_iso(), "role": role, "kind": kind,
               "text": text, **extra}
        line = json.dumps(rec, ensure_ascii=False)
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(line + "\n")
            f.flush()
            os.fsync(f.fileno())
        self.state.data["next_id"] += 1
        self.state.save()
        if self.echo:
            self.echo(rec)
        return rec

    def records(self) -> list[dict]:
        if not self.path.exists():
            return []
        stat = self.path.stat()
        stamp = (stat.st_size, stat.st_mtime_ns, stat.st_ino)
        if self._stamp == stamp:
            return list(self._rows)
        out = []
        with open(self.path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    out.append(json.loads(line))
        self._stamp, self._rows = stamp, out
        return list(out)

    def size_chars(self) -> int:
        if not self.path.exists():
            return 0
        raw = self.path.stat().st_size
        hidden = sum(len((a.get("result") or "").encode("utf-8"))
                     for r in self.records() for a in (r.get("actions") or []))
        return max(0, raw - hidden)

    # ---- cursors -------------------------------------------------------------
    def unseen_for(self, agent: str) -> list[dict]:
        """Records this agent has not been sent yet (its own chat messages excluded)."""
        last = self.state.data["cursors"].get(agent, 0)
        return [r for r in self.records()
                if r["id"] > last and not (r["role"] == agent and r["kind"] in ("message", "review"))]

    def mark_seen(self, agent: str, upto_id: int) -> None:
        cur = self.state.data["cursors"]
        cur[agent] = max(cur.get(agent, 0), upto_id)
        self.state.save()

    # ---- archiving -----------------------------------------------------------
    def rotate(self, summary_text: str, summarizer: str, keep_recent: int) -> Path:
        recs = self.records()
        old, recent = (recs[:-keep_recent], recs[-keep_recent:]) if keep_recent else (recs, [])
        self.archive_dir.mkdir(exist_ok=True)
        self.state.data["archives"] += 1
        dest = self.archive_dir / f"chat.{self.state.data['archives']:04d}.jsonl"
        # Publish the complete archive before atomically swapping the live window.
        temp = dest.with_suffix(".tmp")
        shutil.copyfile(self.path,temp)
        os.replace(temp,dest)
        summary = dict(id=self.state.data["next_id"], role="harness", kind="summary", ts=now_iso(),
                       text=summary_text, summarized_by=summarizer, covers_ids=[old[0]["id"],old[-1]["id"]] if old else [],
                       archive=str(dest.relative_to(self.dir)))
        updated = self.path.with_suffix(".new")
        with updated.open("w",encoding="utf8") as f:
            for row in [summary]+[dict(r,carried_over=True) for r in recent]:
                f.write(json.dumps(row,ensure_ascii=False)+"\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(updated,self.path)
        self.state.data["next_id"] += 1
        self.state.save()
        return dest
