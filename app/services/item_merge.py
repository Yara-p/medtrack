"""把自动新建的指标手动合并到另一个指标（2026-11-26，用户确认后才合并）。纯函数，不碰数据库。

原则：准确率第一，不确定就不合并。单位换算只查单位表（units.py + unit_conversion.csv），不用本地模型。
硬性拒绝（有一条就整个不合并，不会只并一部分）：
  - 同一个指标 / 标本不同 / 结果类型不同（数值 ↔ 阴性阳性，文字结果不合并）；
  - 名称上一边是“游离 / 比值 / 抗体”、另一边不是；
  - 任何一条结果的数值或参考范围上下限换算不到目标指标的单位；
  - 同一位家人同一天，目标指标已经有结果；
  - 换算后印的参考范围和目标的典型范围、或目标已有结果的参考范围差了 3 倍以上（多半不是同一个检查）；
  - 找不到“是同一个检查”的正面依据：名称（去掉括号后）和目标的某个写法完全相同；或者（有单位时）
    名称一个包含另一个、并且参考范围换算后数量级一致。只靠数量级或只靠名称相近都不够。
"""
from __future__ import annotations

import re
import statistics
from dataclasses import dataclass, field
from datetime import date
from typing import Optional

from rapidfuzz import fuzz

from app.services.name_match import qualifier_conflict
from app.services.text_norm import normalize_alias
from app.services.typical import TypicalRange, range_fits
from app.services.units import Conversion, convert, normalize_unit

RANGE_RATIO = 3.0       # 参考范围上限相差超过这个倍数 → 不是同一个数量级
MAX_CANDIDATES = 8
_PAREN = re.compile(r"[(（\[【][^)）\]】]*[)）\]】]")
# 名称上的区分词：一边有、一边没有 → 不合并（游离 / 总另由 qualifier_conflict 判断）
_MARKERS = (("比值", re.compile(r"比值|比率|ratio|[:/：]")),
            ("抗体", re.compile(r"抗体|antibod|\bab\b|\bigg\b|\bigm\b|\biga\b")))


@dataclass(frozen=True)
class Side:
    """合并的一方（被并掉的自建指标，或目标指标）。"""
    code: str
    name: str
    std_unit: str            # "" = 没有标准单位
    context: str             # "" / urine / stool
    result_type: str         # 指标的默认结果类型：numeric / qualitative / text
    names: tuple[str, ...]   # 名称 + 写法（自建指标：报告上印的原名；目标：指标库里的写法）


@dataclass(frozen=True)
class Result:
    result_id: int
    member_id: int
    day: date
    result_type: str
    raw_value: str
    value_num: Optional[float]
    unit: str                # 这条结果现在存的单位（unit_std，没有就用 unit_raw）
    ref_low: Optional[float]
    ref_high: Optional[float]
    ref_text: Optional[str]
    hospital: str = ""


@dataclass
class Line:
    result: Result
    value: Optional[float] = None   # 换算到目标单位后
    ref_low: Optional[float] = None
    ref_high: Optional[float] = None
    converted: bool = False         # 单位确实换了（不只是写法不同）


@dataclass
class Check:
    lines: list[Line] = field(default_factory=list)
    blocks: list[str] = field(default_factory=list)     # 不能合并的原因
    evidence: list[str] = field(default_factory=list)   # 判断为同一个检查的依据

    @property
    def ok(self) -> bool:
        return not self.blocks and bool(self.evidence) and bool(self.lines)


def _norm(name: str) -> str:
    return normalize_alias(_PAREN.sub("", name or ""))


def _kind(result_type: str) -> str:
    return {"numeric": "number", "range": "number"}.get(result_type, result_type)


def _markers(names: list[str]) -> set[str]:
    text = " ".join(_PAREN.sub("", n).lower() for n in names)  # “血小板计数（Thousand/uL）”括号里的单位不算
    return {label for label, rx in _MARKERS if rx.search(text)}


def name_score(src: Side, target: Side) -> float:
    """排序用的名称相近程度（只用来排候选的先后，从不作为合并的依据）。"""
    a = [_norm(n) for n in (src.name, *src.names) if _norm(n)]
    b = [_norm(n) for n in (target.name, *target.names) if _norm(n)]
    return max((fuzz.WRatio(x, y) for x in a for y in b), default=0.0)


def _named(side: Side) -> dict[str, str]:
    """归一化写法（去掉括号）→ 原来的写法（页面上显示原文，不显示归一化后的）。"""
    out: dict[str, str] = {}
    for n in (side.name, *side.names):
        k = _norm(n)
        if k and k not in out:
            out[k] = n
    return out


def _contains(src: Side, target: Side) -> Optional[str]:
    a, b = _named(src), _named(target)
    for x in a:
        for y in b:
            short, long_ = sorted((x, y), key=len)
            if len(short) >= 3 and len(short) * 2 >= len(long_) and short in long_:
                return f"名称“{a[x]}”和“{b[y]}”"
    return None


def _same_name(src: Side, target: Side) -> Optional[str]:
    a, b = _named(src), _named(target)
    hit = sorted(set(a) & set(b))
    return f"报告上的“{a[hit[0]]}”是「{target.name}」的写法" if hit else None


