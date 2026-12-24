"""llm.py：用 httpx.MockTransport 模拟 Ollama，不需要真的启动模型。"""
import json

import httpx
import pytest

from app.config import settings
from app.services.llm import LlmError, extract_items

GOOD = {"items": [{"name": "葡萄糖", "code": "GLU", "result": "8.28", "unit": "mmol/L", "reference": "3.88-6.11",
                   "flag": "↑", "sample_type": "blood", "row": 23}]}


def client_with(*responses):
    """依次返回给定的响应；记录收到的请求。"""
    calls = []

    def handler(request: httpx.Request):
        calls.append(json.loads(request.content))
        r = responses[len(calls) - 1]
        if isinstance(r, Exception):
            raise r
        status, content = r
        return httpx.Response(status, json={"message": {"content": content}} if status == 200 else {"error": content})

    return httpx.Client(transport=httpx.MockTransport(handler)), calls


def test_success_and_request_body():
    client, calls = client_with((200, json.dumps(GOOD)))
    items = extract_items("R23: GLU | 葡萄糖 | 8.28", client)
    assert items[0].result == "8.28" and items[0].row == 23
    body = calls[0]
    assert body["model"] == settings.llm_model and body["think"] is False and body["stream"] is False
    assert body["format"]["required"] == ["items", "sections"] and body["options"]["temperature"] == 0
    assert body["messages"][1]["content"] == "R23: GLU | 葡萄糖 | 8.28"


def test_retry_once_on_bad_output():
    client, calls = client_with((200, "不是 JSON"), (200, json.dumps(GOOD)))
    assert len(extract_items("x", client)) == 1 and len(calls) == 2


def test_schema_violation_retried_then_fails():
    bad = json.dumps({"items": [{"name": "葡萄糖"}]})  # 缺 result、row
    client, calls = client_with((200, bad), (200, bad))
    with pytest.raises(LlmError, match="格式不正确"):
        extract_items("x", client)
    assert len(calls) == 2


def test_model_missing():
    client, _ = client_with((404, "model not found"))
    with pytest.raises(LlmError, match="ollama pull"):
        extract_items("x", client)


def test_ollama_not_running():
    client, _ = client_with(httpx.ConnectError("refused"))
    with pytest.raises(LlmError, match="Ollama"):
        extract_items("x", client)


def test_sections_returned_and_optional():
    from app.services.llm import extract_page
    page = {"items": [{**GOOD["items"][0], "row": 3, "section_row": 2}], "sections": [{"row": 2, "name": "甲功三项"}]}
    client, _ = client_with((200, json.dumps(page)))
    p = extract_page("x", client)
    assert p.items[0].section_row == 2 and p.sections[0].name == "甲功三项"
    client, _ = client_with((200, json.dumps(GOOD)))  # 旧格式（没有分组字段）也接受
    p = extract_page("x", client)
    assert p.sections == [] and p.items[0].section_row is None
