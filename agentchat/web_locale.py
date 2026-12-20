"""Translate AgentChat chrome at the source boundary, before any user data is loaded."""
from __future__ import annotations

import json
import re
from functools import lru_cache
from http.cookies import CookieError, SimpleCookie
from pathlib import Path

WEB = Path(__file__).with_name("web")
DEFAULT = "en"
TEXT = re.compile(r"[\u3400-\u9fff](?:[^\n<>\"'\x60{}$\\|]*[\u3400-\u9fff])?[，。；：！？、」）…]*")
PUNCTUATION = str.maketrans("「」（），。！？：；", "“”(),.!?:;")

ERRORS = {
    "请填写绝对路径": "Enter an absolute path.",
    "这个目录还不是 git 仓库。勾选「初始化 git」后,第一次运行会把现有文件提交为基线。":
        "This folder is not a Git repository. Select Initialize Git to save a local baseline on the first run.",
    "路径不存在": "The path does not exist.",
    "目标不能为空": "Enter a task goal.",
    "群聊至少要有一位成员(名字用英文字母开头)": "A group chat needs at least one member whose name starts with A–Z.",
    "此操作仅适用于群聊": "This action is only available in group chats.",
    "请等当前轮次完成后调整成员配置": "Wait for the current turn to finish before editing members.",
    "至少需要保留一位有效成员（英文名开头）": "Keep at least one member whose name starts with A–Z.",
    "请选择至少一位回复成员": "Select at least one member to reply.",
    "当前已有成员正在回复，请稍候或直接发消息排队": "A member is replying. Wait or queue a message.",
    "请等当前轮次完成后修改权限": "Wait for the current turn to finish before changing permissions.",
    "成员或权限参数无效": "Invalid member or permission setting.",
    "请等当前轮次完成": "Wait for the current turn to finish.",
    "等当前发言结束后再修改共享约束": "Wait for the current reply before editing shared instructions.",
    "最多 1600 字": "Up to 1,600 characters.",
    "消息为空": "Enter a message.",
    "会话还没开始": "This session has not started.",
    "会话已结束;发一条跟进消息即可继续": "This session has ended. Send a follow-up to continue.",
    "请先停止当前运行再回滚": "Stop the current run before restoring a checkpoint.",
    "没有可用的 checkpoint 可回滚": "No checkpoint is available to restore.",
    "未找到会话": "Chat not found.",
    "命令行会话只支持归档": "The shared CLI session can only be archived.",
    "同名会话已存在": "A chat with this ID already exists.",
    "请先停止会话再删除": "Stop the chat before deleting it.",
    "会话暂时无法移动，请稍后重试": "The chat could not be moved. Try again shortly.",
}


@lru_cache(maxsize=1)
def system_locale() -> str:
    """The OS display language (the server runs on the user's own machine): zh-CN for any Chinese UI, else en."""
    import locale
    import os
    import sys
    try:
        if sys.platform == "win32":
            import ctypes
            langid = ctypes.windll.kernel32.GetUserDefaultUILanguage()
            return "zh-CN" if langid & 0x3FF == 0x04 else DEFAULT   # LANG_CHINESE
        if sys.platform == "darwin":
            import subprocess
            out = subprocess.run(["defaults", "read", "-g", "AppleLanguages"], capture_output=True,
                                 text=True, timeout=2).stdout
            first = next((s.strip(' "\',') for s in out.splitlines() if s.strip(' "\',()')), "")
            return "zh-CN" if first.lower().startswith("zh") else DEFAULT
        tag = os.environ.get("LC_ALL") or os.environ.get("LC_MESSAGES") or os.environ.get("LANG") or (locale.getlocale()[0] or "")
        return "zh-CN" if tag.lower().startswith("zh") else DEFAULT
    except Exception:
        return DEFAULT


def locale_from_cookie(header: str) -> str:
    """An explicit choice from the language menu wins; otherwise follow the system language."""
    try:
        locale = SimpleCookie(header).get("agentchat_locale")
    except CookieError:
        locale = None
    if locale and locale.value in ("zh-CN", "en"):
        return locale.value
    return system_locale()


@lru_cache(maxsize=1)
def _catalog(_mtime: int) -> dict[str, str]:
    return json.loads((WEB / "en.json").read_text(encoding="utf-8"))


def render(file: str, locale: str) -> bytes:
    path = WEB / file
    if locale == "zh-CN":
        return path.read_bytes()
    catalog = _catalog((WEB / "en.json").stat().st_mtime_ns)
    source = path.read_text(encoding="utf-8")
    # Machine-facing literals in the templates use JS escapes. Only UI strings are in the catalog.
    source = TEXT.sub(lambda match: catalog.get(match[0], match[0]), source)
    if file == "index.html":
        source = source.replace('<html lang="zh-CN">', '<html lang="en">', 1)
    return source.translate(PUNCTUATION).encode("utf-8")


def localize_error(message: str, locale: str, code: str) -> str:
    if locale == "zh-CN":
        return message
    if code == "session_active":
        _, quote, rest = message.partition("「")
        title, _, _ = rest.rpartition("」")
        return f"Another chat is running: {title}" if quote and title else "Another chat is running."
    return ERRORS.get(message, message)
