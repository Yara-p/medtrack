"""第 7c 步：整份报告的合理性检查和预判异常。纯函数，不依赖数据库。

逐行复核只能抓住 LLM 编造的内容；OCR 认错的数字会被 LLM 原样照抄。这里的检查用来发现 OCR 错误：
1. 计算公式：只查化验室自己算出来、必然成立的公式（GLB = TP − ALB 等），不查临床相关性。
   每个数按印的小数位有 ±半个末位的舍入误差，代入公式得到可能的范围，再放宽 2%；先换算到标准单位。
2. 数量级：结果大于印的上限 10 倍、或小于下限的 1/10。会合理地升高/降低几十倍的项目豁免。
3. 预判异常：用 judge() 按结果对比印的参考范围；报告标记与计算结果矛盾 → 提示。
全部只标黄，不改值、不阻止确认。
"""
from __future__ import annotations

import itertools
from collections import Counter
from typing import Any, Callable, Optional

from app.enums import ResultType
from app.services.abnormal import judge
from app.services.extraction import issue, norm
from app.services.units import convert

PLAUSIBILITY_CODES = {"formula_mismatch", "magnitude", "flag_conflict"}
FORMULA_MARGIN = 0.02  # 舍入误差之外再放宽的相对误差

# 数量级检查豁免：真实疾病中会升高几十倍的项目
MAGNITUDE_EXEMPT_HIGH = {
    "CRP", "HS_CRP", "PCT", "IL6", "SAA", "BHCG", "DD", "FDP",
    "AFP", "CEA", "CA125", "CA199", "CA153", "CA724", "NSE", "CYFRA211", "SCC", "TPSA", "FPSA", "PROGRP",
    "CTNI", "HS_CTNT", "MYO", "CK", "CKMB", "BNP", "NT_PROBNP", "FERRITIN", "IGE",
    "ALT", "AST", "GGT", "ALP", "LDH", "TBIL", "DBIL", "IBIL", "TBA", "AMY", "LPS", "TG",
    "TSH", "TPOAB", "TGAB", "TGB", "INS", "CPEP", "HBV_DNA", "RF", "ASO", "ESR",
    "U_RBC", "U_WBC", "U_CAST", "MALB", "U_ACR",
}
# 真实疾病中会降到下限 1/10 以下的项目（结果为 0 也很常见的白细胞分类）
MAGNITUDE_EXEMPT_LOW = {
    "TSH", "PLT", "WBC", "NEUT_ABS", "LYMPH_ABS", "MONO_ABS", "EO_ABS", "BASO_ABS",
    "NEUT_PCT", "LYMPH_PCT", "MONO_PCT", "EO_PCT", "BASO_PCT", "INS", "CPEP", "VITD", "FERRITIN",
}


def _decimals(raw: Optional[str]) -> int:
    s = norm(raw)
    head = "".join(ch for ch in s if ch.isdigit() or ch == ".")
    return len(head.split(".", 1)[1]) if "." in head else 0


Interval = tuple[float, float]


def _value_interval(it: dict, std_unit: str, conversions) -> Optional[Interval]:
    """印的值（含舍入误差）换算到标准单位后的区间；只用数值型结果。"""
    if it.get("result_type") != ResultType.numeric.value or it.get("value_num") is None:
        return None
    v = it["value_num"]
    err = 0.5 * 10 ** -_decimals(it.get("raw_value"))
    if not std_unit:
        return (v - err, v + err)
    unit = it.get("unit")
    if not unit:
        return None
    lo = convert(v - err, unit, std_unit, it["item_code"], conversions)
    hi = convert(v + err, unit, std_unit, it["item_code"], conversions)
    if lo is None or hi is None:
        return None
    return (min(lo, hi), max(lo, hi))


def _eval(fn: Callable[..., float], args: list[Interval]) -> Optional[Interval]:
    """在各区间端点上求值（公式在各参数上单调），返回结果范围。"""
    vals = []
    for corner in itertools.product(*args):
        try:
            vals.append(fn(*corner))
        except ZeroDivisionError:
            return None
    return (min(vals), max(vals))


# (结果项目, [参与计算的项目], 公式, 显示用的式子)
_DIFF = [("NEUT", "中性粒细胞"), ("LYMPH", "淋巴细胞"), ("MONO", "单核细胞"), ("EO", "嗜酸性粒细胞"), ("BASO", "嗜碱性粒细胞")]
FORMULAS: list[tuple[str, list[str], Callable[..., float], str]] = [
    ("GLB", ["TP", "ALB"], lambda tp, alb: tp - alb, "总蛋白 − 白蛋白"),
    ("A_G", ["ALB", "GLB"], lambda alb, glb: alb / glb, "白蛋白 ÷ 球蛋白"),
    ("IBIL", ["TBIL", "DBIL"], lambda t, d: t - d, "总胆红素 − 直接胆红素"),
    ("MCV", ["HCT", "RBC"], lambda hct, rbc: hct / rbc * 10, "红细胞压积 ÷ 红细胞计数"),
    ("MCH", ["HGB", "RBC"], lambda hgb, rbc: hgb / rbc, "血红蛋白 ÷ 红细胞计数"),
    ("MCHC", ["HGB", "HCT"], lambda hgb, hct: hgb / hct * 100, "血红蛋白 ÷ 红细胞压积"),
    ("AST_ALT", ["AST", "ALT"], lambda ast, alt: ast / alt, "AST ÷ ALT"),
    # 非HDL-C 是实验室算出来的（报告上印了才检查）
    ("NON_HDL_C", ["TC", "HDL_C"], lambda tc, hdl: tc - hdl, "总胆固醇 − 高密度脂蛋白胆固醇"),
    *[(f"{c}_ABS", ["WBC", f"{c}_PCT"], lambda wbc, pct: wbc * pct / 100, f"白细胞 × {n}百分比") for c, n in _DIFF],
]
PCT_SUM = [f"{c}_PCT" for c, _ in _DIFF]


