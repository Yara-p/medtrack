"""按名称含义对应指标（2026-11-21，用户要求）：识别出的名称在指标库里查不到时（同一指标英文有全称、缩写、
White Blood Count / White Blood Cell 等多种写法；中文也有少见叫法），把这些名称一次交给本地模型
（Ollama，同一个 qwen3.5:9b），让它从指标清单里选一个编码，或者回答 NONE。

- 模型只能选清单里的编码（JSON Schema 的 enum 限定），不会编出新指标；
- 结果存进草稿项目的 llm_match = {name, context, code, name_cn}（code=None 表示模型说都不是；name_cn 是模型给的中文名），
  verify.verify_item 只在名称没变时采用，并标黄色 llm_match 提示用户核对，从不悄悄改；
- 都不是：先用 name_cn 在指标库里再找一次（verify.llm_match），还找不到就标黄“新指标”，
  确认提交时按 name_cn 自动新建（英文原名存为别名），本地模型补充说明（item_ai）。
本文件是纯逻辑（便于测试）；调用模型和读数据库在 pipeline._match_names。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Optional

NONE = "NONE"
MAX_NAMES = 40  # 一次最多问这么多个名称（一份检查单通常只有几个查不到）

SYSTEM_PROMPT = """你是检验医学专家。用户给你化验单上的若干检验项目名称（可能是中文、英文全称、英文缩写，
也可能有识别错字），以及一份指标清单。请为每个名称在清单里找出它指的是哪一个指标。规则：
1. 只能填清单里的编码；名称确实指同一个检验指标时才对应。同义词、全称与缩写、中英文、常见别称都算；
   英文写法只差一两个词也算（White Blood Count = White Blood Cell，Platelets Count = Platelet Count，
   Sodium, Serum = Sodium），医学上的别称也算（Thyrotropin = 促甲状腺激素），中文有一两个错字也算（间按胆红系 = 间接胆红素）。
2. 不确定、或清单里没有这个指标，就填 NONE。宁可填 NONE，也不要猜。
3. 注意区分：百分比和绝对值是不同指标；尿液、粪便里的项目和血液里的同名项目是不同指标；
   超敏 C 反应蛋白和 C 反应蛋白是不同指标；游离和总的激素是不同指标。
4. 每个名称都要给出 name_cn：这个检验项目常用的中文名称（如 Nucleated RBC → 有核红细胞，Anion Gap → 阴离子间隙）；
   原名是中文的，写纠正错字后的中文名。不知道是什么项目时 name_cn 填空字符串，不要编造。
