"""把 LLM 的逐字照抄结果变成草稿（Report.draft_json）。纯函数，不依赖数据库和网络。

- LLM 只照抄字符串并指出行号（R 行号 = 我们发给它的表格行编号）；
  这里在那一行里找回每个字段所在的 OCR 段（line_id、bbox），并解析数字。
- 医院、患者、采样时间用正则从 OCR 文字里找：实测三个模型都会编造这些信息。
- 解析不了的不猜，留原文并记一条 issue，确认页让用户核对。
"""
from __future__ import annotations

import logging
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Iterable, Optional

from app.enums import Comparator, ResultType
from app.services.abnormal import classify_qualitative
from app.services.ocr_layout import Row

log = logging.getLogger(__name__)

DRAFT_VERSION = 1


def norm(text: Optional[str]) -> str:
    """比较用：全角转半角、去掉所有空白。"""
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text or ""))


def issue(code: str, level: str, message: str) -> dict[str, str]:
    """level: red（必须核对）/ yellow（建议核对）。"""
    return {"code": code, "level": level, "message": message}


# —— 发给 LLM 的输入 ——
def render_rows(rows: list[Row]) -> str:
    """每行以 R 行号开头（从 1 开始，对应 rows 的下标 + 1）；不同栏之间加分隔标题。"""
    out, block = [], None
    for i, r in enumerate(rows, 1):
        if r.block != block:
            block = r.block
            out.append("=== 表头以上 ===" if block == 0 else f"=== 栏 {block} ===")
        out.append(f"R{i}: " + " | ".join(r.cells))
    return "\n".join(out)


# —— 结果 ——
_NUM = r"[-+]?\d+(?:\.\d+)?"
_CMP = {"<": Comparator.lt, "＜": Comparator.lt, "<=": Comparator.le, "≤": Comparator.le,
        ">": Comparator.gt, "＞": Comparator.gt, ">=": Comparator.ge, "≥": Comparator.ge}
_FLAG_SUFFIX = re.compile(rf"^(?P<body>[<>≤≥]=?\s*{_NUM}|{_NUM})\s*(?P<flag>[↑↓]{{1,2}}|[HL]{{1,2}})$", re.I)


@dataclass
class ParsedResult:
    result_type: ResultType
    value_num: Optional[float] = None
    comparator: Optional[Comparator] = None
    value_text: Optional[str] = None
    flag: Optional[str] = None  # 结果里自带的标记，如 “8.2↑”


def parse_result(raw: str) -> ParsedResult:
    s = norm(raw)
    flag = None
    m = _FLAG_SUFFIX.match(s)
    if m:
        s, flag = m.group("body"), m.group("flag")
    if re.fullmatch(_NUM, s):
        return ParsedResult(ResultType.numeric, value_num=float(s), flag=flag)
    m = re.fullmatch(rf"(<=|>=|[<>≤≥])({_NUM})", s)
    if m:
        return ParsedResult(ResultType.range, value_num=float(m.group(2)), comparator=_CMP[m.group(1)], flag=flag)
    if classify_qualitative(s) != "unknown":
        return ParsedResult(ResultType.qualitative, value_text=raw.strip(), flag=flag)
    return ParsedResult(ResultType.text, value_text=raw.strip(), flag=flag)


# —— 参考范围 ——
@dataclass
class ParsedRef:
    low: Optional[float] = None
    high: Optional[float] = None
    flag: Optional[str] = None  # 范围前面粘着的箭头，如 “↑0~1.71”
    parsed: bool = False


def parse_reference(raw: Optional[str]) -> ParsedRef:
    s = norm(raw)
    if not s:
        return ParsedRef()
    flag = None
    m = re.match(r"^([↑↓]{1,2})(.*)$", s)
    if m:
        flag, s = m.group(1), m.group(2)
    s = re.sub(r":1$", "", s)  # 比值项 “(1.2-2.4):1”
    s = s.strip("()（）[]")
    m = re.fullmatch(rf"({_NUM})(?:-|~|～|—|–|－|至)+(\+?{_NUM})", s)
    if m:
        low, high = float(m.group(1)), float(m.group(2))
        if low <= high:
            return ParsedRef(low, high, flag, True)
        return ParsedRef(flag=flag)  # 下限大于上限，多半是识别错了，不猜
    m = re.fullmatch(rf"(<=|>=|[<>≤≥])({_NUM})", s)
    if m:
        v = float(m.group(2))
        if m.group(1) in ("<", "<=", "≤"):
            return ParsedRef(None, v, flag, True)
        return ParsedRef(v, None, flag, True)
    if classify_qualitative(s) != "unknown":
        return ParsedRef(flag=flag, parsed=True)  # 定性参考值（阴性），只保留原文
    return ParsedRef(flag=flag)


