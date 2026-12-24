"""影像检查第 3 步：器官测量值（颈动脉内中膜厚、骨密度 T 值、甲状腺体积、EF…）和报告里“建议复查”的提示。纯函数。

- 测量项在 data/imaging_measures.csv（Excel 可改）：编码、名称、部位、单位、关键词、正常范围（只用来画参考线）。
- 骨密度 T 值、脂肪肝程度：写法固定，用正则从原文取。
- 其他测量值：摘病灶的同一次模型调用里让它逐字抄出（imaging_lesions.SCHEMA 的 measures），这里对照原文核对：
  名称要能对上测量项的关键词，数值要在原句里，原句要在原文里；对不上的丢掉（记日志），不猜。
- 提示：结论里带“建议 / 复查 / 随访 / 穿刺 / 活检…”的句子原样摘出；分级 ≥ 4 类给一句固定提示。全由代码判断。
"""
from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from app.services.imaging_lesions import GRADE, in_text, parse_grade

MEASURES_FILE = "imaging_measures.csv"
SIDES = ("左", "右", "")
FATTY_LIVER = "FATTY_LIVER"
DEGREES = {"轻度": 1.0, "轻-中度": 1.5, "轻中度": 1.5, "中度": 2.0, "中-重度": 2.5, "中重度": 2.5, "重度": 3.0}


@dataclass(frozen=True)
class Measure:
    code: str
    name: str
    site: str
    unit: str
    keywords: tuple[str, ...]
    normal_low: Optional[float]
    normal_high: Optional[float]


def load_measures(data_dir: Path) -> list[Measure]:
    with open(data_dir / MEASURES_FILE, encoding="utf-8-sig", newline="") as f:
        rows = [r for r in csv.DictReader(f) if (r.get("code") or "").strip()]
    num = lambda s: float(s) if (s or "").strip() else None  # noqa: E731
    return [Measure(r["code"].strip(), r["name_cn"].strip(), (r.get("site") or "").strip(), (r.get("unit") or "").strip(),
                    tuple(k.strip() for k in (r.get("keywords") or "").split("|") if k.strip()),
                    num(r.get("normal_low")), num(r.get("normal_high"))) for r in rows]


def validate_measures(ms: list[Measure], site_codes: set[str]) -> list[str]:
    errors = []
    codes = [m.code for m in ms]
    for c in sorted({c for c in codes if codes.count(c) > 1}):
        errors.append(f"测量项编码重复：{c}")
    for m in ms:
        if m.site and m.site not in site_codes:
            errors.append(f"{m.code} 的部位 {m.site} 不在 imaging_sites.csv 里")
        if not m.keywords:
            errors.append(f"{m.code} 没有关键词")
    return errors


def by_code(ms: list[Measure]) -> dict[str, Measure]:
    return {m.code: m for m in ms}


def match_measure(name: str, ms: list[Measure]) -> Optional[Measure]:
    """名称里有关键词（取最长的关键词）。骨密度、脂肪肝由正则取，不从模型的名称对应。"""
    best: tuple[int, Optional[Measure]] = (0, None)
    for m in ms:
        if m.code.startswith("BMD_T") or m.code == FATTY_LIVER:
            continue
        for k in m.keywords:
            if k.lower() in (name or "").lower() and len(k) > best[0]:
                best = (len(k), m)
    return best[1]


# —— 数值 ——
_VALUE = re.compile(r"(-?\d+(?:\.\d+)?)\s*(mm|cm|毫米|厘米|ml|mL|cm³|cm3|%|％)?")


def parse_value(raw: str, unit: str) -> Optional[float]:
    """“约1.1mm（左）”→ 1.1；单位是 cm 而测量项是 mm 时换算。没有数字返回 None。"""
    m = _VALUE.search(raw or "")
    if not m:
        return None
    v = float(m.group(1))
    u = (m.group(2) or "").lower()
    if unit == "mm" and u in ("cm", "厘米"):
        v *= 10
    return round(v, 3)


def side_of(*texts: str) -> str:
    for t in texts:
        m = re.search(r"[（(]\s*([左右])\s*[)）]", t or "")
        if m:
            return m.group(1)
    for t in texts:  # “左叶”“右侧”等；“左室射血分数”的“左”不算
        m = re.search(r"([左右])(?:侧|叶|肾|乳|颈|附件|卵巢)", t or "")
        if m:
            return m.group(1)
    return ""


# —— 正则：骨密度 T 值、脂肪肝程度 ——
_T_VALUE = re.compile(r"T\s*(?:min|值|-?score)?\s*[=＝:：]\s*(-?\d+(?:\.\d+)?)", re.I)


def regex_measures(exam: dict, ms: list[Measure]) -> list[dict]:
    """结论 / 所见里固定写法的测量值。"""
    out = []
    table = by_code(ms)
    text = (exam.get("conclusion") or "") + "\n" + (exam.get("findings") or "")
    for clause in re.split(r"[。\n；;]|(?=[一二三四五六七八九十]、)", text):
        t = _T_VALUE.search(clause)
        if not t:
            continue
        flat = re.sub(r"\s+", "", clause)
        for code in ("BMD_T_LUMBAR", "BMD_T_HIP"):
            m = table.get(code)
            if m and any(k in flat for k in m.keywords) and not any(x["code"] == code for x in out):
                out.append(_new(code, t.group(0).strip(), float(t.group(1)), "", clause.strip(), "regex"))
                break
    m = table.get(FATTY_LIVER)
    if m:
        d = re.search(r"(轻-中度|中-重度|轻中度|中重度|轻度|中度|重度)\s*(?:弥漫性)?脂肪肝|脂肪肝\s*[（(]\s*(轻|中|重)度\s*[)）]", text)
        if d:
            word = d.group(1) or (d.group(2) + "度")
            out.append(_new(FATTY_LIVER, d.group(0), DEGREES[word], "", d.group(0), "regex"))
    return out


