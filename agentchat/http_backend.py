"""Stdlib-only OpenAI-compatible HTTP backend (OpenAI, DeepSeek, OpenRouter, Ollama, LM Studio, vLLM)."""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path

from .backends import TurnResult
from .config import AgentCfg


def _resolve_endpoint(agent: AgentCfg) -> tuple[str, str, str]:
    base = (getattr(agent, "api_base", None) or os.environ.get("AGENTCHAT_API_BASE") or "").strip()
    key_env = (getattr(agent, "api_key_env", None) or "").strip()
    api_key = (os.environ.get(key_env) if key_env else None) or os.environ.get("AGENTCHAT_API_KEY") or os.environ.get("OPENAI_API_KEY") or ""
    if not base:
        base = "https://api.openai.com/v1" if api_key else "http://127.0.0.1:11434/v1"
    url = base if base.rstrip("/").endswith("/chat/completions") else base.rstrip("/") + "/chat/completions"
    is_local = any(h in url for h in ("127.0.0.1", "localhost", "::1"))
    model = (agent.model or os.environ.get("AGENTCHAT_API_MODEL") or ("llama3.2" if is_local else "gpt-4o-mini")).strip()
    return url, api_key.strip(), model


def run_http_api(agent: AgentCfg, kind: str, prompt: str, system: str, cwd: Path, *, live) -> TurnResult:
    url, api_key, model = _resolve_endpoint(agent)
    preview = getattr(live, "preview", None)
    live(f"{agent.name} → 请求 {model} ({url.split('/')[2]})…")

    messages = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})

    body = json.dumps({
        "model": model,
        "messages": messages,
        "stream": True,
    }, ensure_ascii=False).encode("utf-8")

    headers = {
        "Content-Type": "application/json",
        "Accept": "text/event-stream, application/json",
        "User-Agent": "AgentChat/0.2",
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    chunks: list[str] = []
    reasoning: list[str] = []
    usage: dict = {}

    try:
        with urllib.request.urlopen(req, timeout=min(agent.timeout_sec, 600)) as resp:
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if "text/event-stream" in ctype:
                for raw_line in resp:
                    line = raw_line.decode("utf-8", "replace").strip()
                    if not line or not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if payload == "[DONE]":
                        break
                    try:
                        ev = json.loads(payload)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(ev.get("usage"), dict):
                        usage = ev["usage"]
                    choices = ev.get("choices") or []
                    if not choices:
                        continue
                    delta = choices[0].get("delta") or {}
                    rc = delta.get("reasoning_content")
                    if isinstance(rc, str) and rc:
                        reasoning.append(rc)
                        if preview and not chunks:
                            preview("💭 " + "".join(reasoning)[-400:])
                    piece = delta.get("content")
                    if isinstance(piece, str) and piece:
                        chunks.append(piece)
                        if preview:
                            preview("".join(chunks)[-800:])
            else:
                data = json.loads(resp.read().decode("utf-8", "replace"))
                if isinstance(data.get("usage"), dict):
                    usage = data["usage"]
                choices = data.get("choices") or []
                if choices:
                    msg = choices[0].get("message") or {}
                    txt = msg.get("content") or ""
                    if isinstance(txt, str):
                        chunks.append(txt)
    except urllib.error.HTTPError as e:
        err_body = ""
        try:
            err_body = e.read().decode("utf-8", "replace")[:500]
        except Exception:
            pass
        return TurnResult(False, "", None, meta={"cli": "api", "model": model, "api_base": url},
                          error=f"HTTP {e.code}: {err_body or e.reason}")
    except Exception as e:
        return TurnResult(False, "", None, meta={"cli": "api", "model": model, "api_base": url},
                          error=f"API 请求失败 ({url}): {e}")

    text = "".join(chunks).strip()
    ok = bool(text)
    return TurnResult(
        ok, text, None, actions=[],
        meta={"cli": "api", "model": model, "api_base": url, "usage": usage},
        error=None if ok else "模型返回空内容",
    )