# —— 分段的参考范围（“冠心病或脑梗死：<1.4mmol/L，……，健康人：<4.11mmol/L”、“≥60岁 5.00-20.00”）——
_RANGE_PART = rf"(?:<=|>=|[<>≤≥])\s*{_NUM}|{_NUM}\s*(?:-|~|～|—|–|－|至)+\s*{_NUM}"
_AGE_LABEL = r"(?:\d+\s*(?:-|~|～|—|至)\s*\d+\s*岁|(?:<=|>=|[<>≤≥])\s*\d+\s*岁|\d+\s*岁以[上下])"
_OPTION_RE = re.compile(
    # 年龄条件后面可以直接跟范围；文字条件后面必须有冒号（“提示：PGI<70”里的 PGI 不是条件）
    rf"(?P<label>{_AGE_LABEL}|[^：:，,；;。|<>≤≥\d\s][^：:，,；;。|<>≤≥]{{0,29}}?(?=\s*[：:]))\s*[：:|]?\s*(?P<range>{_RANGE_PART})")
DEFAULT_GROUPS = ("健康人", "正常人", "一般人群", "普通人群", "健康成人")


def _age_bounds(label: str) -> Optional[tuple[float, float]]:
    s = re.sub(r"^(?:男|女)性?", "", norm(label))  # “男18-150岁”：性别后面跟年龄
    if m := re.fullmatch(r"(\d+)(?:-|~|～|—|至)(\d+)岁", s):
        return float(m.group(1)), float(m.group(2))
    if m := re.fullmatch(r"(<=|>=|[<>≤≥])(\d+)岁", s):
        v = float(m.group(2))
        return (v, 999.0) if m.group(1) in (">", ">=", "≥") else (0.0, v)
    if m := re.fullmatch(r"(\d+)岁以([上下])", s):
        v = float(m.group(1))
        return (v, 999.0) if m.group(2) == "上" else (0.0, v)
    return None


# 英文报告的分段条件 → 中文（固定对照表，确定、免费；表里没有的词保留英文）。原文存在分段的 label_raw 里。
_REF_LABEL_WORDS = [
    # 条件不能以数字开头，1st Trimester 读出来是 st Trimester
    (r"(?:1st|^st|first)\s*trimester", "孕早期"), (r"(?:2nd|^nd|second)\s*trimester", "孕中期"),
    (r"(?:3rd|^rd|third)\s*trimester", "孕晚期"),
    (r"post-?\s*menopaus\w*(?:\s*(?:phase|stage|women|females?))?", "绝经后"),
    (r"pre-?\s*menopaus\w*(?:\s*(?:phase|stage|women|females?))?", "绝经前"),
    (r"follicular\s*(?:phase|stage)?", "卵泡期"), (r"luteal\s*(?:phase|stage)?", "黄体期"),
    (r"(?:ovulat\w*|mid-?\s*cycle)\s*(?:phase|stage|peak)?", "排卵期"),
    (r"pregnan\w*", "孕期"), (r"\badults?\b", "成人"), (r"\b(?:child(?:ren)?|pediatrics?)\b", "儿童"),
    (r"\bfemales?\b", "女"), (r"\bmales?\b", "男"),
    # 年龄：(18yr - 150yr)、18-150 years → 18-150岁
    (r"\(?\s*(\d+)\s*(?:yrs?|y|years?)?\s*(?:-|to)\s*(\d+)\s*(?:yrs?|y|years?)\s*\)?", r"\1-\2岁"),
]


def translate_ref_label(label: str) -> str:
    """Follicular Stage → 卵泡期，Postmenopausal Phase → 绝经后，Males (18yr - 150yr) → 男18-150岁。"""
    out = label
    for pat, cn in _REF_LABEL_WORDS:
        out = re.sub(pat, cn, out, flags=re.I)
    out = re.sub(r"\s*([一-龥])\s*", r"\1", out).strip()  # 汉字两边的空格去掉
    return out


