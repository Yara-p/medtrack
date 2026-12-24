"""“是否异常”的统一判定规则。

以结果和当次参考范围为准（OCR 经常漏掉或认错 ↑ ↓，报告标记不可靠）：
1. 数值型：超出参考范围 → 异常
2. 区间型（<0.5、>1000）：能确定落在参考范围外才算异常
3. 定性型：阳性 / 弱阳性 / + 及以上 → 异常（参考值本身是阳性的项目除外）
4. 文本型：只看报告标记

报告标记（↑ ↓ H L * 等）只在数字无法判断时使用：没有可用的参考范围、定性结果认不出、区间值无法确定是否越界。
标记和算出来的结果矛盾时，以计算结果为准，flag_conflict=True，确认页提示核对。

例外：high_is_normal=True 的项目（如乙肝表面抗体），偏高/阳性代表有保护力，不算异常。
"""
import re
from dataclasses import dataclass, replace
from typing import Optional, Union

from app.enums import Comparator, FlagDirection, ResultType
from app.services.text_norm import to_halfwidth

_HIGH = {"↑", "↑↑", "h", "hh", "高", "偏高"}
_LOW = {"↓", "↓↓", "l", "ll", "低", "偏低"}
_OTHER = {"*", "**", "!", "a", "异常"}


def parse_flag(raw: Optional[str]) -> FlagDirection:
    if not raw:
        return FlagDirection.none
    s = to_halfwidth(raw).strip().lower()
    if not s:
        return FlagDirection.none
    if s in _HIGH or "↑" in s:
        return FlagDirection.high
    if s in _LOW or "↓" in s:
        return FlagDirection.low
    if s in _OTHER:
        return FlagDirection.abnormal
    # 不认识的标记不自动判异常，避免 OCR 噪声误报；确认页会显示原文
    return FlagDirection.none


def classify_qualitative(text: Optional[str]) -> str:
    """返回 negative / weak_positive / positive / unknown。"""
    if not text:
        return "unknown"
    s = to_halfwidth(text).strip().lower()
    s = s.strip("()[] ")
    if not s:
        return "unknown"
    if "弱阳" in s or s in {"±", "+-", "+/-", "trace", "微量"}:
        return "weak_positive"
    # 英文报告（美国 MyChart）：Not Detected / Nonreactive 是阴性，Detected / Reactive 是阳性
    if "阴性" in s or s in {"-", "neg", "negative", "未检出", "未见", "无", "not detected", "none detected",
                            "nonreactive", "non-reactive", "non reactive"}:
        return "negative"
    if "阳性" in s or re.fullmatch(r"\++", s) or s in {"pos", "positive", "detected", "reactive"} \
            or re.fullmatch(r"\d\+", s):
        return "positive"
    return "unknown"


@dataclass(frozen=True)
class Judgement:
    is_abnormal: bool
    direction: FlagDirection
    reason: str
    flag_conflict: bool = False  # 报告标记与按数值算出的结果矛盾


_NORMAL = Judgement(False, FlagDirection.none, "")


def judge(
    result_type: Union[ResultType, str],
    *,
    value_num: Optional[float] = None,
    comparator: Union[Comparator, str, None] = None,
    value_text: Optional[str] = None,
    ref_low: Optional[float] = None,
    ref_high: Optional[float] = None,
    ref_text: Optional[str] = None,
    flag_raw: Optional[str] = None,
    high_is_normal: bool = False,
) -> Judgement:
    j = _judge(ResultType(result_type), value_num, Comparator(comparator) if comparator else None,
               value_text, ref_low, ref_high, ref_text, flag_raw)
    if high_is_normal and j.direction in (FlagDirection.high, FlagDirection.abnormal):
        return _NORMAL
    return j


_LOW_J = Judgement(True, FlagDirection.low, "低于参考范围")
_HIGH_J = Judgement(True, FlagDirection.high, "高于参考范围")


def _judge(result_type, value_num, comparator, value_text, ref_low, ref_high, ref_text, flag_raw) -> Judgement:
    flag = parse_flag(flag_raw)
    computed = _compute(result_type, value_num, comparator, value_text, ref_low, ref_high, ref_text)
    if computed is None:  # 数字无法判断，只能看报告标记
        return Judgement(True, flag, "报告标记") if flag is not FlagDirection.none else _NORMAL
    if flag is not FlagDirection.none and not _agrees(flag, computed):
        return replace(computed, flag_conflict=True)
    return computed


def _agrees(flag: FlagDirection, j: Judgement) -> bool:
    if not j.is_abnormal:
        return False
    # “*”“异常”只说明异常、不说明方向，和任何异常结果都一致
    return flag is FlagDirection.abnormal or j.direction in (flag, FlagDirection.abnormal)


def _compute(result_type, value_num, comparator, value_text, ref_low, ref_high, ref_text) -> Optional[Judgement]:
    """按结果和参考范围判断。返回 None 表示数字无法判断。"""
    if result_type is ResultType.numeric:
        if value_num is None or (ref_low is None and ref_high is None):
            return None
        if ref_low is not None and value_num < ref_low:
            return _LOW_J
        if ref_high is not None and value_num > ref_high:
            return _HIGH_J
        return _NORMAL

    if result_type is ResultType.range:
        if value_num is None or not comparator or (ref_low is None and ref_high is None):
            return None
        v, c = value_num, comparator
        upper_bound = c in (Comparator.lt, Comparator.le)  # “<v”：真实值不超过 v
        # 确定越界
        if c is Comparator.lt and ref_low is not None and v <= ref_low:
            return _LOW_J
        if c is Comparator.le and ref_low is not None and v < ref_low:
            return _LOW_J
        if c is Comparator.gt and ref_high is not None and v >= ref_high:
            return _HIGH_J
        if c is Comparator.ge and ref_high is not None and v > ref_high:
            return _HIGH_J
        # 确定在范围内（检验结果不为负）
        if upper_bound and (ref_low is None or ref_low <= 0) and (ref_high is None or v <= ref_high):
            return _NORMAL
        if not upper_bound and ref_high is None and ref_low is not None and v >= ref_low:
            return _NORMAL
        return None  # 例如 “>10” 而上限是 35：无法确定

    if result_type is ResultType.qualitative:
        cls = classify_qualitative(value_text)
        if cls == "unknown":
            return None
        if cls in {"positive", "weak_positive"}:
            if classify_qualitative(ref_text) == cls:
                return _NORMAL  # 参考值本身就是阳性
            label = "弱阳性" if cls == "weak_positive" else "阳性"
            return Judgement(True, FlagDirection.abnormal, label)
        return _NORMAL

    return None  # 文本型