def _fmt(x: float, decimals: int) -> str:
    return f"{x:.{decimals}f}"


def check_formulas(items: list[dict], std_units: dict[str, str], names: dict[str, str],
                   conversions, manual: bool = False) -> dict[int, list[dict]]:
    """返回 {项目下标: [issue]}。同一项目在报告里出现不止一次的，不参与（不知道该用哪个）。"""
    counts = Counter(it.get("item_code") for it in items if it.get("item_code"))
    idx = {it["item_code"]: i for i, it in enumerate(items) if it.get("item_code") and counts[it["item_code"]] == 1}
    hint = "可能输入有误，请核对" if manual else "可能识别错误，请核对原图"
    out: dict[int, list[dict]] = {}

    def interval(code: str) -> Optional[Interval]:
        return _value_interval(items[idx[code]], std_units.get(code, ""), conversions) if code in idx else None

    def flag(codes: list[str], message: str) -> None:
        involved = "、".join(names.get(c, c) for c in codes)
        for c in codes:
            out.setdefault(idx[c], []).append(issue("formula_mismatch", "yellow", f"{message}，{hint}（{involved}）"))

    for target, args, fn, text in FORMULAS:
        t = interval(target)
        a = [interval(c) for c in args]
        if t is None or any(x is None for x in a):
            continue
        e = _eval(fn, a)
        if e is None:
            continue
        margin = FORMULA_MARGIN * max(abs(e[0]), abs(e[1]))
        if e[0] - margin <= t[1] and t[0] <= e[1] + margin:
            continue
        it = items[idx[target]]
        d = _decimals(it.get("raw_value"))
        flag([*args, target], f"{text} 算出来约是 {_fmt((e[0] + e[1]) / 2, d + 1)}，"
                              f"但{names.get(target, target)}印的是 {it.get('raw_value')}")

    pcts = [interval(c) for c in PCT_SUM]
    if all(p is not None for p in pcts):
        lo, hi = sum(p[0] for p in pcts), sum(p[1] for p in pcts)
        margin = FORMULA_MARGIN * 100
        if not (lo - margin <= 100 <= hi + margin):
            flag(PCT_SUM, f"五类白细胞百分比加起来是 {_fmt((lo + hi) / 2, 1)}%，不是 100%")
    return out


def check_magnitude(it: dict, manual: bool = False) -> Optional[dict]:
    """结果与印的参考范围比（同一单位）：大于上限 10 倍或小于下限 1/10。"""
    if it.get("result_type") != ResultType.numeric.value or it.get("value_num") is None:
        return None
    v, lo, hi, code = it["value_num"], it.get("ref_low"), it.get("ref_high"), it.get("item_code")
    hint = "可能输入有误，请核对" if manual else "可能识别错误（如漏了小数点），请核对原图"
    if hi and hi > 0 and v > 10 * hi and code not in MAGNITUDE_EXEMPT_HIGH:
        return issue("magnitude", "yellow", f"结果 {it.get('raw_value')} 超过参考上限 {hi:g} 的 10 倍，{hint}")
    if lo and lo > 0 and v < lo / 10 and code not in MAGNITUDE_EXEMPT_LOW:
        return issue("magnitude", "yellow", f"结果 {it.get('raw_value')} 不到参考下限 {lo:g} 的 1/10，{hint}")
    return None


def prejudge(it: dict, high_is_normal: bool) -> tuple[dict, Optional[dict]]:
    """按结果对比印的参考范围预判异常。返回 (abnormal 字段, 标记矛盾的 issue)。"""
    try:
        j = judge(it.get("result_type") or ResultType.text.value, value_num=it.get("value_num"),
                  comparator=it.get("comparator"), value_text=it.get("value_text"),
                  ref_low=it.get("ref_low"), ref_high=it.get("ref_high"), ref_text=it.get("ref_text"),
                  flag_raw=it.get("flag_raw"), high_is_normal=high_is_normal)
    except ValueError:  # 结果类型或比较符不认识：不判断
        return {"is_abnormal": False, "direction": "none", "reason": ""}, None
    ab = {"is_abnormal": j.is_abnormal, "direction": j.direction.value, "reason": j.reason}
    conflict = None
    if j.flag_conflict:
        what = j.reason if j.is_abnormal else "在参考范围内"
        conflict = issue("flag_conflict", "yellow",
                         f"报告标记“{it.get('flag_raw')}”与按参考范围算出的结果（{what}）不一致，请核对")
    return ab, conflict


def check_report(items: list[dict], std_units: dict[str, str], names: dict[str, str],
                 high_is_normal: dict[str, bool], conversions, manual: bool = False) -> list[dict]:
    """对整份报告做 7c 检查，返回新的项目列表（issues 追加，abnormal 字段写入）。"""
    formula = check_formulas(items, std_units, names, conversions, manual)
    out = []
    for i, it in enumerate(items):
        issues = [x for x in it.get("issues", []) if x["code"] not in PLAUSIBILITY_CODES]
        issues += formula.get(i, [])
        if (m := check_magnitude(it, manual)) is not None:
            issues.append(m)
        ab, conflict = prejudge(it, high_is_normal.get(it.get("item_code") or "", False))
        if conflict:
            issues.append(conflict)
        out.append({**it, "issues": issues, "abnormal": ab})
    return out