def parse_ref_options(text: Optional[str]) -> list[dict[str, Any]]:
    """按“条件：范围”拆开。条件之后的单位文字（含医院自己的错字 mmom/L）不参与计算。拆不出两段以上
    （或一段带年龄条件）的不算分段。"""
    s = unicodedata.normalize("NFKC", text or "")
    out = []
    for m in _OPTION_RE.finditer(s):
        raw = m.group("label").strip(" |")
        label = translate_ref_label(raw)
        p = parse_reference(m.group("range"))
        if label and p.parsed and (p.low is not None or p.high is not None):
            out.append({"label": label, "text": m.group("range").strip(), "low": p.low, "high": p.high,
                        "age": list(b) if (b := _age_bounds(label)) else None,
                        **({"label_raw": raw} if label != raw else {})})
    if len(out) >= 2 or (len(out) == 1 and (out[0]["age"] or _sex_of(out[0]["label"]))):
        return out
    return []


def _sex_of(label: str) -> Optional[str]:
    s = norm(label)
    if (m := re.match(r"(男|女)性?", s)) and _age_bounds(s[m.end():] or "x") is not None:
        s = m.group(0)  # “男18-150岁”
    return {"男": "male", "男性": "male", "女": "female", "女性": "female"}.get(s)


def choose_ref_option(options: list[dict], age: Optional[int], sex: Optional[str] = None) -> Optional[int]:
    """默认用哪一段（下标）：按性别、年龄分的按报告上的性别、年龄选；按人群分的用“健康人”一类。选不出返回 None。"""
    if sex is not None:
        hits = [i for i, o in enumerate(options) if _sex_of(o["label"]) == sex]
        if len(hits) > 1 and age is not None:  # 同一性别再按年龄分（男18-150岁 / 男10-17岁）
            hits = [i for i in hits if options[i]["age"] and options[i]["age"][0] <= age <= options[i]["age"][1]]
        if len(hits) == 1:
            return hits[0]
    if age is not None:
        hits = [i for i, o in enumerate(options) if o["age"] and o["age"][0] <= age <= o["age"][1]]
        if len(hits) == 1:
            return hits[0]
    hits = [i for i, o in enumerate(options) if any(g in o["label"] for g in DEFAULT_GROUPS)]
    return hits[0] if len(hits) == 1 else None


def resolve_reference(raw: Optional[str], age: Optional[int] = None,
                      sex: Optional[str] = None) -> tuple[ParsedRef, list[dict], Optional[dict]]:
    """返回（用于判断异常的范围, 分段, 提示）。普通范围照旧；分段的选默认一段并提示；都不是的照旧 unparsed。"""
    ref = parse_reference(raw)
    if ref.parsed or not raw:
        return ref, [], None
    options = parse_ref_options(raw)
    if not options:
        return ref, [], None
    i = choose_ref_option(options, age, sex)
    for k, o in enumerate(options):
        o["default"] = k == i
    if i is None:
        return ParsedRef(flag=ref.flag, parsed=True), options, issue(
            "ref_options", "yellow", "参考范围按条件分段（" + "；".join(o["label"] for o in options) + "），确认时请选择适用的一段")
    o = options[i]
    why = ("按性别" if _sex_of(o["label"]) else f"按年龄 {age} 岁" if o["age"] and age is not None else "按一般人群")
    return ParsedRef(o["low"], o["high"], ref.flag, True), options, issue(
        "ref_options", "yellow", f"参考范围按条件分段，{why}暂用“{o['label']}：{o['text']}”，请确认")


# —— 日期时间 ——
@dataclass
class DateParse:
    value: Optional[datetime] = None
    candidates: list[datetime] = field(default_factory=list)  # 多种合法拆法时列出，不猜
    has_time: bool = False


_DATE_HEAD = re.compile(r"(\d{4})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*")
_TIME = re.compile(r"(\d{1,2}):(\d{2})(?::(\d{2}))?")


def _make(y: int, mo: int, d: int, hh: int = 0, mi: int = 0, ss: int = 0) -> Optional[datetime]:
    try:
        return datetime(y, mo, d, hh, mi, ss)
    except ValueError:
        return None


