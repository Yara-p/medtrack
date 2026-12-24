"""健康助手：调用本地 Ollama 的 /api/chat，逐段返回回答（stream）。不连任何外部服务。"""
from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Optional, Union

import httpx

from app.config import settings
from app.services.llm import LlmError


def model_name() -> str:
    return settings.assistant_model or settings.llm_model


@dataclass(frozen=True)
class ToolCall:
    """模型要调用的工具（代用户操作，见 services/assistant_actions.py）。"""
    name: str
    args: dict


def request_body(messages: list[dict], tools: Optional[list[dict]] = None) -> dict:
    body = {
        "model": model_name(),
        "stream": True,
        "think": False,  # Qwen3 默认先“思考”，本机太慢
        "options": {"temperature": 0.3, "num_ctx": settings.assistant_num_ctx},
        "messages": messages,
    }
    if tools:
        body["tools"] = tools
    return body


def _tool_calls(message: dict) -> list[ToolCall]:
    out = []
    for c in message.get("tool_calls") or []:
        fn = (c or {}).get("function") or {}
        args = fn.get("arguments")
        if isinstance(args, str):   # 有的版本给 JSON 字符串
            try:
                args = json.loads(args)
            except json.JSONDecodeError:
                args = None
        if fn.get("name") and isinstance(args, dict):
            out.append(ToolCall(str(fn["name"]), args))
    return out


def stream_chat(messages: list[dict], client: Optional[httpx.Client] = None,
                tools: Optional[list[dict]] = None) -> Iterator[Union[str, ToolCall]]:
    """逐段产出回答文字；模型调用工具时产出 ToolCall。出错抛 LlmError（message 直接显示给用户）。"""
    own = client is None
    client = client or httpx.Client()
    url = f"{settings.llm_base_url}/api/chat"
    try:
        with client.stream("POST", url, json=request_body(messages, tools),
                           timeout=settings.assistant_timeout_seconds) as r:
            if r.status_code == 404:
                raise LlmError(f"本地没有模型 {model_name()}，请先运行 ollama pull {model_name()}")
            if r.status_code != 200:
                r.read()
                raise LlmError(f"本地模型返回错误（HTTP {r.status_code}）：{r.text[:200]}")
            for line in r.iter_lines():
                if not line.strip():
                    continue
                try:
                    data = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if data.get("error"):
                    raise LlmError(f"本地模型出错：{str(data['error'])[:200]}")
                message = data.get("message") or {}
                piece = message.get("content") or ""
                if piece:
                    yield piece
                yield from _tool_calls(message)
                if data.get("done"):
                    break
    except httpx.ConnectError as e:
        raise LlmError("连接不上本地模型（Ollama），请确认 Ollama 已启动后再试") from e
    except httpx.TimeoutException as e:
        raise LlmError(f"本地模型 {settings.assistant_timeout_seconds} 秒内没有回应，请稍后再试") from e
    finally:
        if own:
            client.close()
