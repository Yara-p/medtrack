"""身高、体重、BMI：成员资料的数值校验、BMI 计算与分类，以及从体检单文字里读出一般项目（纯 Python，便于测试）。

BMI 分类按 WS/T 428-2013《成人体重判定》（中国成人标准）：< 18.5 体重过低，18.5–23.9 正常，
24.0–27.9 超重，≥ 28.0 肥胖。只适用于 18 岁及以上的成人（儿童青少年要按年龄性别的百分位判断）。
"""
import re
from dataclasses import dataclass
from typing import Optional

HEIGHT_CODE, WEIGHT_CODE, BMI_CODE = "HEIGHT", "WEIGHT", "BMI"
BODY_CODES = (HEIGHT_CODE, WEIGHT_CODE, BMI_CODE)

HEIGHT_RANGE = (30.0, 250.0)   # cm，录入/识别时的合理范围
WEIGHT_RANGE = (2.0, 300.0)    # kg
BMI_RANGE = (8.0, 80.0)
BMI_REF_TEXT = "18.5-23.9"     # 体检单通常不印 BMI 的参考范围，入库时补上这个（中国成人标准）
DEFAULT_REFS = {BMI_CODE: BMI_REF_TEXT}  # verify.py：报告没印参考范围时补上


def parse_number(text: str, lo: float, hi: float) -> tuple[Optional[float], str]:
    """表单里的数字：空 → (None, "")；格式不对或超出范围 → (None, 错误信息)。"""
    t = (text or "").strip().replace("，", ".").replace(",", ".")
    if not t:
        return None, ""
    try:
        v = float(t)
    except ValueError:
        return None, "请填写数字"
    if not lo <= v <= hi:
        return None, f"请检查数值（{lo:g}–{hi:g}）"
    return round(v, 1), ""


def bmi(height_cm: Optional[float], weight_kg: Optional[float]) -> Optional[float]:
    if not height_cm or not weight_kg or height_cm <= 0:
        return None
    return round(weight_kg / (height_cm / 100) ** 2, 1)


@dataclass(frozen=True)
class BmiClass:
    label: str        # 偏瘦 / 正常 / 超重 / 肥胖
    direction: str    # low / none / high（页面着色）


def bmi_class(value: Optional[float], age: Optional[int] = None) -> Optional[BmiClass]:
    """未满 18 岁不分类（成人标准不适用）；年龄未知按成人。"""
    if value is None or (age is not None and age < 18):
        return None
    if value < 18.5:
        return BmiClass("偏瘦", "low")
    if value < 24:
        return BmiClass("正常", "none")
    if value < 28:
        return BmiClass("超重", "high")
    return BmiClass("肥胖", "high")


# —— 体检单的一般项目 ——
# “身高 164.5 CM”“体重：60.4 Kg”“BMI 22.32 kg/m²”“体重指数(BMI) 22.3”。同一行常有两栏（“血压 145/87 mmHg 身高 164.5 CM”），
# 所以按名称就近找数字，不要求在行首。名称和数字之间只允许空白、冒号、括号里的缩写。
_SEP = r"[\s:：]*(?:[(（][A-Za-z]{2,4}[)）])?[\s:：]*"
_PATTERNS = {
    HEIGHT_CODE: (re.compile(r"身高" + _SEP + r"(\d{2,3}(?:\.\d+)?)\s*(cm|CM|Cm|厘米|m|M|米)?(?![\d.])"), HEIGHT_RANGE),
    WEIGHT_CODE: (re.compile(r"(?<!标准)体重(?!指数)" + _SEP + r"(\d{1,3}(?:\.\d+)?)\s*(kg|KG|Kg|公斤|千克)?(?![\d.])"),
                  WEIGHT_RANGE),
    BMI_CODE: (re.compile(r"(?:体重指数|体质指数|BMI)" + _SEP + r"(\d{1,2}(?:\.\d+)?)\s*(kg/m[²2]|KG/M[²2]|Kg/m[²2])?(?![\d.])",
                          re.IGNORECASE), BMI_RANGE),
}


@dataclass(frozen=True)
class BodyValue:
    code: str
    name: str                # 原文名称（身高 / 体重 / BMI / 体重指数）
    raw_value: str           # 原文数字
    unit_raw: str            # 原文单位（没有就是空）
    row: int                 # 第几行（从 1 开始，同 extraction 的 R 行号）
    line_ids: tuple[int, ...]  # 名称、数字、单位所在的 OCR 行


def find_body(rows) -> dict[str, BodyValue]:
    """rows = ocr_layout.group_rows 的结果（每行 cells + line_ids）。每项取第一个合理的值。
    数字不在合理范围内的不要；身高写成米的不认（少见，交给人工）。"""
    found: dict[str, BodyValue] = {}
    for r_no, row in enumerate(rows, 1):
        spans, pos = [], 0
        for c in row.cells:
            spans.append((pos, pos + len(c)))
            pos += len(c) + 1
        text = " ".join(row.cells)
        for code, (pat, (lo, hi)) in _PATTERNS.items():
            if code in found:
                continue
            for m in pat.finditer(text):
                raw, unit_raw = m.group(1), m.group(2) or ""
                if code == HEIGHT_CODE and unit_raw.lower() in ("m", "米"):
                    continue
                if not lo <= float(raw) <= hi:
                    continue
                ids = tuple(lid for lid, (a, b) in zip(row.line_ids, spans) if a < m.end() and b > m.start())
                name = m.group(0)[:m.start(1) - m.start()].strip(" :：")
                found[code] = BodyValue(code, name, raw, unit_raw, r_no, ids)
                break
    return found


def fmt(v: Optional[float]) -> str:
    """164.0 → 164，164.5 → 164.5。"""
    return "" if v is None else f"{v:g}"