def parse_datetime(raw: str) -> DateParse:
    """OCR 常丢掉日期和时间之间的空格：2026/10/913:50:12 只能是 10 月 9 日 13:50:12；
    2026/1/112:30 可以是 1 日 12:30 或 11 日 2:30 —— 这种列出候选，不猜。"""
    s = unicodedata.normalize("NFKC", raw or "")
    m = _DATE_HEAD.search(s)
    if not m:
        return DateParse()
    y, mo = int(m.group(1)), int(m.group(2))
    rest = s[m.end():]
    glued = re.match(r"(\d{2,4}):(\d{2})(?::(\d{2}))?", rest)  # 日和小时粘在一起
    if glued:
        digits, mi, ss = glued.group(1), int(glued.group(2)), int(glued.group(3) or 0)
        cands = []
        for k in (1, 2):
            day, hour = digits[:k], digits[k:]
            if 1 <= len(hour) <= 2 and (dt := _make(y, mo, int(day), int(hour), mi, ss)):
                cands.append(dt)
        if len(cands) == 1:
            return DateParse(cands[0], cands, True)
        return DateParse(None, cands, True)
    md = re.match(r"(\d{1,2})\s*日?", rest)
    if not md:
        return DateParse()
    day = int(md.group(1))
    mt = _TIME.match(rest[md.end():].lstrip())
    if mt:
        dt = _make(y, mo, day, int(mt.group(1)), int(mt.group(2)), int(mt.group(3) or 0))
        return DateParse(dt, [dt] if dt else [], dt is not None)
    dt = _make(y, mo, day)
    return DateParse(dt, [dt] if dt else [], False)


# —— 报告信息（正则，不用 LLM）——
_SAMPLE_LABELS = ("采样时间", "采集时间", "检验时间", "采样日期", "采集日期", "检验日期")  # 同义，取第一个
_REPORT_LABELS = ("报告时间", "报告日期")
# 再退一步（体检报告常只印这些）：都没有采样/检验/报告时间时才用，同样黄色提示。
# 总检时间是写总检结论的日子，常比体检（抽血）晚一天，放在最后
_EXAM_LABELS = ("检查时间", "检查日期", "审核时间", "审核日期")
_SUMMARY_LABELS = ("总检时间", "总检日期")
_LATER_LABELS = _EXAM_LABELS + _SUMMARY_LABELS
_FALLBACK_LABELS = _REPORT_LABELS + _LATER_LABELS
_LABEL_RE = re.compile("(" + "|".join(_SAMPLE_LABELS + _FALLBACK_LABELS) + r")\s*[:：]?\s*")
_HOSPITAL_RE = re.compile(r"([一-龥]{2,30}?(?:妇幼保健院|医院|卫生院|医学检验实验室|检验所|检验中心|体检中心))(?![:：])")
# 姓名只取“姓名：”后面的字：遇到“性别”（OCR 常把下一栏粘上来：姓名：张三性别：男）或括号（张三（男））就停。
# 名字末尾的“男/女”不去掉 —— 真名可能以这两个字结尾。
_NAME_RE = re.compile(r"姓\s*名\s*[:：]\s*(?:\|\s*)?([一-龥·]{2,10}?)(?=性\s*别|[^一-龥·]|$)")
_SEX_RE = re.compile(r"(?:性\s*)?别\s*[:：]\s*(?:\|\s*)?(男|女)")
_NAME_SEX_RE = re.compile(r"姓\s*名\s*[:：]\s*(?:\|\s*)?[一-龥·]{2,10}?\s*[(（]\s*(男|女)\s*[)）]")  # 张三（男）
_AGE_RE = re.compile(r"年\s*龄\s*[:：]\s*(?:\|\s*)?(\d{1,3})\s*岁")


def _label_hits(rows: Iterable[Row]):
    """逐个找“标签：日期”，日期可能在同一段，也可能在同一行的下一段。"""
    for r in rows:
        for i, cell in enumerate(r.cells):
            for m in _LABEL_RE.finditer(cell):
                value, lid = cell[m.end():], r.line_ids[i]
                if not re.search(r"\d", value) and i + 1 < len(r.cells):
                    value, lid = r.cells[i + 1], r.line_ids[i + 1]
                yield m.group(1), value.strip(), lid


def find_sampled_at(rows: list[Row]) -> dict[str, Any]:
    """采样/采集/检验时间（同义）优先，都没有或是空的再用报告时间，再没有用审核/检查/总检时间。"""
    hits = [h for h in _label_hits(rows) if parse_datetime(h[1]).candidates]
    chosen = next((h for h in hits if h[0] in _SAMPLE_LABELS), None) or \
        next((h for h in hits if h[0] in _REPORT_LABELS), None) or \
        next((h for h in hits if h[0] in _EXAM_LABELS), None) or \
        next((h for h in hits if h[0] in _SUMMARY_LABELS), None)
    out: dict[str, Any] = {"sampled_at": None, "sampled_at_raw": None, "sampled_at_label": None,
                           "sampled_at_line_id": None, "sampled_at_candidates": [], "sampled_at_issue": None}
    if chosen is None:
        out["sampled_at_issue"] = issue("time_missing", "red", "没有找到采样/检验/报告时间，请手动填写")
        return out
    label, raw, lid = chosen
    p = parse_datetime(raw)
    # 只要日期（用户决定，2026-11-15）：时间一律舍去，存成当天 00:00；几种理解只差时间的不算有歧义
    days = list(dict.fromkeys(day_only(c) for c in p.candidates))
    out.update(sampled_at_raw=raw, sampled_at_label=label, sampled_at_line_id=lid,
               sampled_at_candidates=[d.isoformat() for d in days])
    if len(days) != 1:
        out["sampled_at_issue"] = issue("time_ambiguous", "red", f"日期“{raw}”有多种理解，请选择正确的一个")
        return out
    out["sampled_at"] = days[0].isoformat()
    if label in _FALLBACK_LABELS:
        name = "报告时间" if label in _REPORT_LABELS else f"“{label}”"
        out["sampled_at_issue"] = issue("time_from_report", "yellow", f"报告上没有采样/检验日期，暂用{name}的日期")
    return out


