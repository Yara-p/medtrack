"""典型参考范围（data/typical_ranges.csv）：只用来判断数量级，辅助核对单位。纯函数，不依赖数据库。

医院报告上印的参考范围永远是判断异常的依据，也是入库保存的值；这里的范围只回答一个问题：
“按某个单位换算后，印的参考范围和常见的参考范围是不是同一个数量级”（默认容差 3 倍）。
男女、年龄不同的项目取合并后最宽的范围；随生理周期相差很大的激素等项目不收录。
"""
from __future__ import annotations

import csv
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from app.services.units import Conversion, convert, normalize_unit

DEFAULT_TOLERANCE = 3.0
FILE_NAME = "typical_ranges.csv"


@dataclass(frozen=True)
class TypicalRange:
    code: str
    low: Optional[float]   # 0 或空：不比较下限
    high: Optional[float]  # 空：只有下限（如 eGFR ≥90）
    unit: str              # 必须是该项目的标准单位
    tolerance: float = DEFAULT_TOLERANCE


def _num(s: str) -> Optional[float]:
    return float(s) if s.strip() else None


def load_typical_ranges(data_dir: Path) -> dict[str, TypicalRange]:
    path = data_dir / FILE_NAME
    if not path.exists():
        return {}
    with path.open(encoding="utf-8-sig", newline="") as f:
        return {r["item_code"].strip(): TypicalRange(
            code=r["item_code"].strip(), low=_num(r["low"]), high=_num(r["high"]), unit=r["unit"].strip(),
            tolerance=_num(r.get("tolerance") or "") or DEFAULT_TOLERANCE,
        ) for r in csv.DictReader(f)}


def validate_typical(ranges: dict[str, TypicalRange], std_units: dict[str, str]) -> list[str]:
    """std_units：项目编码 → 标准单位。返回错误列表。"""
    errors = []
    for code, t in ranges.items():
        if code not in std_units:
            errors.append(f"典型范围中的 {code} 不在字典里")
            continue
        if not std_units[code]:
            errors.append(f"{code} 没有标准单位，不需要典型范围")
        elif t.unit != std_units[code]:
            errors.append(f"{code} 典型范围的单位 {t.unit} 与标准单位 {std_units[code]} 不一致")
        if t.low is None and t.high is None:
            errors.append(f"{code} 典型范围上下限都是空的")
        if t.low is not None and t.high is not None and t.low >= t.high:
            errors.append(f"{code} 典型范围下限不小于上限")
        if t.tolerance <= 1:
            errors.append(f"{code} 容差必须大于 1")
    return errors


def range_fits(low: Optional[float], high: Optional[float], unit: str, code: str,
               typical: dict[str, TypicalRange], conversions: list[Conversion]) -> Optional[bool]:
    """印的参考范围（low/high，单位 unit）换算到标准单位后，与典型范围是否同一数量级。
    只比上限；没有上限（如“>1.04”）才比下限 —— 各医院的下限差别很大（ALT 有印 1–36 的，C 肽有印 0.2–4 的）。
    True / False；没有典型范围、没有可比较的界限、或无法换算 → None（不下结论）。"""
    t = typical.get(code)
    if t is None:
        return None
    for printed, ref in ((high, t.high), (low, t.low)):
        if printed is None or not ref or printed <= 0:
            continue
        v = convert(printed, normalize_unit(unit), t.unit, code, conversions)
        if v is None:
            return None
        return 1 / t.tolerance <= v / ref <= t.tolerance
    return None
