"""新指标的说明：检查单确认提交后，指标库里没有的项目会作为本账户的新指标入库（第 9 步）；
这里在后台让本地模型（Ollama，同一个 qwen3.5:9b，不连外网）为它写 3–5 句说明、偏高 / 偏低可能意味着什么，
并从已有的分类里选一个，这样指标说明页和指标追踪（按分类分组）里都能看到。

- 只写说明文字和分类，**不改任何数值、单位和参考范围**；
- explanation_source = "ai"，指标说明页注明“由 AI 生成，尚未核实”；
- 已经有说明的（用户写的、或之前生成过的）不覆盖；
- 失败只记日志（Ollama 没开等），不影响已入库的结果。
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any, Optional

log = logging.getLogger(__name__)

AI_SOURCE = "ai"
OTHER = "other"   # 模型认为哪个分类都不合适
MAX_LEN = {"description": 400, "high_meaning": 300, "low_meaning": 300}

SYSTEM_PROMPT = """你是检验医学科普助手，为普通家庭用户解释化验单上的一个检验指标。要求：
1. 用通俗的简体中文，不用专业术语堆砌。
2. description：3–5 句，说明这个指标测的是什么、反映身体哪方面的情况。
3. high_meaning：偏高（定性项目为阳性）可能意味着什么，2–3 句；low_meaning：偏低（定性项目为阴性）可能意味着什么，2–3 句。没有临床意义时写“一般没有特别意义”。
4. 只写可能的原因，不下诊断；不写任何处方药名称和剂量；提醒结合医生意见。
5. 如果你不确定这个指标是什么（名称可能是识别错误或很少见），description 写“这是一个不常见的检验项目，具体意义请咨询开单医生。”，high_meaning 和 low_meaning 写“请咨询医生。”，不要编造。
6. category：从给出的分类编码里选一个最合适的；都不合适就填 other。
只输出 JSON。"""

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "description": {"type": "string"},
        "high_meaning": {"type": "string"},
        "low_meaning": {"type": "string"},
        "category": {"type": "string"},
    },
    "required": ["description", "high_meaning", "low_meaning", "category"],
}


@dataclass(frozen=True)
class NewItemInfo:
    name: str
    unit: str = ""
    sample: str = ""          # 血液 / 尿液 / 粪便
    ref_text: str = ""        # 报告上印的参考范围（帮助模型判断是什么指标）
    qualitative: bool = False
    raw_name: str = ""        # 报告上的原文（名称是 AI 翻译的中文名时，如 Nucleated RBC → 有核红细胞）


def build_prompt(info: NewItemInfo, categories: list[tuple[str, str]]) -> str:
    cats = "；".join(f"{code}={name}" for code, name in categories)
    lines = [f"检验项目名称：{info.name}"]
    if info.raw_name and info.raw_name != info.name:
        lines.append(f"报告上的原文：{info.raw_name}")
    if info.sample:
        lines.append(f"标本：{info.sample}")
    if info.unit:
        lines.append(f"单位：{info.unit}")
    if info.ref_text:
        lines.append(f"报告上的参考范围：{info.ref_text}")
    lines.append("结果类型：" + ("定性（阴性/阳性）" if info.qualitative else "数值"))
    lines.append(f"可选的分类编码：{cats}；other=其他")
    return "\n".join(lines)


@dataclass(frozen=True)
class Explanation:
    description: str
    high_meaning: str
    low_meaning: str
    category: Optional[str]   # 已有分类的编码；None = 不归类（显示在“其他”）


def _clean(text: Any, limit: int) -> str:
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    s = s.replace("字典", "指标库")   # 界面上不出现“字典”
    return s[:limit].rstrip()


def parse_answer(data: dict[str, Any], category_codes: set[str]) -> Optional[Explanation]:
    """检查模型的回答；说明为空时返回 None（不写入）。分类不在给出的列表里 → 不归类。"""
    desc = _clean(data.get("description"), MAX_LEN["description"])
    if len(desc) < 8:
        return None
    cat = str(data.get("category") or "").strip()
    return Explanation(desc, _clean(data.get("high_meaning"), MAX_LEN["high_meaning"]),
                       _clean(data.get("low_meaning"), MAX_LEN["low_meaning"]),
                       cat if cat in category_codes and cat != OTHER else None)


SAMPLE_NAMES = {"blood": "血液", "urine": "尿液", "stool": "粪便"}


def describe_new_items(codes: list[str]) -> int:
    """后台任务：为这些新指标（入库时新建的，见 store_db.write 返回的 new_items）补充说明和分类。返回写入了几个。"""
    from sqlmodel import Session, select

    from app.db import engine
    from app.models import ItemCategory, ItemCategoryLink, TestItemMaster, TestResult
    from app.services import llm

    done = 0
    with Session(engine) as s:
        cats = s.exec(select(ItemCategory).order_by(ItemCategory.sort_order)).all()
        by_code = {c.code: c for c in cats}
        for code in codes:
            item = s.exec(select(TestItemMaster).where(TestItemMaster.code == code)).first()
            if item is None or not item.is_custom or item.description:
                continue
            r = s.exec(select(TestResult).where(TestResult.item_id == item.id)).first()
            info = NewItemInfo(item.name_cn, item.std_unit or "", SAMPLE_NAMES.get(item.context or "blood", "血液"),
                               (r.ref_text if r else "") or "",
                               str(getattr(item.default_result_type, "value", item.default_result_type)) == "qualitative",
                               (r.raw_name if r else "") or "")
            try:
                data = llm.chat_json(SYSTEM_PROMPT, build_prompt(info, [(c.code, c.name_cn) for c in cats]), SCHEMA)
            except llm.LlmError as e:
                log.warning("新指标“%s”的说明没有生成：%s", item.name_cn, e)
                continue
            exp = parse_answer(data, set(by_code))
            if exp is None:
                log.warning("新指标“%s”：模型没有给出可用的说明", item.name_cn)
                continue
            item.description, item.high_meaning, item.low_meaning = exp.description, exp.high_meaning, exp.low_meaning
            item.explanation_source = AI_SOURCE
            s.add(item)
            if exp.category and not item.categories:
                s.add(ItemCategoryLink(item_id=item.id, category_id=by_code[exp.category].id))
            s.commit()
            done += 1
            log.info("新指标“%s”已由本地模型补充说明（分类：%s）", item.name_cn, exp.category or "其他")
    return done