def day_only(dt: datetime) -> datetime:
    """采样时间只保留日期。"""
    return datetime(dt.year, dt.month, dt.day)


def find_hospital(rows: list[Row]) -> tuple[Optional[str], Optional[int]]:
    """只在表头以上（block 0）找，避免把页脚“实验室：发光室”之类当成医院。"""
    for r in rows:
        if r.block != 0:
            continue
        for cell, lid in zip(r.cells, r.line_ids):
            m = _HOSPITAL_RE.search(unicodedata.normalize("NFKC", cell))
            if m:
                return m.group(1), lid
    return None, None


def find_patient(rows: list[Row]) -> dict[str, Any]:
    name = sex = age = None
    for r in rows:
        text = " | ".join(r.cells)
        if name is None and (m := _NAME_RE.search(text)):
            name = m.group(1)
        if sex is None and (m := _SEX_RE.search(text) or _NAME_SEX_RE.search(text)):
            sex = "male" if m.group(1) == "男" else "female"
        if age is None and (m := _AGE_RE.search(text)):
            age = int(m.group(1))  # 只用来选按年龄分段的参考范围；成员年龄以出生日期为准
    return {"patient_name": name, "patient_sex": sex, "patient_age": age}


def build_meta(rows: list[Row]) -> dict[str, Any]:
    """rows：整份报告所有页的行（按页序）。"""
    from app.services.english_meta import fill_missing
    hospital, hospital_lid = find_hospital(rows)
    meta = {**find_sampled_at(rows), "hospital_name": hospital, "hospital_line_id": hospital_lid,
            **find_patient(rows)}
    # 英文检查单：Name / Sex / Collected … 这些英文标签补上中文规则没找到的项
    return fill_missing(meta, [list(zip(r.line_ids, r.cells)) for r in rows])


# —— 检验项目 ——
def _locate(fields: list[Optional[str]], row: Row) -> list[int]:
    """在行里找出各字段所在的 OCR 段。拆开的字段（名称、结果粘在一段）都指向同一段。"""
    found = []
    for lid, cell in zip(row.line_ids, row.cells):
        c = norm(cell)
        # 字段在段里（粘连的段被拆开），或段在字段里（OCR 把一个字段切成了两段；单字符段不算，免得误配）
        if c and any(f and (norm(f) in c or (len(c) >= 2 and c in norm(f))) for f in fields):
            found.append(lid)
    return found


def bbox_of(line_ids: list[int], lines_by_id: dict[int, dict]) -> Optional[list[int]]:
    """几段文字合起来的外框。"""
    return _bbox(line_ids, lines_by_id)


def _bbox(line_ids: list[int], lines_by_id: dict[int, dict]) -> Optional[list[int]]:
    boxes = [lines_by_id[i]["bbox"] for i in line_ids if i in lines_by_id]
    if not boxes:
        return None
    return [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)]


def _row_text(rows: list[Row], r: int) -> str:
    return norm("".join(rows[r - 1].cells)) if 1 <= r <= len(rows) else ""


def has_own_result(it: Any, row: Row) -> bool:
    """这一行有它自己的检验结果：结果能解析成数值/区间/定性，并且在这一行的原文里找得到。"""
    v = norm(it.result)
    return bool(v) and parse_result(it.result).result_type is not ResultType.text and         any(v in norm(c) for c in row.cells)


