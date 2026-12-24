"""美国 Epic MyChart 导出的英文检验报告（PDF 文字层）：按版式直接读出，不用 LLM。纯函数。

2026-11-20 用户要求（33 份样例，tests/fixtures/private 外的个人文件）。每个指标是一张卡片：

    WBC                                   ← 名称（卡片左上，粗体）
    Normal range: 4.00 - 10.00 K/uL       ← 参考范围 + 单位；或 Normal value: Negative；或只有单位；或没有
         [3.47 | Low]                     ← 结果（色块，可带 Low / High）
    ====|=========|====                   ← 色条，下面是坐标轴数字（与参考范围上下限相同，不是结果）
      3.9       5.2
    （医生留言、方法说明等其他文字）

另一种卡片没有色条：名称 / 参考范围或单位 / 缩进的 “Value” / 结果（<1.0、Negative、No value）。
卡片两栏或通栏排列。文字层逐字准确，所以按位置找；找不到结果的卡片不录入（记日志），不猜。
医院、采样日期、姓名也从固定字样里取（Resulting lab: / Collected on / Legal Name:）。
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Optional

log = logging.getLogger(__name__)

# 这些字样同时出现（去掉空白后比较）才按 MyChart 处理
_MARK_RANGE = re.compile(r"MyChart|Normal(range|value):", re.I)
_MARK_DOC = re.compile(r"Collectedon|Collectiondate:", re.I)

NORMAL_RE = re.compile(r"^Normal\s+(range|value)\s*:\s*(.*)$", re.I)
_NUM = r"-?\d+(?:\.\d+)?"
FLAGS = {"low": "L", "high": "H", "l": "L", "h": "H", "ll": "LL", "hh": "HH", "critical low": "LL",
         "critical high": "HH", "abnormal": "异常", "a": "异常"}
_FLAG_WORDS = "|".join(sorted((re.escape(f) for f in FLAGS), key=len, reverse=True))
VALUE_RE = re.compile(rf"^(?P<v>(?:<=|>=|[<>≤≥])?\s*{_NUM})\s*(?P<flag>{_FLAG_WORDS})?$", re.I)
_RANGE_RE = re.compile(rf"^(?P<a>{_NUM})\s*[-–—]\s*(?P<b>{_NUM})\s*(?P<unit>.*)$")
_BOUND_RE = re.compile(rf"^(?P<a>{_NUM})\s*(?P<unit>.*?)\s*or\s+(?P<dir>above|below|greater|less|higher|lower)$", re.I)
_CMP_RE = re.compile(rf"^(?P<cmp><=|>=|[<>≤≥])\s*(?P<a>{_NUM})\s*(?P<unit>.*)$")
# 方向词在前：below 190 mg/dL、less than 5、above 30、greater than 40（严格小于/大于）
_WORD_CMP_RE = re.compile(rf"^(?P<dir>below|under|less\s+than|above|over|greater\s+than|more\s+than)\s+"
                          rf"(?P<a>{_NUM})\s*(?P<unit>.*)$", re.I)
# 说明没有参考范围的句子，后面可能跟着单位：No established reference range mg/dL
_NO_REF_RE = re.compile(r"^(?:no\s+(?:established\s+)?(?:reference\s+)?(?:range|interval|value)s?"
                        r"(?:\s+(?:established|available|defined))?|not\s+(?:established|available|defined)"
                        r"|none\s+established)\s*(?P<unit>.*)$", re.I)
_UNIT_TOKEN = re.compile(r"^[A-Za-zμµ%#/\^\d.\-]{1,16}$")
FOOTER_RE = re.compile(r"^(Ordering provider|Authorizing provider|Collection date|Specimens|Result date|"
                       r"Result status|Resulting lab|MyChart)", re.I)
_UNIT_LINE = re.compile(r"^[^\s]{1,16}$")
_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
_DATE_RE = re.compile(r"\b([A-Za-z]{3})[a-z]*\.?\s+(\d{1,2}),\s*(\d{4})")
_DOB_RE = re.compile(r"DOB:\s*(\d{1,2})/(\d{1,2})/(\d{4})", re.I)


def is_mychart(texts: list[str]) -> bool:
    """texts：整份报告所有文字段。"""
    joined = re.sub(r"\s+", "", "".join(texts))
    return bool(_MARK_RANGE.search(joined) and _MARK_DOC.search(joined))


# —— 版面 ——
@dataclass(frozen=True)
class Line:
    line_id: int
    text: str
    x1: float
    y1: float
    x2: float
    y2: float
    bold: bool = False

    @property
    def h(self) -> float:
        return max(self.y2 - self.y1, 1.0)

    @property
    def cy(self) -> float:
        return (self.y1 + self.y2) / 2


def to_lines(ocr_json: list[dict]) -> list[Line]:
    return [Line(ln["line_id"], ln["text"].strip(), *ln["bbox"], bold=bool(ln.get("bold")))
            for ln in ocr_json if ln["text"].strip()]


@dataclass
class Card:
    name: Line
    left: float = 0.0
    top: float = 0.0
    right: float = 0.0
    bottom: float = 0.0


@dataclass
class CardItem:
    """一张卡片读出的指标（字段都照抄原文，只做拆分）。"""
    name: str
    result: str
    unit: Optional[str]
    reference: Optional[str]
    flag: Optional[str]
    sample_type: str
    line_ids: list[int]
    cells: list[str]                 # 这几段原文（行内查找用）
    note: Optional[str] = None       # 不录入的原因（没有结果、文字结果……）


def _is_value_label(ln: Line) -> bool:
    return ln.text.lower() == "value"


def _aligned(a: Line, b: Line) -> bool:
    return abs(a.x1 - b.x1) <= 0.5 * min(a.h, b.h)


def _directly_below(upper: Line, lower: Line, gap: float = 1.5) -> bool:
    return lower.y1 >= upper.y1 + 0.5 * upper.h and lower.y1 - upper.y2 <= gap * upper.h


def _card_names(lines: list[Line]) -> list[Line]:
    """卡片名称。PDF 文字层有字重时：名称是粗体（结果也是粗体，但结果是数字或紧跟在 “Value” 下面）。
    没有字重信息（旧上传）时：“Normal range/value” 正上方左对齐的一行，或缩进的 “Value” 左上方的名称。"""
    labels = [ln for ln in lines if _is_value_label(ln)]
    if any(ln.bold for ln in lines):
        return [ln for ln in lines if ln.bold and not VALUE_RE.match(ln.text) and not FOOTER_RE.match(ln.text)
                and not any(_directly_below(v, ln) and abs(v.x1 - ln.x1) < 2 * ln.h for v in labels)]
    names: dict[int, Line] = {}
    for n in lines:
        if NORMAL_RE.match(n.text):
            up = [ln for ln in lines if ln is not n and _aligned(ln, n)
                  and n.y1 >= ln.y2 - 0.3 * n.h and n.y1 - ln.y2 <= 1.5 * n.h]
            above = max(up, key=lambda l: l.y2, default=None)
            if above is not None and _UNIT_LINE.match(above.text):       # 名称 / 单位 / Normal range
                higher = [ln for ln in lines if _aligned(ln, above) and ln.y2 <= above.y1 + 0.3 * above.h
                          and above.y1 - ln.y2 <= 1.5 * above.h]
                above = max(higher, key=lambda l: l.y2, default=above)
            if above is not None and not NORMAL_RE.match(above.text):
                names[above.line_id] = above
    for v in labels:
        up = [ln for ln in lines if ln.x1 < v.x1 - 0.3 * v.h and v.x1 - ln.x1 < 8 * v.h
              and ln.y2 <= v.y1 + 0.3 * v.h and v.y1 - ln.y2 <= 2.5 * v.h]
        u = max(up, key=lambda l: l.y2, default=None)
        if u is None or any(u.line_id == k or (_aligned(n, u) and n.y1 <= u.y1 and u.y1 - n.y2 < 4 * u.h)
                            for k, n in names.items()):
            continue
        higher = [ln for ln in lines if _aligned(ln, u) and ln.y2 <= u.y1 + 0.3 * u.h and u.y1 - ln.y2 <= 1.5 * u.h]
        w = max(higher, key=lambda l: l.y2, default=None)
        name = w if w is not None and _UNIT_LINE.match(u.text) and not VALUE_RE.match(w.text) else u
        names[name.line_id] = name
    return list(names.values())


def find_cards(lines: list[Line], width: float, height: float) -> list[Card]:
    out = [Card(n) for n in sorted(_card_names(lines), key=lambda n: (n.y1, n.x1))]
    footer = [ln for ln in lines if FOOTER_RE.match(ln.text)]
    for c in out:
        h = c.name.h
        c.left, c.top = c.name.x1 - 0.5 * h, c.name.y1 - 0.3 * h
        below = [o.name.y1 for o in out if o is not c and abs(o.name.x1 - c.name.x1) < 3 * h and o.name.y1 > c.name.y1]
        below += [f.y1 for f in footer if f.y1 > c.name.y1 and f.x1 < c.name.x1 + 3 * h]
        c.bottom = min(below, default=height) - 0.3 * h
    for c in out:
        side = [o.left for o in out if o.left > c.left + 3 * c.name.h and o.top < c.bottom and o.bottom > c.top]
        c.right = min(side, default=width)
    return out


def _row_join(lines: list[Line]) -> list[tuple[str, list[Line]]]:
    """同一行（竖直重叠）的几段按从左到右拼起来。"""
    rows: list[list[Line]] = []
    for ln in sorted(lines, key=lambda l: l.cy):
        if rows and min(ln.y2, rows[-1][0].y2) - max(ln.y1, rows[-1][0].y1) > 0.5 * min(ln.h, rows[-1][0].h):
            rows[-1].append(ln)
        else:
            rows.append([ln])
    return [(" ".join(l.text for l in sorted(r, key=lambda l: l.x1)), sorted(r, key=lambda l: l.x1)) for r in rows]


def _bound(text: str) -> Optional[tuple[str, str]]:
    """一段参考范围文字 → （范围, 单位）：4.00 - 10.00 K/uL → 4.00-10.00；30 ng/mL or above → ≥30；
    < or = 0.38 → ≤0.38；<5.0 → <5.0。不是这几种格式 → None。"""
    s = re.sub(r"\s*([<>])\s*or\s*=\s*", r"\1=", text.strip(), flags=re.I)   # Quest：< or = 0.38
    if mm := _RANGE_RE.match(s):
        return f"{mm.group('a')}-{mm.group('b')}", mm.group("unit").strip()
    if mm := _BOUND_RE.match(s):
        sign = "≥" if mm.group("dir").lower() in ("above", "greater", "higher") else "≤"
        return f"{sign}{mm.group('a')}", mm.group("unit").strip()
    if mm := _CMP_RE.match(s):
        sign = {"<=": "≤", ">=": "≥"}.get(mm.group("cmp"), mm.group("cmp"))
        return f"{sign}{mm.group('a')}", mm.group("unit").strip()
    if mm := _WORD_CMP_RE.match(s):
        word = mm.group("dir").lower().split()[0]
        sign = "<" if word in ("below", "under", "less") else ">"
        return f"{sign}{mm.group('a')}", mm.group("unit").strip()
    return None


def no_reference_unit(text: str) -> Optional[str]:
    """“No established reference range mg/dL” → "mg/dL"；只是说明没有范围、没带单位 → ""；
    不是这类句子 → None。"""
    m = _NO_REF_RE.match(text.strip().rstrip(".。"))
    if not m:
        return None
    unit = m.group("unit").strip()
    return unit if _UNIT_TOKEN.match(unit) and re.search(r"[A-Za-zμµ%#]", unit) else ""


_OPTION_ROW = re.compile(rf"^(?P<label>[A-Za-z][^:：]*?[A-Za-z)\]])\s*[:：]?\s*(?P<range>(?:[<>≤≥]|{_NUM}).*)$")
_SEX_WORDS = ((re.compile(r"\bfemales?\b", re.I), "女"), (re.compile(r"\bmales?\b", re.I), "男"))


def _option(text: str) -> Optional[tuple[str, str, str]]:
    """“Follicular Stage: 0.43-5.03”、“Females 10 - 80 ng/dL” → （条件, 范围, 单位）。"""
    m = _OPTION_ROW.match(text.strip())
    if not m or not (b := _bound(m.group("range"))):
        return None
    label = m.group("label").strip()
    for pat, cn in _SEX_WORDS:
        label = pat.sub(cn, label)
    return label, b[0], b[1]


def parse_normal(text: str) -> tuple[Optional[str], Optional[str]]:
    """“Normal range: …” → （参考范围, 单位）；Normal value: Negative → Negative。
    不是单一范围（如 “Males (18yr - 150yr) 270 - 1100 ng/dL”）→ （None, None），由调用方按分段处理。"""
    m = NORMAL_RE.match(text)
    if not m:
        return None, None
    kind, rest = m.group(1).lower(), m.group(2).strip()
    b = _bound(rest)
    if b:  # “Normal value: 35.1 - 43.9 fL” 也是数值范围
        return b[0], b[1] or None
    no_ref = no_reference_unit(rest)
    if no_ref is not None:  # 没有参考范围：范围留空，句尾的单位拿出来
        return None, no_ref or None
    return (rest or None, None) if kind == "value" else (None, None)


def _sample(name: str, specimen: Optional[str]) -> str:
    n = name.lower()
    if "urine" in n or re.search(r"\bur\b", n):
        return "urine"
    if "stool" in n or "fecal" in n or "feces" in n:
        return "stool"
    return specimen or "other"


_SKIP_NAMES = re.compile(r"sample volume|^lmp$|case report|gross description|specimen adequacy|comment|notes?$", re.I)


def read_card(c: Card, lines: list[Line], specimen: Optional[str]) -> CardItem:
    from app.enums import ResultType
    from app.services.extraction import parse_result

    inside = [ln for ln in lines if c.left <= ln.x1 < c.right and c.top <= ln.cy < c.bottom and ln is not c.name]
    normal = next((ln for ln in sorted(inside, key=lambda l: l.y1) if NORMAL_RE.match(ln.text)), None)
    label = next((ln for ln in sorted(inside, key=lambda l: l.y1) if _is_value_label(ln)), None)
    unit_line = next((ln for ln in inside if _aligned(ln, c.name) and _directly_below(c.name, ln, 1.0)
                      and _UNIT_LINE.match(ln.text) and not NORMAL_RE.match(ln.text)
                      and not VALUE_RE.match(ln.text)), None)
    head = [ln for ln in (unit_line, normal) if ln is not None]
    head_bottom = max([c.name.y2] + [ln.y2 for ln in head])
    rest = [ln for ln in inside if ln not in head and ln is not label]
    if label is not None:
        after = _row_join([ln for ln in rest if ln.y1 > label.y2 - 0.3 * label.h])
        value = after[0] if after else None
    else:
        value = next((r for r in _row_join([ln for ln in rest if ln.cy > head_bottom]) if VALUE_RE.match(r[0])), None)

    reference = unit = None
    if normal is not None:
        reference, unit = parse_normal(normal.text)
    ref_ids = [normal.line_id] if normal is not None else []
    if reference is None:  # 没有单一的 Normal range：找“条件 范围”分段（Quest 的女性分期范围、男女分开的范围）
        # 范围文字可能在结果上面，也可能在下面（Quest 的 Value 卡片），所以名称/单位以下、除结果外都看
        top = max([c.name.y2] + ([unit_line.y2] if unit_line else []))
        skip = {p.line_id for p in value[1]} if value else set()
        cand = [(normal.text[NORMAL_RE.match(normal.text).start(2):], [normal])] if normal is not None else []
        cand += _row_join([ln for ln in rest if ln.cy > top and ln.line_id not in skip])
        opts = [(o, parts) for text, parts in cand if (o := _option(text))]
        if opts:
            reference = "；".join(f"{lab}：{rng}" for (lab, rng, _), _ in opts)
            ref_ids = list(dict.fromkeys(ref_ids + [p.line_id for _, parts in opts for p in parts]))
            units = {u for (_, _, u), _ in opts if u}
            unit = unit or (units.pop() if len(units) == 1 else None)
    if unit is None and unit_line is not None:
        unit = unit_line.text
    cells = [c.name.text] + [ln.text for ln in head]
    base = dict(name=c.name.text, unit=unit, reference=reference, sample_type=_sample(c.name.text, specimen))
    if _SKIP_NAMES.search(c.name.text):
        return CardItem(result="", flag=None, line_ids=[], cells=cells, note="不是检验数值", **base)
    if value is None:
        return CardItem(result="", flag=None, line_ids=[], cells=cells, note="卡片里没有找到结果", **base)
    text, parts = value
    if text.lower() in ("no value", "not applicable", "n/a", "unable to calc", "see note", "cancelled"):
        return CardItem(result="", flag=None, line_ids=[], cells=cells, note=f"没有结果（{text}）", **base)
    result, flag = text, None
    if (m := VALUE_RE.match(text)) and m.group("flag"):
        result, flag = m.group("v").strip(), FLAGS[m.group("flag").lower()]
    elif fm := re.match(rf"^(.*\S)\s+({_FLAG_WORDS})$", text, re.I):   # 定性结果后面的 Abnormal 之类
        result, flag = fm.group(1), FLAGS[fm.group(2).lower()]
    if parse_result(result).result_type is ResultType.text:
        return CardItem(result=result, flag=flag, line_ids=[], cells=cells, note="文字结果，不是检验数值", **base)
    ids = [c.name.line_id] + [ln.line_id for ln in head] + [i for i in ref_ids if i not in
                                                             {ln.line_id for ln in head}]
    ids += ([label.line_id] if label else []) + [p.line_id for p in parts]
    return CardItem(result=result, flag=flag, line_ids=ids, cells=cells + [text], **base)


def page_items(ocr_json: list[dict], width: float, height: float, specimen: Optional[str] = None) -> list[CardItem]:
    """一页的全部卡片，按阅读顺序（从上到下，同一高度从左到右）。不录入的也返回（note 写原因）。"""
    lines = to_lines(ocr_json)
    return [read_card(c, lines, specimen) for c in find_cards(lines, width, height)]


# —— 报告信息 ——
def parse_date(text: str) -> Optional[date]:
    """Jan 08, 2025 3:10 PM → 2025-01-08（只要日期）。"""
    m = _DATE_RE.search(text or "")
    if not m or m.group(1).lower() not in _MONTHS:
        return None
    try:
        return date(int(m.group(3)), _MONTHS[m.group(1).lower()], int(m.group(2)))
    except ValueError:
        return None


def specimen_of(texts: list[str]) -> Optional[str]:
    """Specimens: Urine (Urine, clean catch) → urine。"""
    for t in texts:
        m = re.match(r"^Specimens?\s*:\s*(.*)$", t, re.I)
        if m:
            s = m.group(1).lower()
            if "urine" in s:
                return "urine"
            if "stool" in s or "feces" in s or "fecal" in s:
                return "stool"
            if "blood" in s or "serum" in s or "plasma" in s:
                return "blood"
            return "other"
    return None


def build_meta(lines: list[dict]) -> dict[str, Any]:
    """lines：整份报告所有页的文字段（ocr_json，按页序）。返回和 extraction.build_meta 一样的字段。"""
    from app.services.extraction import issue

    out: dict[str, Any] = {"sampled_at": None, "sampled_at_raw": None, "sampled_at_label": None,
                           "sampled_at_line_id": None, "sampled_at_candidates": [], "sampled_at_issue": None,
                           "hospital_name": None, "hospital_line_id": None,
                           "patient_name": None, "patient_sex": None, "patient_age": None}
    texts = [(ln["line_id"], ln["text"].strip()) for ln in lines]
    for label, pat in (("Collected on", r"^Collected on\s+(.*)$"), ("Collection date", r"^Collection date\s*:\s*(.*)$"),
                       ("Result date", r"^Result date\s*:\s*(.*)$")):
        hit = next(((lid, m.group(1)) for lid, t in texts if (m := re.match(pat, t, re.I)) and parse_date(m.group(1))),
                   None)
        if hit:
            day = parse_date(hit[1])
            out.update(sampled_at=datetime(day.year, day.month, day.day).isoformat(), sampled_at_raw=hit[1],
                       sampled_at_label=label, sampled_at_line_id=hit[0],
                       sampled_at_candidates=[datetime(day.year, day.month, day.day).isoformat()])
            if label == "Result date":
                out["sampled_at_issue"] = issue("time_from_report", "yellow", "报告上没有采样日期，暂用报告时间的日期")
            break
    if out["sampled_at"] is None:
        out["sampled_at_issue"] = issue("time_missing", "red", "没有找到采样/检验/报告时间，请手动填写")
    for i, (lid, t) in enumerate(texts):
        m = re.match(r"^Resulting lab\s*:\s*(.*)$", t, re.I)
        if m:
            if m.group(1).strip():
                out.update(hospital_name=m.group(1).strip(), hospital_line_id=lid)
            else:  # 下一行；跳过浏览器打印时加的页眉页脚（网址、“10/10/25, 11:43 AM MyBILH Chart - …”）
                nxt = next(((lid2, t2) for lid2, t2 in texts[i + 1:i + 4]
                            if not re.search(r"https?://|MyChart|\bChart\b|^\d{1,2}/\d{1,2}/\d{2,4},|^\d+\s*/\s*\d+$",
                                             t2, re.I)), None)
                if nxt:
                    out.update(hospital_name=nxt[1], hospital_line_id=nxt[0])
            break
    for _, t in texts:
        if out["patient_name"] is None:
            m = re.search(r"Legal Name:\s*([^|]+)", t, re.I) or re.search(r"(?:^|\|)\s*Name:\s*([^|]+)", t, re.I)
            if m:
                out["patient_name"] = m.group(1).strip()
        if out["patient_age"] is None and (m := _DOB_RE.search(t)) and out["sampled_at"]:
            try:
                dob = date(int(m.group(3)), int(m.group(1)), int(m.group(2)))
            except ValueError:
                continue
            day = datetime.fromisoformat(out["sampled_at"]).date()
            out["patient_age"] = day.year - dob.year - ((day.month, day.day) < (dob.month, dob.day))
    # MyChart 页面上没印的（常见：性别），其他英文标签里有就补上（Sex: Female 等）
    from app.services.english_meta import fill_missing
    return fill_missing(out, [[(lid, t)] for lid, t in texts])