def _new(code: str, raw: str, value: float, side: str, quote: str, source: str) -> dict:
    return {"code": code, "value_raw": raw, "value": value, "side": side, "quote": quote, "source": source}


def from_model(data: Any, exam: dict, ms: list[Measure]) -> tuple[list[dict], list[str]]:
    """模型抄的测量值（imaging_lesions.SCHEMA 的 measures）→ 核对过的测量值，以及丢掉的说明（记日志用）。"""
    text = (exam.get("findings") or "") + "\n" + (exam.get("conclusion") or "")
    raw = data.get("measures") if isinstance(data, dict) else None
    kept, dropped = [], []
    for r in raw if isinstance(raw, list) else []:
        if not isinstance(r, dict):
            continue
        name, value, quote = (" ".join(str(r.get(k) or "").split()) for k in ("name", "value", "quote"))
        m = match_measure(name, ms)
        v = parse_value(value, m.unit) if m else None
        num = re.search(r"\d+(?:\.\d+)?", value or "")
        if m is None:
            dropped.append(f"“{name}”不是词表里的测量项")
        elif v is None or not in_text(value, text) or (quote and not in_text(quote, text)):
            dropped.append(f"“{name} {value}”在原文里找不到")
        elif quote and num and num.group(0) not in quote:
            dropped.append(f"“{name} {value}”的数字不在原句里")
        else:
            kept.append(_new(m.code, value, v, side_of(value, name), quote or value, "model"))
    return kept, dropped


def combine(regex: list[dict], model: list[dict]) -> list[dict]:
    """正则的优先；同一测量项同一侧同一数值只留一条。编上号。"""
    out, seen = [], set()
    for x in regex + model:
        key = (x["code"], x["side"], x["value"])
        if key in seen:
            continue
        seen.add(key)
        out.append(dict(x, id=len(out) + 1))
    return out


def wants_model(exam: dict, ms: list[Measure]) -> bool:
    """有测量项关键词并且带数字：值得问模型（即使没有病灶，例如只写了内中膜厚）。"""
    text = (exam.get("findings") or "") + (exam.get("conclusion") or "")
    for m in ms:
        if m.code.startswith("BMD_T") or m.code == FATTY_LIVER:
            continue
        for k in m.keywords:
            i = text.find(k)
            if i >= 0 and re.search(r"\d", text[i:i + 30]):
                return True
    return False


def status(value: float, m: Measure) -> str:
    """和正常范围比：low / high / ""（范围内或没有范围）。只用于显示颜色，不当诊断。"""
    if m.normal_low is not None and value < m.normal_low:
        return "low"
    if m.normal_high is not None and value >= m.normal_high and m.code != "EF":
        return "high"
    return ""


def fmt_value(x: dict, m: Optional[Measure]) -> str:
    if x.get("code") == FATTY_LIVER:
        return {1.0: "轻度", 1.5: "轻-中度", 2.0: "中度", 2.5: "中-重度", 3.0: "重度"}.get(x.get("value"), str(x.get("value")))
    unit = m.unit if m and m.unit else ""
    v = x.get("value")
    return f"{v:g}{(' ' + unit) if unit else ''}" if isinstance(v, (int, float)) else str(v or "")


# —— 核对页修改 ——
def edit_errors(code: str, side: str, value: str, ms: list[Measure]) -> dict[str, str]:
    errors = {}
    if code not in by_code(ms):
        errors["code"] = "请选择测量项"
    if side not in SIDES:
        errors["side"] = "请选择左、右或不分"
    try:
        float(value)
    except ValueError:
        errors["value"] = "请填写数字（脂肪肝程度：1 轻度、2 中度、3 重度）"
    return errors


def apply_edit(old: Optional[dict], code: str, side: str, value: str, new_id: int) -> dict:
    x = dict(old or {"id": new_id, "quote": "", "value_raw": "", "added": True})
    if old and "original" not in x and not x.get("added"):
        x["original"] = {k: old.get(k) for k in ("code", "side", "value")}
    x.update(code=code, side=side, value=float(value), source="user", edited=True)
    return x


# —— 提示（结论里的建议、高分级）——
_ADVICE = re.compile(r"建议|复查|随访|穿刺|活检|进一步检查|进一步诊|专科就诊|门诊就诊|就诊")
HIGH_GRADE_SYSTEMS = {"TI-RADS", "C-TIRADS", "ACR TI-RADS", "BI-RADS", "Lung-RADS", "LU-RADS", "O-RADS", "PI-RADS"}


def hints(conclusion: str) -> list[dict]:
    """[{kind: advice | grade, text}]：结论里提建议的句子（原文），以及 ≥ 4 类的分级（固定文字）。"""
    out = []
    for sent in re.split(r"(?<=[。；;])|\n", conclusion or ""):
        s = sent.strip()
        if s and _ADVICE.search(s) and not re.match(r"注\s*[:：]", s):  # “注：超声检查…必要时建议CT”是固定的免责说明
            out.append({"kind": "advice", "text": s})
    seen = set()
    for m in GRADE.finditer(conclusion or ""):
        g = parse_grade(m.group(0))
        if g and g.system in HIGH_GRADE_SYSTEMS and (g.num >= 4 or (g.system == "BI-RADS" and g.num == 0)):
            key = (g.system, g.value)
            if key in seen:
                continue
            seen.add(key)
            text = (f"{g.system} {g.value}类：评估不完整，需要进一步检查，请咨询医生" if g.num == 0
                    else f"{g.system} {g.value}类：分级较高，请尽快咨询医生")
            out.append({"kind": "grade", "text": text})
    return out