def check_sections(llm_sections: Iterable[Any], llm_items: list[Any], rows: list[Row]) -> dict[int, str]:
    """核对 LLM 认出的分组标题，返回 {行号: 分组名}。只看结构，不看关键词（各医院格式不同）：
    - 分组名必须在那一行的原文里（名称折到下一行的，连同下一行一起找）；
    - LLM 把同一行既当分组又当项目时，这一行有自己的结果 → 是项目，不认分组；否则是分组。"""
    valid: dict[int, str] = {}
    for sec in llm_sections:
        name = norm(sec.name)
        if not name or not 1 <= sec.row <= len(rows):
            continue
        nxt = _row_text(rows, sec.row + 1)
        # 整行里找；或某一格接着下一行（“血清葡萄糖测定（体检空 | 审核时间…” 下一行 “腹）”）
        if name in _row_text(rows, sec.row) or any(name in norm(c) + nxt for c in rows[sec.row - 1].cells):
            valid[sec.row] = sec.name.strip()
    for it in llm_items:
        if it.row in valid and has_own_result(it, rows[it.row - 1]):
            del valid[it.row]
    return valid


def _section_of(it: Any, row: Optional[Row], rows: list[Row], sections: dict[int, str]) -> Optional[int]:
    """项目所属分组的行号：分组标题要在项目上面，并且在同一栏（或在表头以上的 block 0）。"""
    if row is None:
        return None
    s = getattr(it, "section_row", None)
    if s is None:
        # 模型认出了分组标题，但没给项目填归属（实测会这样）：归到上方最近的、同一栏的分组
        above = [r for r in sections if r < it.row and rows[r - 1].block in (row.block, 0)]
        return max(above) if above else None
    if s not in sections or s >= it.row:
        return None
    return s if rows[s - 1].block in (row.block, 0) else None


_MERGED_NAME = re.compile(rf"[一-龥](?:{_NUM})$")


def merged_name_suspect(name: Optional[str], result: Optional[str], reference: Optional[str]) -> bool:
    """实测：OCR 把“天冬氨酸氨基转24.29”粘成一段，模型没拆开，把参考范围当成了结果、参考范围留空。
    名称以“汉字+数值”结尾、结果是“a-b”形式、没有参考范围 → 可疑（只提示，不改值：糖类抗原125 这类名称本来就带数字）。"""
    return bool(name and result and not reference and _MERGED_NAME.search(norm(name))
                and re.fullmatch(rf"{_NUM}\s*(?:-|~|～|—|–|－)+\s*{_NUM}", norm(result)))


def fix_name(it: Any, row: Optional[Row], section_names: set[str]) -> tuple[str, Optional[dict]]:
    """模型把上面分组标题的名称当成了项目名（“糖化血红蛋白测定”下一行是“糖化血红蛋白”）：
    名称不在本行、却等于某个分组名，而本行恰好只有一个文字段 → 用本行的名称，黄色提示。"""
    from app.services.verify import cell_kind

    if row is None or not it.name or norm(it.name) in norm("".join(row.cells)) or norm(it.name) not in section_names:
        return it.name, None
    skip = {norm(t) for t in (it.code, it.result, it.unit, it.reference, it.flag) if t}
    texts = [c for c in row.cells if cell_kind(c) == "text" and norm(c) not in skip]
    if len(texts) != 1:
        return it.name, None
    return texts[0], issue("name_from_row", "yellow",
                           f"名称已按原图改为“{texts[0]}”（模型给的是上面分组的名称“{it.name}”），请核对")


def check_ref_rows(it: Any, row: Optional[Row], rows: list[Row], anchors: set[int]) -> tuple[Optional[str], list[int], Optional[dict]]:
    """跨行的参考范围（文字在参考范围那一列上下居中排了好几行）。返回（参考范围, 采用的行号, 提示）。
    核对：这些行都在前一个、后一个项目（或分组）之间；除项目本行外每行的文字都在拼好的参考范围里，
    拼好的参考范围又能在这些行的原文里逐字找到（项目本行去掉名称、结果、单位等）。"""
    rr = sorted(set(getattr(it, "reference_rows", None) or []))
    if row is None or not rr or rr == [it.row]:
        return it.reference, [], None
    prev = max((a for a in anchors if a < it.row), default=0)
    nxt = min((a for a in anchors if a > it.row), default=len(rows) + 1)
    own = {norm(t) for t in (it.name, it.code, it.result, it.unit, it.flag) if t}
    parts = [norm("".join(c for c in rows[r - 1].cells if r != it.row or norm(c) not in own))
             for r in rr if 1 <= r <= len(rows)]
    ref = norm(it.reference)
    if ref and len(parts) == len(rr) and all(prev < r < nxt for r in rr) and \
            all(p in ref for p in parts) and ref in "".join(parts):
        return re.sub(r"\s*\n\s*", "", it.reference), rr, None  # 模型拼接时会带上换行
    if ref and ref in norm("".join(row.cells)):  # 其实就在本行
        return it.reference, [], None
    return None, [], issue("ref_rows_unverified", "yellow",
                           f"参考范围“{it.reference}”跨多行，拼接结果与原图对不上，请对照原图填写")


