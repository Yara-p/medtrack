"""英文检查单的报告信息（纯函数）：按英文标签（Name / Sex / Collected / DOB …）读出
采样日期、姓名、性别、年龄、医院，填进和中文报告一样的 meta 字段（核对页的中文栏）。

只在中文规则（extraction.build_meta）或 MyChart 规则没找到某一项时补上，不覆盖。
日期按美国习惯：1/8/2025 = 1 月 8 日。医院名保留英文原文（不翻译，2026-11-21 用户同意）。
输入 rows：每行是 [(line_id, 文字), …]（同一行的几个文字段，按从左到右）。
"""
from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any, Optional

_MONTHS = {m: i + 1 for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}
_MON = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?"

# 标签（不分大小写）。顺序 = 优先级：采样 > 报告 > 收样
SAMPLE_LABELS = r"date\s+(?:of\s+)?collect(?:ed|ion)|collect(?:ed|ion)\s+(?:date|time|on|d/t)|specimen\s+collected|" \
                r"date\s+collected|draw\s+date|date\s+drawn|date\s+of\s+service|service\s+date|collected"
REPORT_LABELS = r"report(?:ed)?\s+(?:date|on)|date\s+reported|result\s+date|final\s+report(?:\s+date)?|reported"
RECEIVED_LABELS = r"date\s+received|received\s+(?:date|on)|received"
_NAME_LABELS = r"legal\s+name|patient\s+name|patient|name"
_SEX_LABELS = r"sex|gender"
_AGE_LABELS = r"age"
_DOB_LABELS = r"dob|d\.o\.b\.?|date\s+of\s+birth|birth\s*date"
_LAB_LABELS = r"performing\s+(?:lab(?:oratory)?|site)|resulting\s+lab(?:oratory)?|testing\s+lab(?:oratory)?|" \
              r"laboratory|facility|hospital"
_ALL = "|".join([SAMPLE_LABELS, REPORT_LABELS, RECEIVED_LABELS, _NAME_LABELS, _SEX_LABELS, _AGE_LABELS,
                 _DOB_LABELS, _LAB_LABELS, r"mrn|id|account|phone|address|physician|provider|pcp|ordered\s+by|"
                                          r"ordering\s+(?:physician|provider)|specimens?|status|time"])
# 标签必须在一段开头或“|”、两个以上空格之后（Test Name / Physician Name 里的 Name 不算）
_START = r"(?:^|\|\s*|\s{2,})"
_NEXT_LABEL = re.compile(rf"(?:\s{{2,}}|\s*\|\s*|\s+)(?:{_ALL})\s*[:：]", re.I)