只输出 JSON。"""

_SAMPLE_CN = {"urine": "尿液", "stool": "粪便"}


@dataclass(frozen=True)
class Candidate:
    code: str
    name: str
    abbr: str = ""
    english: str = ""
    context: str = ""   # "" / urine / stool


@dataclass(frozen=True)
class Query:
    index: int          # 草稿 items 里的位置
    name: str
    code: str           # 报告上的缩写（可能为空）
    context: str
    unit: str = ""      # 报告上的单位（模型选的指标单位对不上时不采用）


def english_name(aliases: list[str], limit: int = 2) -> str:
    """别名里最长的 limit 个英文全称（有 4 个以上连续小写字母、没有汉字），用 / 连接。
    取最长的：第一个常是报告里的特殊写法（TSH Reflex Order），全称（Thyroid Stimulating Hormone）对模型更有用。"""
    eng = [a for a in dict.fromkeys(aliases) if re.search(r"[a-z]{4,}", a) and not re.search(r"[一-龥]", a)]
    return " / ".join(sorted(eng, key=lambda a: (-len(a), eng.index(a)))[:limit])


def _context(it: dict[str, Any]) -> str:
    return it.get("sample_type") if it.get("sample_type") in _SAMPLE_CN else ""


def pending(items: list[dict[str, Any]]) -> list[Query]:
    """需要问模型的项目：没匹配上、不是用户改过或加的、还没问过（同一名称 + 样本）。"""
    out = []
    for i, it in enumerate(items):
        name = (it.get("raw_name") or "").strip()
        if not name or it.get("item_code") or it.get("new_item") or it.get("edited") or it.get("added") \
                or it.get("user_item_code"):
            continue
        lm = it.get("llm_match")
        # 已经问过（同一名称 + 样本）就不再问；旧版本的“都不是”没有中文名，重新问一次
        if lm and lm.get("name") == it.get("raw_name") and lm.get("context", "") == _context(it) and \
                (lm.get("code") or "name_cn" in lm):
            continue
        out.append(Query(i, name, (it.get("raw_code") or "").strip(), _context(it), (it.get("unit_raw") or "").strip()))
    return out[:MAX_NAMES]


def build_prompt(queries: list[Query], candidates: list[Candidate]) -> str:
    lines = ["指标清单（编码 | 中文名 | 缩写 | 英文名 | 标本）："]
    for c in candidates:
        lines.append(" | ".join([c.code, c.name, c.abbr or "-", c.english or "-", _SAMPLE_CN.get(c.context, "血液等")]))
    lines.append("")
    lines.append("要对应的名称（序号 | 名称 | 报告上的缩写 | 标本）：")
    for n, q in enumerate(queries, 1):
        lines.append(" | ".join([str(n), q.name, q.code or "-", _SAMPLE_CN.get(q.context, "未注明")]))
    lines.append("")
    lines.append("请按序号逐个回答 matches：[{\"no\": 序号, \"code\": 编码或 NONE, \"name_cn\": 中文名称}]。")
    return "\n".join(lines)


def counted(sch: dict[str, Any], n: Optional[int]) -> dict[str, Any]:
    """JSON Schema 的数组限定正好 n 条（2026-11-21：只问一两个名称时，模型常回空列表 []，名称就没有中文名）。"""
    if not n:
        return sch
    prop = next(iter(sch["properties"]))
    arr = {**sch["properties"][prop], "minItems": n, "maxItems": n}
    return {**sch, "properties": {**sch["properties"], prop: arr}}


def schema(codes: list[str], n: Optional[int] = None) -> dict[str, Any]:
    return counted({
        "type": "object",
        "properties": {"matches": {"type": "array", "items": {
            "type": "object",
            "properties": {"no": {"type": "integer"}, "code": {"type": "string", "enum": [*codes, NONE]},
                           "name_cn": {"type": "string"}},
            "required": ["no", "code", "name_cn"],
        }}},
        "required": ["matches"],
    }, n)


def clean_name_cn(text: Any) -> Optional[str]:
    """模型给的中文名：去掉空白和首尾标点，必须有汉字、不超过 32 个字，否则不用。"""
    s = re.sub(r"\s+", "", str(text or "")).strip("，。、；：:;,.\"'“”")
    m = re.fullmatch(r"[（(]([^（）()]+)[）)](.+)", s)  # 模型有时把“（仪器法）”写在最前面 → 挪到末尾
    if m:
        s = f"{m.group(2)}（{m.group(1)}）"
    return s if s and re.search(r"[一-龥]", s) and len(s) <= 32 else None


@dataclass(frozen=True)
class Answer:
    code: Optional[str]       # 清单里的编码；None = 模型说都不是
    name_cn: Optional[str]    # 模型给的中文名（都不是时用它在指标库里再找一次，找不到就按它新建）


# —— 游离 / 总：不同的检验（Free Estradiol ≠ 雌二醇 E2，2026-11-21 模型曾选错）。确定性规则，不靠模型自觉 ——
_FREE_RE = re.compile(r"free|游离")
_TOTAL_RE = re.compile(r"total|总")


def _fold(text: str) -> str:
    return re.sub(r"\s+", "", (text or "").lower())


def qualifier_conflict(query: str, target: list[str]) -> bool:
    """query（报告上的名称，可加模型给的中文名）和目标指标的名称/别名（target）在“游离 / 总”上对不上：
    原名有 Free/游离、目标的名称和别名都没有 → 冲突；原名只有 Total/总（没有游离）、目标是游离的 → 冲突。
    游离/总比值（Free/Total PSA）两边都有“游离”，不算冲突。"""
    q, t = _fold(query), " ".join(_fold(x) for x in target)
    q_free, t_free = bool(_FREE_RE.search(q)), bool(_FREE_RE.search(t))
    if q_free:
        return not t_free
    return bool(_TOTAL_RE.search(q)) and t_free


def parse_answer(data: dict[str, Any], queries: list[Query], codes: set[str]) -> dict[int, Answer]:
    """→ {草稿项目位置: Answer}。序号不对、编码不在清单里的当作没回答（不记录，下次还会问）。"""
    out: dict[int, Answer] = {}
    for m in data.get("matches") or []:
        if not isinstance(m, dict):
            continue
        no, code = m.get("no"), str(m.get("code") or "").strip()
        if not isinstance(no, int) or not 1 <= no <= len(queries):
            continue
        q = queries[no - 1]
        if code == NONE or code in codes:
            out.setdefault(q.index, Answer(code if code in codes else None, clean_name_cn(m.get("name_cn"))))
    return out


# —— 第二问：清单里都没有的名称，翻译成中文名（第一问里模型常把 name_cn 留空，单独问翻译可靠得多）——
TRANSLATE_PROMPT = """你是检验医学专家。把化验单上的检验项目名称（多为英文全称或缩写）翻译成国内化验单上常用的中文检验项目名称。规则：
1. 名称要完整、具体，保留原名里区分不同检验的限定词：Absolute / # → “绝对值”，% / Percent → “百分比”，Count → “计数”，Free → “游离…”，Total → “总…”，
   Auto / Automated → 名称末尾注明“（仪器法）”，Manual → 末尾“（手工法）”，Urine / Serum 等标本写在名称前（尿…、血清…）。
