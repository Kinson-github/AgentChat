import json
import tempfile
from contextlib import nullcontext
from pathlib import Path
from .backends import _resolve, _child_env, _stream, _short, TurnResult


READ_TOOLS = ("read_file", "list_dir", "find_by_name", "grep_search")
EDIT_TOOLS = (*READ_TOOLS, "edit_file", "write_file", "run_command", "manage_task")


def write_agent_profile(directory: Path, editing: bool, web_search: bool, allow_read: bool = True) -> str:
    """Expose only the tools this member's switches authorize."""
    name = "agentchat-" + ("editor" if editing else ("reader" if allow_read else "discussion"))
    if web_search:
        name += "-search"
    tools = list(EDIT_TOOLS) if editing else (list(READ_TOOLS) if allow_read else [])
    if web_search:
        tools.append("search_web")
    agents = directory / ".agents" / "agents"
    agents.mkdir(parents=True)
    (agents / f"{name}.md").write_text(
        f"---\nname: {name}\ndescription: AgentChat group conversation member\n"
        f"excludeDefaultComponents: true\ntools: {json.dumps(tools)}\n---\n"
        "Answer the user's request within the allowed tools and working directory.\n",
        encoding="utf-8",
    )
    return name


def run_agy(agent, kind, prompt, system, session_id, live, cwd=None):
    if kind not in ("chat", "chat_ro") or (kind == "chat" and not cwd):
        raise ValueError("Antigravity 群聊模式或项目路径无效")
    cmd = [_resolve("agy"), "--input-format", "stream-json", "--output-format", "stream-json",
           "--sandbox", "--print-timeout", f"{agent.timeout_sec}s"]
    editing = kind == "chat"
    cmd.extend(["--mode", "accept-edits"] if editing else ["--disable-slash-commands"])
    if agent.model:
        cmd.extend(["--model", agent.model])
    if session_id:
        cmd.extend(["--conversation", session_id])
    result = {}
    chunks = []
    preview = getattr(live, "preview", None)
    actions = []

    def receive(line):
        try:
            item = json.loads(line)
        except ValueError:
            return
        ev = item.get("event") or item.get("type") or ""
        if ev == "result":
            result.update(item.get("result") or {})
            return
        if ev == "step_update":
            step = item.get("step_update") or {}
            tool = step.get("tool_name")
            if step.get("step_type") == "tool" and tool:
                info = step.get("tool_info") or {}
                details = _short(info.get("parameters") or "", 120)
                if step.get("state") == "ACTIVE":
                    live(f"{agent.name} → {tool} {details}")
                elif step.get("state") == "DONE":
                    actions.append({"tool": tool, "input": details})
                return
        # Surface intermediate streaming text or tool activity so the UI never looks frozen.
        msg = item.get("message") or item.get("delta") or item.get("data") or {}
        if isinstance(msg, dict):
            txt = msg.get("text") or msg.get("content") or msg.get("response") or ""
            if isinstance(txt, str) and txt.strip():
                chunks.append(txt)
                if preview:
                    preview("".join(chunks)[-800:])
            tool = msg.get("tool") or msg.get("name")
            if tool:
                inp = _short(msg.get("input") or msg.get("args") or "", 120)
                actions.append({"tool": str(tool), "input": inp})
                live(f"{agent.name} → {tool} {inp}")
        elif isinstance(item.get("text"), str) and item["text"].strip():
            chunks.append(item["text"])
            if preview:
                preview("".join(chunks)[-800:])

    live(f"{agent.name} → Antigravity 正在思考回复…")
    has_ws = bool(cwd)
    file_policy = "只按本轮要求在项目内操作文件。" if editing else ("只读模式：可阅读和检索项目文件辅助分析，不要修改文件或执行命令。" if has_ws else "不要读写文件或执行命令。")
    web_policy = "需要外部资料时使用 search_web，并给出来源。" if agent.web_search else "只使用已提供的资料，不要搜索或打开网页。"
    message = f"{system}\n{file_policy}\n{web_policy}\n{prompt}"
    data = json.dumps({"event": "user", "message": {"content": message}}, ensure_ascii=False) + "\n"
    with tempfile.TemporaryDirectory(prefix="agentchat-agy-tools-") as profile_dir:
        profile = write_agent_profile(Path(profile_dir), editing, agent.web_search, allow_read=has_ws)
        cmd.extend(["--add-dir", profile_dir, "--agent", profile])
        with (nullcontext(cwd) if has_ws else tempfile.TemporaryDirectory(prefix="agentchat-agy-")) as tmp:
            code, err, timeout = _stream(cmd, data, Path(tmp), _child_env(agent), agent.timeout_sec, receive)
    text = result.get("response") or ("".join(chunks) if code == 0 else "")
    ok = bool(text and code == 0 and result.get("status", "SUCCESS") == "SUCCESS" and not timeout)
    return TurnResult(ok, text, result.get("conversation_id"), actions=actions,
                      meta={"cli": "agy", "model": agent.model,
                            "usage": result.get("usage") or {}, "exit_code": code},
                      error=None if ok else ("timeout" if timeout else result.get("error") or err[-500:] or "无有效回复"))
