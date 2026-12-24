"""调用本地 Ollama，把一页 OCR 表格行结构化成检验项目。

LLM 只负责：认出哪些行是检验项目、哪些行是分组标题，拆开 OCR 粘连的段、逐字照抄各字段、指出所在行号。
数字解析、日期、医院、患者信息都由程序处理（extraction.py）——实测三个模型都会编造报告信息。
"""
from __future__ import annotations

import json
import logging
from typing import Literal, Optional

import httpx
from pydantic import BaseModel, ValidationError

from app.config import settings

log = logging.getLogger(__name__)

SYSTEM_PROMPT = """你是医院化验单的信息提取助手。输入是 OCR 识别出的文字，按表格行排列：每行以行号开头（如 R12:），同一行的各段用“|”分隔。不同的栏之间用“=== 栏 N ===”分开。

提取规则：
1. 每个检验项目输出一条：name 项目名称、code 英文缩写、result 结果、unit 单位、reference 参考范围、flag 异常标记（↑ ↓ H L * 等，没有就 null）。name 只照抄项目本行的名称，不要用它上面分组标题的名称（如分组“糖化血红蛋白测定”下一行的项目是“糖化血红蛋白”）。
2. 所有文字**逐字照抄** OCR 原文，包括明显的识别错误（如 umo1/L、mol/L），不要改正、不要换算、不要补全。
3. OCR 有时把相邻两段识别成一段，例如“丙氨酸氨基转移36.09”是名称“丙氨酸氨基转移”和结果“36.09”；“155.00-428.00umo1/L”是参考范围“155.00-428.00”和单位“umo1/L”。这时要拆开。名称后面紧跟着一个数值、而这一行没有单独的结果段时，这个数值就是结果，必须拆开；不要把参考范围当成结果。
4. row 填这个项目所在行的行号（R 后面的数字）。
5. 结果可能是数值（5.6）、区间（<0.5、>1000）、定性（阴性、阳性、+、++）或文字。
6. sample_type：尿常规里的项目填 urine，粪便常规填 stool，血液项目填 blood，不确定填 other。
7. 项目名称前面的“*”“☆”“★”是医院的项目标记（如互认项目），不是异常标记：保留在名称里，flag 填 null。
8. 只提取检验项目，不要把表头、医院信息、患者信息、日期、医生签名、备注当作项目。不要编造原文里没有的内容。
9. 分组：有些报告把项目按检验类别分组（如“甲功三项”“血细胞分析”“尿常规”）。分组标题行写的是类别名称，这一行**没有它自己的检验结果**（同一行可能还排着审核人、日期等信息，那些都不是结果），它下面紧跟的若干行才是属于这个类别的项目，各自有结果。判断时要看这一行有没有结果、下面的行是不是它的项目。
   分组标题不是检验项目，不要放进 items；放进 sections：row 填它的行号，name 逐字照抄类别名称。属于某个分组的项目，section_row 填该分组标题的行号；不属于任何分组（或报告没有分组）就填 null，sections 为空数组。
10. 跨行的参考范围：参考范围有时是一段较长的文字（如按人群分段“冠心病或脑梗死：<1.4mmol/L，……，健康人：<4.11mmol/L”，或一段说明文字），在参考范围那一列里排成好几行，而且常常上下居中——一部分在项目所在行的上面，一部分在下面。这些只有参考范围文字、没有项目名称和结果的行，属于它旁边那个参考范围空缺（或不完整）的项目。这时 reference 按从上到下的顺序把这些文字逐字拼接起来（不加分隔符），reference_rows 填这些行的行号（项目本行也有一部分时包括本行）。参考范围只在项目本行时，reference_rows 填 null。"""

_NULLABLE_STR = {"type": ["string", "null"]}
RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "code": _NULLABLE_STR,
                    "result": {"type": "string"},
                    "unit": _NULLABLE_STR,
                    "reference": _NULLABLE_STR,
                    "flag": _NULLABLE_STR,
                    "sample_type": {"type": "string", "enum": ["blood", "urine", "stool", "other"]},
                    "row": {"type": "integer"},
                    "section_row": {"type": ["integer", "null"]},
                    "reference_rows": {"type": ["array", "null"], "items": {"type": "integer"}},
                },
                "required": ["name", "code", "result", "unit", "reference", "flag", "sample_type", "row",
                             "section_row", "reference_rows"],
            },
        },
        "sections": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"row": {"type": "integer"}, "name": {"type": "string"}},
                "required": ["row", "name"],
            },
        },
    },
    "required": ["items", "sections"],
}