def _convert(v: Optional[float], unit: str, target: Side, conversions: list[Conversion]) -> tuple[bool, Optional[float]]:
    if v is None:
        return True, None
    if not target.std_unit or normalize_unit(unit) == normalize_unit(target.std_unit):
        return True, v
    if not unit:
        return False, None
    c = convert(v, unit, target.std_unit, target.code, conversions)
    return c is not None, c


def check(src: Side, results: list[Result], target: Side, conversions: list[Conversion],
          typical: dict[str, TypicalRange], target_results: list[Result]) -> Check:
    """能不能把 src 的全部结果并到 target。target_results：目标指标已有的结果（本账户各成员，单位为目标标准单位）。"""
    out = Check()
    if src.code == target.code:
        out.blocks.append("不能合并到它自己")
        return out
    if not results:
        out.blocks.append("这个指标还没有结果，不需要合并")
        return out
    if (src.context or "") != (target.context or ""):
        out.blocks.append("标本不同（血液 / 尿液 / 粪便）")
    kinds = {_kind(r.result_type) for r in results}
    if "text" in kinds:
        out.blocks.append("有文字结果，无法核对是不是同一个检查")
    want = {"qualitative": "qualitative", "numeric": "number", "range": "number"}.get(target.result_type)
    if want and kinds - {want, "text"}:
        out.blocks.append("结果类型不同：一边是数值，一边是阴性 / 阳性")
    src_names = [src.name, *src.names]
    tgt_names = [target.name, *target.names]
    if qualifier_conflict(" ".join(src_names), tgt_names) or qualifier_conflict(target.name, src_names):
        out.blocks.append("一边是“游离”、一边是“总量”，不是同一个检查")
    m_src, m_tgt = _markers(src_names), _markers([target.name])
    for label in sorted(m_src ^ m_tgt):
        out.blocks.append(f"一边是“{label}”、另一边不是，不是同一个检查")

    taken = {(r.member_id, r.day) for r in target_results}
    tgt_highs = [r.ref_high for r in target_results if r.ref_high and r.ref_high > 0]
    tgt_high = statistics.median(tgt_highs) if tgt_highs else None
    fits = 0
    for r in sorted(results, key=lambda r: r.day):
        line = Line(r)
        ok_v, line.value = _convert(r.value_num, r.unit, target, conversions)
        ok_lo, line.ref_low = _convert(r.ref_low, r.unit, target, conversions)
        ok_hi, line.ref_high = _convert(r.ref_high, r.unit, target, conversions)
        line.converted = bool(target.std_unit) and normalize_unit(r.unit) != normalize_unit(target.std_unit)
        out.lines.append(line)
        if _kind(r.result_type) == "number" and r.value_num is None:
            ok_v = False
        if not (ok_v and ok_lo and ok_hi):
            out.blocks.append(f"{r.day} 的结果 {r.raw_value} {r.unit or '（无单位）'} 换算不到 {target.std_unit or '目标的单位'}"
                              "（单位表里没有这种换算）")
            continue
        if (r.member_id, r.day) in taken:
            out.blocks.append(f"{r.day} 在「{target.name}」下已经有结果")
        if target.std_unit and r.ref_high and r.ref_high > 0:
            f = range_fits(r.ref_low, r.ref_high, r.unit, target.code, typical, conversions)
            if f is False:
                out.blocks.append(f"{r.day} 印的参考范围（{r.ref_text}）换算后和「{target.name}」的常见范围差得太远")
            elif f:
                fits += 1
            if tgt_high and line.ref_high:
                ratio = line.ref_high / tgt_high
                if not 1 / RANGE_RATIO <= ratio <= RANGE_RATIO:
                    out.blocks.append(f"{r.day} 印的参考范围（{r.ref_text}）换算后和「{target.name}」已有结果的参考范围差得太远")
                else:
                    fits += 1
    # 正面依据（缺了就不合并）：名称（去掉括号）和目标的某个写法完全相同；
    # 或者名称一个包含另一个、而且至少一条结果的参考范围换算后数量级一致（两条都要）。
    # 只靠数量级不算（阴离子间隙和随机血糖都是十几 mmol/L），只靠名称包含也不算（“平均血糖”包含“血糖”）。
    if (hit := _same_name(src, target)):
        out.evidence.append(hit)
    elif target.std_unit and kinds <= {"number"} and fits and (hit := _contains(src, target)):
        out.evidence += [hit + "一个包含另一个", "参考范围换算后数量级一致"]
    if not out.blocks and not out.evidence:
        out.blocks.append("名称和指标库里的写法对不上，没法确认是同一个检查" if not target.std_unit else
                          "名称对不上、或参考范围没法核对（报告没印或没有常见范围），没法确认是同一个检查")
    out.blocks = list(dict.fromkeys(out.blocks))
    return out


def candidates(src: Side, results: list[Result], targets: list[tuple[Side, list[Result]]],
               conversions: list[Conversion], typical: dict[str, TypicalRange]) -> list[tuple[Side, Check]]:
    """能安全合并的目标（check 通过的），按名称相近程度排序，最多 MAX_CANDIDATES 个。"""
    ok = []
    for target, tres in targets:
        c = check(src, results, target, conversions, typical, tres)
        if c.ok:
            ok.append((name_score(src, target), target.name, target, c))
    ok.sort(key=lambda t: (-t[0], t[1]))
    return [(t, c) for _, _, t, c in ok[:MAX_CANDIDATES]]