def build_items(llm_items: list[Any], rows: list[Row], lines: list[dict], image_id: int, page_no: int,
                llm_sections: Iterable[Any] = (), patient_age: Optional[int] = None,
                patient_sex: Optional[str] = None) -> list[dict]:
    """llm_items：llm.LlmItem 列表；rows：发给 LLM 的那一页的行（R 行号 = 下标 + 1）；
    llm_sections：llm.LlmSection 列表（分组标题）；patient_age / patient_sex：报告上的年龄、性别，
    只用来给分段的参考范围选默认一段。"""
    lines_by_id = {ln["line_id"]: ln for ln in lines}
    llm_sections = list(llm_sections)
    sections = check_sections(llm_sections, llm_items, rows)
    section_names = {norm(sc.name) for sc in llm_sections}
    anchors = {i.row for i in llm_items} | {sc.row for sc in llm_sections}
    out, seen = [], set()
    for it in llm_items:
        if it.row in sections:  # 分组标题被当成了项目（本行没有自己的结果）
            log.info("第 %s 页 R%s “%s”是分组标题，不是检验项目，已去掉", page_no, it.row, it.name)
            continue
        key = (it.row, norm(it.result))
        if key in seen:  # 同一行同一结果出现两次（实测 4b 会把缩写和中文名各输出一条）
            continue
        seen.add(key)
        issues = []
        row = rows[it.row - 1] if 1 <= it.row <= len(rows) else None
        if row is None:
            line_ids = []
            issues.append(issue("row_invalid", "red", "模型给出的行号不存在，请对照原图核对"))
        else:
            line_ids = _locate([it.name, it.code, it.result, it.unit, it.reference, it.flag], row)
            if not any(norm(it.result) in norm(row.cells[row.line_ids.index(i)]) for i in line_ids):
                issues.append(issue("not_located", "red", "结果在原图对应的行里找不到，请核对"))
        name, name_issue = fix_name(it, row, section_names)
        reference, ref_rows, ref_issue = check_ref_rows(it, row, rows, anchors)
        issues += [i for i in (name_issue, ref_issue) if i]
        for r in ref_rows:  # 确认页高亮时把参考范围的几行也框进去
            if r != it.row:
                line_ids += [lid for lid in rows[r - 1].line_ids if lid not in line_ids]
        res = parse_result(it.result)
        ref, ref_options, options_issue = resolve_reference(reference, patient_age, patient_sex)
        if options_issue:
            issues.append(options_issue)
        flag = it.flag
        if flag and norm(flag) in {"*", "**", "☆", "★"} and norm(name)[:1] in {"*", "☆", "★"}:
            flag = None  # “*胰岛素”的 * 是互认项目标记，不是异常（实测 9b 会把它当成标记）
        if merged_name_suspect(name, it.result, reference):
            issues.append(issue("result_is_range", "red",
                                f"名称“{name}”末尾带着数值，结果“{it.result}”像是参考范围：可能名称和结果粘在一起没有拆开，请对照原图核对"))
        elif res.result_type is ResultType.text:
            issues.append(issue("result_unparsed", "yellow", f"结果“{it.result}”不是常见格式，请核对"))
        if reference and not ref.parsed:
            msg = (f"参考范围是说明文字“{reference}”，无法自动判断异常，请核对" if len(norm(reference)) > 12
                   else f"参考范围“{reference}”无法解析，请核对")
            issues.append(issue("ref_unparsed", "yellow", msg))
        out.append({
            "image_id": image_id, "page_no": page_no, "row": it.row,
            "raw_name": name, "raw_code": it.code, "raw_value": it.result,
            "unit_raw": it.unit, "ref_text": reference, "ref_rows": ref_rows, "ref_options": ref_options,
            "flag_raw": flag or res.flag or ref.flag, "sample_type": it.sample_type,
            "result_type": res.result_type.value, "value_num": res.value_num,
            "comparator": res.comparator.value if res.comparator else None, "value_text": res.value_text,
            "ref_low": ref.low, "ref_high": ref.high,
            "line_ids": line_ids, "bbox": _bbox(line_ids, lines_by_id), "issues": issues,
            "section": sections.get(sec) if (sec := _section_of(it, row, rows, sections)) else None,
            "section_row": sec,
        })
    return out


