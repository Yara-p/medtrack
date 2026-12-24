"""单位归一化与换算。

各医院同一单位写法不一：umol/L、μmol/L、µmol/L（微符号）、10^9/L、×10⁹/L……
normalize_unit() 把它们统一成一种写法；convert() 按换算表换到标准单位。
"""
import unicodedata
from dataclasses import dataclass
from typing import Optional

# 键：去空格、小写、NFKC 之后的写法；值：标准写法
_CANONICAL: dict[str, str] = {}


def _reg(canonical: str, *variants: str) -> None:
    for v in (canonical, *variants):
        _CANONICAL[_key(v)] = canonical


def _key(text: str) -> str:
    s = unicodedata.normalize("NFKC", text).strip().lower().replace(" ", "")
    # ˆ（U+02C6，PDF 里常见）NFKC 不会转成 ^
    s = s.replace("×", "x").replace("*", "^").replace("~", "^").replace("ˆ", "^")
    if s.startswith("x10") or s.startswith("^10"):  # ×10^9/L、*10^9/L
        s = s[1:]
    return s


# 美国报告（MyChart）的写法：mc = μ（mcg、mcIU、mcL），gm = g，unit/L = U/L，K/uL = 10³/μL = 10^9/L
_reg("U/L", "IU/L", "u/l", "unit/L", "units/L")
_reg("U/mL", "u/ml")
_reg("IU/mL", "iu/ml")
_reg("mIU/mL", "mU/mL")
# 数值相同的同一量：μIU/mL = μU/mL = mIU/L = mU/L
_reg("mIU/L", "mU/L", "μIU/mL", "uIU/mL", "μU/mL", "uU/mL", "mcIU/mL", "mcU/mL")
_reg("μmol/L", "umol/L")
_reg("mmol/L")
_reg("nmol/L")
_reg("pmol/L")
_reg("mmol/mol")
_reg("g/L")
_reg("g/dL", "gm/dL")
_reg("mg/L", "mg/L FEU", "mg/LFEU")
_reg("mg/dL")
_reg("μg/mL", "ug/mL", "μg/mL FEU", "ug/mL FEU", "mcg/mL")
_reg("μg/L", "ug/L", "mcg/L")
_reg("μg/dL", "ug/dL", "mcg/dL")
_reg("ng/mL", "ng/ml")
_reg("ng/dL")
_reg("ng/L")
_reg("pg/mL")
_reg("mg/g", "ug/mg", "μg/mg", "mcg/mg")  # μg/mg 与 mg/g 数值相同
_reg("mg/mmol")
# 注意：不要注册 "G/L"、"T/L"，归一化不区分大小写，会与 g/L 冲突
_reg("10^9/L", "10^9/l", "109/L", "10E9/L", "K/uL", "K/μL", "K/mcL", "10E3/mcL", "10E3/uL", "10E3/μL",
     "10^3/uL", "10^3/μL", "10^3/mcL", "thou/uL", "Thousand/uL", "Thousand/μL", "Thousand/mcL")
_reg("10^12/L", "1012/L", "10E12/L", "M/uL", "M/μL", "M/mcL", "10E6/mcL", "10E6/uL", "10E6/μL",
     "10^6/uL", "10^6/μL", "10^6/mcL", "mill/uL", "Million/uL", "Million/μL", "Million/mcL")
_reg("%")
# 每 100 个白细胞中的个数（有核红细胞），只对 NRBC_PCT 换算成 %（unit_conversion.csv）
_reg("/100 WBC", "#/100WBC", "/100WBC", "#/100 WBC", "/100 WBCs")
_reg("L/L")
_reg("fL", "fl")
_reg("pg")
_reg("s", "sec", "秒")
_reg("mm/h", "mm/hr", "mm/1h", "mm/60min")
_reg("/μL", "/uL", "个/μL", "个/uL", "cells/μL")
_reg("/HP", "/HPF", "个/HP", "个/HPF")
_reg("/LP", "/LPF", "个/LP", "个/LPF")
_reg("mL/min/1.73m²", "ml/min/1.73m2", "mL/min/1.73m^2", "ml/min/(1.73m2)", "ml/min/1.73㎡", "mL/min/BSA")
_reg("S/CO", "s/co")
_reg("COI", "coi")
_reg("cm", "厘米")
_reg("kg", "公斤", "千克")
_reg("kg/m²", "kg/m2", "kg/m^2", "kg/㎡")


def normalize_unit(text: Optional[str]) -> str:
    """返回标准写法；不认识的单位原样返回（去首尾空白、NFKC），不会丢信息。"""
    if not text:
        return ""
    k = _key(text)
    if k in _CANONICAL:
        return _CANONICAL[k]
    return unicodedata.normalize("NFKC", text).strip()


def unit_key(text: str) -> str:
    """比较两种写法是不是同一个单位时用的键（页面上的“新建单位”提示在浏览器里用同样的规则）。"""
    return _key(text)


def spellings(units: list[str]) -> dict[str, str]:
    """这些单位的所有已登记写法：{键: 标准写法}。用于提示“uIU/mL 和 mIU/L 是同一个单位”。"""
    want = {normalize_unit(u) for u in units if u}
    return {k: c for k, c in _CANONICAL.items() if c in want}


def known_units() -> set[str]:
    """所有已登记单位的标准写法。"""
    return set(_CANONICAL.values())


def is_canonical(unit: str) -> bool:
    return unit == "" or normalize_unit(unit) == unit


@dataclass(frozen=True)
class Conversion:
    item_code: str  # 空字符串表示通用换算
    from_unit: str
    to_unit: str
    factor: float
    offset: float = 0.0


def convert(value: float, from_unit: str, to_unit: str, item_code: str,
            conversions: list[Conversion]) -> Optional[float]:
    """把 value 从 from_unit 换算到 to_unit。找不到换算关系返回 None。

    优先使用项目专属换算（如血糖 mg/dL → mmol/L），其次通用换算（如 g/dL → g/L）。
    """
    f, t = normalize_unit(from_unit), normalize_unit(to_unit)
    if f == t:
        return value
    for scope in (item_code, ""):
        for c in conversions:
            if c.item_code == scope and c.from_unit == f and c.to_unit == t:
                return value * c.factor + c.offset
    return None