2. 同一批名称里不同的检验必须翻译成不同的中文名；也不要和“已有指标”里的名称相同，除非确实就是那个检验。
3. 只写名称本身，不加解释、不加英文；看不出是什么检验项目时填空字符串，不要编造。只输出 JSON。"""

TRANSLATE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"names": {"type": "array", "items": {
        "type": "object", "properties": {"no": {"type": "integer"}, "name_cn": {"type": "string"}},
        "required": ["no", "name_cn"]}}},
    "required": ["names"],
}


def translate_prompt(queries: list[Query], existing: Optional[list[str]] = None,
                     report_items: Optional[list[str]] = None) -> str:
    """existing：指标库和本账户已有的指标名（译名不要和它们重名，除非就是那个检验）。
    report_items：同一份检查单上的其他项目名，连同每个名称的单位一起帮模型判断是什么检验
    （2026-11-21：只看缩写，Uibc 被译成“尿白细胞计数”，% Sat 译成“血清白蛋白饱和度”；有了“铁、总铁结合力”才译对）。"""
    lines = [f"已有指标：{'、'.join(dict.fromkeys(existing))}", ""] if existing else []
    if report_items:
        lines += [f"同一份化验单上的其他项目（帮助判断是什么检验）：{'、'.join(dict.fromkeys(report_items))}", ""]
    lines.append("要翻译的名称（序号 | 名称 | 报告上的缩写 | 标本 | 单位）：")
    for n, q in enumerate(queries, 1):
        lines.append(" | ".join([str(n), q.name, q.code or "-", _SAMPLE_CN.get(q.context, "未注明"), q.unit or "-"]))
    return "\n".join(lines)


def report_items(items: list[dict[str, Any]], skip: set[int], limit: int = 60) -> list[str]:
    """同一份检查单上的其他项目名（标准名，没对上的用原名），给翻译做参考。"""
    out = [it.get("item_name") or it.get("raw_name") or "" for i, it in enumerate(items) if i not in skip]
    return [n for n in dict.fromkeys(out) if n][:limit]


def parse_translation(data: dict[str, Any], queries: list[Query]) -> dict[int, str]:
    """→ {草稿项目位置: 中文名}；空的、不像中文名的不要。"""
    out: dict[int, str] = {}
    for m in data.get("names") or []:
        if isinstance(m, dict) and isinstance(m.get("no"), int) and 1 <= m["no"] <= len(queries):
            name = clean_name_cn(m.get("name_cn"))
            if name:
                out.setdefault(queries[m["no"] - 1].index, name)
    return out


def merge(answers: dict[int, Answer], names: dict[int, str]) -> dict[int, Answer]:
    """第二问的中文名补进“都不是”的回答。"""
    return {i: (Answer(None, names[i]) if a.code is None and i in names else a) for i, a in answers.items()}


def apply(items: list[dict[str, Any]], queries: list[Query], answers: dict[int, Answer]) -> list[dict[str, Any]]:
    """把回答写进 llm_match（返回新列表，输入不改）。"""
    by_index = {q.index: q for q in queries}
    out = [dict(it) for it in items]
    for i, a in answers.items():
        q = by_index[i]
        out[i]["llm_match"] = {"name": items[i].get("raw_name"), "context": q.context, "code": a.code,
                               "name_cn": a.name_cn}
    return out


# —— 第三问：同一份检查单里几行对应到同一个指标，其中有模型对应的行（2026-11-21，用户要求）——
# 把这几行的原名、结果、单位、参考范围一起给模型，判断“模型对应的那几行”是不是就是这个指标；
# 不是的给一个更具体、互不相同的中文名（之后按新指标处理）。只在出现这种重复时才问，每行只问一次。
SPLIT_PROMPT = """你是检验医学专家。下面几行来自同一份化验单，都被对应到了同一个指标。请根据名称、结果数值、单位和参考范围判断：
标为“待判断”的每一行，是不是就是这个指标本身（is_this_item）。规则：
1. 名称里有区分不同检验的限定词时就不是同一个检验：游离 / 总、百分比 / 绝对值、计数 / 比值、尿液 / 血液、超敏 / 普通等；
   同一个检验的参考范围数量级应该相近，差十倍以上多半是不同的检验。