def merge_page_items(items: list[dict], image_id: int, new_items: list[dict], page_order: dict[int, int]) -> list[dict]:
    """用某一页的新结果替换旧结果，按页序、行号排序后重新编号 id。"""
    kept = [it for it in items if it["image_id"] != image_id] + new_items
    kept.sort(key=lambda it: (page_order.get(it["image_id"], 0), it["row"]))
    return [{**it, "id": i} for i, it in enumerate(kept, 1)]


def carry_sections(items: list[dict], page_order: dict[int, int]) -> list[dict]:
    """分组跨页延续：某页最上面、本页第一个分组之前没有分组的项目，沿用上一页最后一个项目的分组
    （体检报告“血细胞分析”从第 7 页延续到第 8 页）。只在两页页码相邻时延续；延续来的标 section_carried，
    每次先清掉再重新计算（单页重新提取后整份重算）。返回新列表。"""
    out = []
    for it in items:
        it = dict(it)
        if it.get("section_carried"):
            it["section"], it["section_carried"] = None, False
        out.append(it)
    pages = sorted({it["image_id"] for it in out if it.get("image_id") is not None}, key=lambda i: page_order.get(i, 0))
    prev_page, prev_section = None, None
    for p in pages:
        page_items = sorted((it for it in out if it.get("image_id") == p), key=lambda it: it.get("row") or 0)
        adjacent = prev_page is not None and page_order.get(p, 0) == page_order.get(prev_page, 0) + 1
        if adjacent and prev_section:
            for it in page_items:
                if it.get("section"):
                    break
                it["section"], it["section_carried"] = prev_section, True
        prev_page, prev_section = p, (page_items[-1].get("section") if page_items else None)
    return out


def shift_line_ids(items: list[dict], offsets: dict[int, int]) -> list[dict]:
    """某页重新识别后整份报告 line_id 重新编号：其他页的项目按页平移。"""
    out = []
    for it in items:
        d = offsets.get(it["image_id"], 0)
        out.append({**it, "line_ids": [i + d for i in it["line_ids"]]} if d else it)
    return out


def new_draft(model: str) -> dict[str, Any]:
    return {"version": DRAFT_VERSION, "model": model, "meta": {}, "items": []}


# —— 一般项目：身高、体重、BMI（体检单上通常没有参考范围，这一页往往不送 LLM）——
def add_body_items(items: list[dict], rows_by_page: dict[int, list[Row]], ocr_by_page: dict[int, list[dict]],
                   page_order: dict[int, int]) -> list[dict]:
    """在所有页的文字里用正则找身高 / 体重 / BMI（body.find_body），作为普通项目加进草稿（body: True），
    原图上能框出位置。每次先去掉上次加的（用户没改过的），再重新找；草稿里已有同一项目
    （LLM 抽到的、用户改过或添加的）就不再加。返回新列表。"""
    from app.services import body

    kept = [it for it in items if not it.get("body") or it.get("edited")]
    have = {it.get("user_item_code") or it.get("item_code") for it in kept}
    found: dict[str, dict] = {}
    for img_id in sorted(rows_by_page, key=lambda i: page_order.get(i, 0)):
        lines_by_id = {ln["line_id"]: ln for ln in ocr_by_page.get(img_id) or []}
        for code, bv in body.find_body(rows_by_page[img_id]).items():
            if code in have or code in found:
                continue
            res = parse_result(bv.raw_value)
            found[code] = {
                "image_id": img_id, "page_no": page_order.get(img_id), "row": bv.row,
                "raw_name": bv.name, "raw_code": None, "raw_value": bv.raw_value,
                "unit_raw": bv.unit_raw or None, "ref_text": None, "ref_rows": None, "ref_options": None,
                "flag_raw": None, "sample_type": None,
                "result_type": res.result_type.value, "value_num": res.value_num,
                "comparator": None, "value_text": res.value_text, "ref_low": None, "ref_high": None,
                "line_ids": list(bv.line_ids), "bbox": _bbox(list(bv.line_ids), lines_by_id), "issues": [],
                "section": "一般项目", "section_row": None, "body": True}
    if not found and len(kept) == len(items):
        return items
    out = kept + [found[c] for c in body.BODY_CODES if c in found]
    out.sort(key=lambda it: (it.get("image_id") is None, page_order.get(it.get("image_id"), 0), it.get("row") or 0))
    return [{**it, "id": i} for i, it in enumerate(out, 1)]