class LlmItem(BaseModel):
    name: str
    code: Optional[str] = None
    result: str
    unit: Optional[str] = None
    reference: Optional[str] = None
    flag: Optional[str] = None
    sample_type: Literal["blood", "urine", "stool", "other"] = "other"
    row: int
    section_row: Optional[int] = None  # 所属分组标题的行号
    reference_rows: Optional[list[int]] = None  # 参考范围跨多行时，这些行的行号（由 extraction 核对）


class LlmSection(BaseModel):
    """分组标题（如“甲功三项”）：本行没有自己的结果，下面几行是它的项目。由 extraction.build_items 核对。"""
    row: int
    name: str


class LlmPage(BaseModel):
    items: list[LlmItem]
    sections: list[LlmSection] = []


class LlmError(RuntimeError):
    """message 直接显示给用户。"""


def _request_body(prompt: str, system: str = SYSTEM_PROMPT, schema: Optional[dict] = None,
                  temperature: float = 0) -> dict:
    return {
        "model": settings.llm_model,
        "stream": False,
        "think": False,  # Qwen3 默认会先“思考”，又慢又不需要
        "format": schema or RESPONSE_SCHEMA,
        "options": {"temperature": temperature, "num_ctx": settings.llm_num_ctx},
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
    }


def _post(client: httpx.Client, prompt: str, body: Optional[dict] = None) -> str:
    try:
        r = client.post(f"{settings.llm_base_url}/api/chat", json=body or _request_body(prompt),
                        timeout=settings.llm_timeout_seconds)
    except httpx.ConnectError as e:
        raise LlmError("连接不上本地模型（Ollama），请确认 Ollama 已启动后点“重新处理”") from e
    except httpx.TimeoutException as e:
        raise LlmError(f"本地模型 {settings.llm_timeout_seconds} 秒内没有返回结果") from e
    if r.status_code == 404:
        raise LlmError(f"本地没有模型 {settings.llm_model}，请先运行 ollama pull {settings.llm_model}")
    if r.status_code != 200:
        raise LlmError(f"本地模型返回错误（HTTP {r.status_code}）：{r.text[:200]}")
    return r.json()["message"]["content"]


def extract_items(prompt: str, client: Optional[httpx.Client] = None) -> list[LlmItem]:
    """只要检验项目（不要分组）。"""
    return extract_page(prompt, client).items


def extract_page(prompt: str, client: Optional[httpx.Client] = None) -> LlmPage:
    """发送一页的表格行，返回检验项目和分组。输出不符合 Schema 时重试一次。"""
    own = client is None
    client = client or httpx.Client()
    try:
        last_error: Exception | None = None
        for attempt in (1, 2):
            content = _post(client, prompt)
            try:
                return LlmPage.model_validate(json.loads(content))
            except (json.JSONDecodeError, ValidationError) as e:
                log.warning("LLM 输出不符合格式（第 %s 次）：%s", attempt, e)
                last_error = e
        raise LlmError("本地模型的输出格式不正确（已重试一次）") from last_error
    finally:
        if own:
            client.close()


def chat_json(system: str, prompt: str, schema: dict, client: Optional[httpx.Client] = None,
              temperature: float = 0.2, num_ctx: Optional[int] = None, model: Optional[str] = None) -> dict:
    """通用的结构化调用（例如给新指标写说明，item_ai.py）：返回符合 schema 的 JSON 对象。格式不对重试一次。
    num_ctx / model：健康助手里调用时传助手自己的值——Ollama 换一次 num_ctx 就重新加载一次模型（实测约 8 秒）。"""
    own = client is None
    client = client or httpx.Client()
    try:
        body = _request_body(prompt, system, schema, temperature)
        if num_ctx:
            body["options"]["num_ctx"] = num_ctx
        if model:
            body["model"] = model
        last_error: Exception | None = None
        for attempt in (1, 2):
            try:
                out = json.loads(_post(client, prompt, body))
                if isinstance(out, dict):
                    return out
                last_error = ValueError("不是 JSON 对象")
            except json.JSONDecodeError as e:
                last_error = e
            log.warning("LLM 输出不是 JSON 对象（第 %s 次）：%s", attempt, last_error)
        raise LlmError("本地模型的输出格式不正确（已重试一次）") from last_error
    finally:
        if own:
            client.close()