2. 不是（is_this_item=false）就给 name_cn：这个检验更具体的中文名称（如 游离雌二醇），不能和这几行里其他行的名称相同。
3. 确实是同一个检验（例如同一项测了两次、换了写法），is_this_item=true，name_cn 填空字符串。只输出 JSON。"""

SPLIT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"rows": {"type": "array", "items": {
        "type": "object",
        "properties": {"no": {"type": "integer"}, "is_this_item": {"type": "boolean"}, "name_cn": {"type": "string"}},
        "required": ["no", "is_this_item", "name_cn"]}}},
    "required": ["rows"],
}
_AI_SOURCES = ("llm", "llm_new")


def askable(it: dict[str, Any]) -> bool:
    """模型对应的行、名称没被改过、这一组还没问过。"""
    lm = it.get("llm_match") or {}
    return it.get("match_source") in _AI_SOURCES and not (it.get("edited") or it.get("added")) \
        and lm.get("name") == it.get("raw_name") and "split" not in lm


def split_groups(items: list[dict[str, Any]]) -> list[list[int]]:
    """要问第三问的重复组（下标）：组里至少有一行可以问。"""
    from app.services.duplicates import find_groups
    return [g for g in find_groups(items) if any(askable(items[i]) for i in g)]


def split_prompt(items: list[dict[str, Any]], group: list[int], target: str) -> str:
    lines = [f"这几行都被对应到了「{target}」：",
             "序号 | 报告上的名称 | 结果 | 单位 | 参考范围 | 状态"]
    for n, i in enumerate(group, 1):
        it = items[i]
        lines.append(" | ".join([str(n), it.get("raw_name") or "-", it.get("raw_value") or "-",
                                 it.get("unit") or it.get("unit_raw") or "-", it.get("ref_text") or "-",
                                 "待判断" if askable(it) else "已确定"]))
    lines.append("")
    lines.append("请只回答“待判断”的行：rows：[{\"no\": 序号, \"is_this_item\": true/false, \"name_cn\": 更具体的中文名}]。")
    return "\n".join(lines)


def parse_split(data: dict[str, Any], items: list[dict[str, Any]], group: list[int],
                target: str) -> dict[int, Optional[str]]:
    """→ {草稿项目位置: 新中文名（None = 模型说就是这个指标）}。只收“待判断”的行；
    说“不是”却没给出可用的、和目标及其他行都不同的中文名 → 当作没回答。"""
    from app.services.text_norm import normalize_alias
    taken = {normalize_alias(target)}
    out: dict[int, Optional[str]] = {}
    for m in data.get("rows") or []:
        if not isinstance(m, dict) or not isinstance(m.get("no"), int) or not 1 <= m["no"] <= len(group):
            continue
        i = group[m["no"] - 1]
        if i in out or not askable(items[i]):
            continue
        if m.get("is_this_item") is True:
            out[i] = None
            continue
        name = clean_name_cn(m.get("name_cn"))
        if name and normalize_alias(name) not in taken:
            taken.add(normalize_alias(name))
            out[i] = name
    return out


def apply_split(items: list[dict[str, Any]], answers: dict[int, Optional[str]]) -> list[dict[str, Any]]:
    """写进 llm_match：不是这个指标 → code=None、name_cn=新名称（verify 按新名称再找，找不到就是新指标）；
    就是 → 照旧。两种都记 split，不再问。"""
    out = [dict(it) for it in items]
    for i, name in answers.items():
        lm = dict(out[i].get("llm_match") or {})
        if name:  # not_code：模型说不是的那个指标，按新名称再找时不能又落回它（雌二醇（超敏）→ 去掉括号又是雌二醇）
            lm.update(code=None, name_cn=name, split=True, not_code=out[i].get("item_code"))
        else:
            lm["split"] = False
        out[i]["llm_match"] = lm
    return out
