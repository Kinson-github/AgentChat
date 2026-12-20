"""Structured JSONL trace logging and lightweight session evaluation."""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

from .memory import usage_tokens


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


class TraceLog:
    """Append-only operational trace (trace.jsonl) kept alongside chat.jsonl."""

    def __init__(self, chat_dir: Path):
        self.dir = chat_dir
        self.path = chat_dir / "trace.jsonl"

    def record(self, event: str, **fields) -> dict:
        row = {"ts": _now_iso(), "event": event, **fields}
        self.dir.mkdir(parents=True, exist_ok=True)
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())
        return row

    def records(self) -> list[dict]:
        if not self.path.exists():
            return []
        out = []
        with open(self.path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        return out


def summarize_trace(chat_dir: Path) -> dict:
    """Aggregate metrics from trace.jsonl for observability and eval."""
    rows = TraceLog(chat_dir).records()
    turns = [r for r in rows if r.get("event") == "turn_end"]
    checkpoints = [r for r in rows if r.get("event") == "checkpoint"]
    recoveries = [r for r in rows if r.get("event") == "resume_recovery"]
    evidences = [r for r in rows if r.get("event") == "evidence"]

    per_agent: dict[str, dict] = {}
    total_duration = 0.0
    total_cost = 0.0
    has_cost = False
    total_in = 0
    total_out = 0
    total_tokens = 0
    failed_turns = 0
    denials = 0
    cache_hits = 0
    resets = 0

    for t in turns:
        name = str(t.get("agent") or "unknown")
        a = per_agent.setdefault(name, {
            "turns": 0, "ok": 0, "failed": 0, "duration_s": 0.0,
            "input_tokens": 0, "output_tokens": 0, "total_tokens": 0,
            "actions": 0, "permission_denials": 0,
        })
        dur = float(t.get("duration_s") or 0.0)
        ok = bool(t.get("ok"))
        usage = t.get("usage") or {}
        in_tok, out_tok, tot_tok = usage_tokens(usage)
        n_den = int(t.get("permission_denials") or 0)

        a["turns"] += 1
        a["ok" if ok else "failed"] += 1
        a["duration_s"] = round(a["duration_s"] + dur, 3)
        a["input_tokens"] += in_tok
        a["output_tokens"] += out_tok
        a["total_tokens"] += tot_tok
        a["actions"] += int(t.get("actions_count") or 0)
        a["permission_denials"] += n_den

        total_duration += dur
        total_in += in_tok
        total_out += out_tok
        total_tokens += tot_tok
        if not ok:
            failed_turns += 1
        denials += n_den
        if t.get("cost_usd") is not None:
            has_cost = True
            total_cost += float(t["cost_usd"])
        ctx = t.get("context") or {}
        if ctx.get("cache_hit"):
            cache_hits += 1
        resets += int(ctx.get("resets") or 0)

    test_runs = [e for e in evidences if e.get("tests_passed") is not None]
    last_test_passed = test_runs[-1]["tests_passed"] if test_runs else None
    verdicts = [t["verdict"] for t in turns if t.get("verdict")]

    return {
        "events": len(rows),
        "turns": len(turns),
        "ok_turns": len(turns) - failed_turns,
        "failed_turns": failed_turns,
        "duration_s": round(total_duration, 3),
        "input_tokens": total_in,
        "output_tokens": total_out,
        "total_tokens": total_tokens,
        "cost_usd": round(total_cost, 6) if has_cost else None,
        "permission_denials": denials,
        "context_cache_hits": cache_hits,
        "context_resets": resets,
        "checkpoints": len(checkpoints),
        "recoveries": len(recoveries),
        "last_test_passed": last_test_passed,
        "verdicts": verdicts,
        "final_verdict": verdicts[-1] if verdicts else None,
        "per_agent": per_agent,
    }


def eval_session(chat_dir: Path, expect: dict | None = None) -> dict:
    """Evaluate a session using trace.jsonl and state.json against optional expectations."""
    summary = summarize_trace(chat_dir)
    state_path = chat_dir / "state.json"
    state = {}
    if state_path.exists():
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            state = {}
    run = state.get("run") or {}
    status = run.get("status")

    exp = expect or {}
    checks: list[dict] = []

    def add_check(name: str, passed: bool, actual, expected) -> None:
        checks.append({"name": name, "passed": bool(passed), "actual": actual, "expected": expected})

    if "status" in exp:
        add_check("status", status == exp["status"], status, exp["status"])
    if "require_tests_passed" in exp and exp["require_tests_passed"]:
        add_check("tests_passed", summary["last_test_passed"] is True, summary["last_test_passed"], True)
    if "no_failed_turns" in exp and exp["no_failed_turns"]:
        add_check("no_failed_turns", summary["failed_turns"] == 0, summary["failed_turns"], 0)
    if "max_turns" in exp:
        add_check("max_turns", summary["turns"] <= int(exp["max_turns"]), summary["turns"], f"<= {exp['max_turns']}")
    if "max_cost_usd" in exp:
        cost = summary["cost_usd"]
        ok = cost is None or cost <= float(exp["max_cost_usd"])
        add_check("max_cost_usd", ok, cost, f"<= {exp['max_cost_usd']}")
    if "final_verdict" in exp:
        add_check("final_verdict", summary["final_verdict"] == exp["final_verdict"],
                  summary["final_verdict"], exp["final_verdict"])
    if "max_rejections" in exp:
        rej = int(run.get("rejections") or 0)
        add_check("max_rejections", rej <= int(exp["max_rejections"]), rej, f"<= {exp['max_rejections']}")

    passed = all(c["passed"] for c in checks) if checks else (
        summary["failed_turns"] == 0 and summary["last_test_passed"] is not False
    )
    return {
        "passed": passed,
        "status": status,
        "checks": checks,
        "metrics": summary,
    }