def parse_us_date(text: str) -> Optional[date]:
    """Jan 08, 2025 / 08-Jan-2025 / 1/8/2025 / 01/08/25 / 2025-01-08 → date。认不出 → None。"""
    s = (text or "").strip()
    m = re.search(rf"\b{_MON}\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(\d{{4}})", s, re.I)
    if m:
        y, mo, d = int(m.group(3)), _MONTHS[m.group(1).lower()[:3]], int(m.group(2))
    elif (m := re.search(rf"\b(\d{{1,2}})[-\s]{_MON}[-\s,]+(\d{{4}})", s, re.I)):
        y, mo, d = int(m.group(3)), _MONTHS[m.group(2).lower()[:3]], int(m.group(1))
    elif (m := re.search(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b", s)):
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    elif (m := re.search(r"\b(\d{1,2})/(\d{1,2})/(\d{4}|\d{2})\b", s)):
        mo, d, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if y < 100:
            y += 2000 if y <= datetime.now().year % 100 else 1900
    else:
        return None
    try:
        return date(y, mo, d)
    except ValueError:
        return None


def _values(rows: list[list[tuple[int, str]]], labels: str, colon: bool = True):
    """逐个找“标签：值”。值到下一个标签或“|”为止；标签后面是空的就取同一行的下一段。产出 (标签原文, 值, line_id)。"""
    sep = r"\s*[:：]\s*" if colon else r"\s*[:：]?\s*"
    pat = re.compile(rf"{_START}({labels}){sep}", re.I)
    for row in rows:
        for i, (lid, text) in enumerate(row):
            for m in pat.finditer(text):
                rest = text[m.end():]
                cut = _NEXT_LABEL.search(rest)
                value = rest[:cut.start()] if cut else rest
                value = value.split("|")[0].strip()
                if not value and i + 1 < len(row):
                    lid, value = row[i + 1][0], row[i + 1][1].split("|")[0].strip()
                if value:
                    yield m.group(1), value, lid


def _first(rows, labels, check, colon=True):
    for label, value, lid in _values(rows, labels, colon):
        got = check(value)
        if got is not None:
            return label, value, lid, got
    return None


def _sex(value: str) -> Optional[str]:
    m = re.match(r"(male|female|m|f)\b", value.strip(), re.I)
    if not m:
        return None
    return "female" if m.group(1).lower().startswith("f") else "male"


def _name(value: str) -> Optional[str]:
    v = re.sub(r"\s+", " ", value).strip(" ,;")
    # 名字：字母（含连字符、撇号、逗号分隔的“姓, 名”），2–60 个字符，至少一个字母；不能带数字
    if 2 <= len(v) <= 60 and re.fullmatch(r"[A-Za-z][A-Za-z .,'\-]*", v):
        return v
    return None


def _age(value: str) -> Optional[int]:
    m = re.match(r"(\d{1,3})\s*(?:y|yr|yrs|years?|yo)?\b", value.strip(), re.I)
    return int(m.group(1)) if m and int(m.group(1)) <= 120 else None


def _lab(value: str) -> Optional[str]:
    v = value.strip(" ,;")
    if len(v) < 3 or not re.search(r"[A-Za-z]{3}", v) or re.search(r"\b(?:MD|DO|PhD|NP)\b|director", v, re.I):
        return None  # 实验室主任等人名不算医院
    return v[:128]


def find_english_meta(rows: list[list[tuple[int, str]]]) -> dict[str, Any]:
    """找到的才放进结果（键和 extraction.build_meta 一样）；sampled_at 带 _issue（报告/收样日期 → 黄色）。"""
    out: dict[str, Any] = {}
    for labels, level in ((SAMPLE_LABELS, None), (REPORT_LABELS, "report"), (RECEIVED_LABELS, "received")):
        hit = _first(rows, labels, parse_us_date, colon=False)
        if hit:
            label, raw, lid, day = hit
            iso = datetime(day.year, day.month, day.day).isoformat()
            out.update(sampled_at=iso, sampled_at_raw=raw, sampled_at_label=label, sampled_at_line_id=lid,
                       sampled_at_candidates=[iso], sampled_at_issue=None)
            if level:
                out["sampled_at_issue"] = {"code": "time_from_report", "level": "yellow",
                                           "message": f"报告上没有采样日期，暂用“{label}”的日期"}
            break
    for labels in (r"legal\s+name", r"patient\s+name", r"patient", r"name"):  # Legal Name 最可靠
        hit = _first(rows, labels, _name)
        if hit:
            out["patient_name"] = hit[3]
            break
    # Age/Sex: 30/F 或 Sex/Age: F/30
    for label, value, _ in _values(rows, r"age\s*/\s*sex|age\s*/\s*gender|sex\s*/\s*age|gender\s*/\s*age"):
        parts = [p.strip() for p in value.split("/")]
        if len(parts) >= 2:
            a, s = (parts[0], parts[1]) if label.lower().startswith("age") else (parts[1], parts[0])
            if _sex(s):
                out.setdefault("patient_sex", _sex(s))
            if _age(a) is not None:
                out.setdefault("patient_age", _age(a))
    if "patient_sex" not in out and (hit := _first(rows, _SEX_LABELS, _sex)):
        out["patient_sex"] = hit[3]
    if "patient_age" not in out:
        if hit := _first(rows, _AGE_LABELS, _age):
            out["patient_age"] = hit[3]
        elif (dob := _first(rows, _DOB_LABELS, parse_us_date)) and out.get("sampled_at"):
            born, day = dob[3], datetime.fromisoformat(out["sampled_at"]).date()
            if born <= day:
                out["patient_age"] = day.year - born.year - ((day.month, day.day) < (born.month, born.day))
    if hit := _first(rows, _LAB_LABELS, _lab):
        out.update(hospital_name=hit[3], hospital_line_id=hit[2])
    return out


def fill_missing(meta: dict[str, Any], rows: list[list[tuple[int, str]]]) -> dict[str, Any]:
    """中文规则 / MyChart 没找到的项用英文标签补上（找到的不动）。"""
    if not rows:
        return meta
    en = find_english_meta(rows)
    out = dict(meta)
    if not out.get("sampled_at") and en.get("sampled_at"):
        for k in ("sampled_at", "sampled_at_raw", "sampled_at_label", "sampled_at_line_id",
                  "sampled_at_candidates", "sampled_at_issue"):
            out[k] = en[k]
    for k in ("patient_name", "patient_sex", "patient_age"):
        if out.get(k) is None and en.get(k) is not None:
            out[k] = en[k]
    if not out.get("hospital_name") and en.get("hospital_name"):
        out.update(hospital_name=en["hospital_name"], hospital_line_id=en["hospital_line_id"])
    return out
