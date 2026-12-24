"""第 10 步：趋势图和指标总览的纯函数（不访问数据库，便于测试）。

输入是 Row（由 trends_db 从 TestResult + Report.hospital_name 生成），输出是可以直接
tojson 给前端 ECharts 的字典，以及模板用的小结构。
"""
import math
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Optional

from app.enums import ResultType
from app.services.abnormal import classify_qualitative
from app.services.units import normalize_unit

UNKNOWN_HOSPITAL = "医院未知"
SINGLE_PAD_DAYS = 15        # 只有一个日期时，参考范围色带左右各占的天数
DAY_MS = 86_400_000
QUAL_NAMES = {"negative": "阴性", "weak_positive": "弱阳性", "positive": "阳性", "unknown": ""}
OTHER_CATEGORY = "其他"


@dataclass(frozen=True)
class Row:
    """一条已入库的结果（只含画图需要的字段）。"""

    result_id: int
    report_id: int
    sampled_at: datetime
    hospital: Optional[str]
    result_type: str
    raw_value: str
    value_num: Optional[float] = None
    value_std: Optional[float] = None
    unit_std: Optional[str] = None
    unit_raw: Optional[str] = None
    comparator: Optional[str] = None
    value_text: Optional[str] = None
    ref_low: Optional[float] = None
    ref_high: Optional[float] = None
    ref_text: Optional[str] = None
    flag: str = "none"
    is_abnormal: bool = False


def _day(r: Row) -> date:
    return r.sampled_at.date() if isinstance(r.sampled_at, datetime) else r.sampled_at


def _ms(d: date) -> int:
    """日期 → 按 UTC 0 点算的毫秒数（前端用 getUTC* 显示，不受时区影响）。"""
    return (d - date(1970, 1, 1)).days * DAY_MS


def sort_rows(rows: list[Row]) -> list[Row]:
    return sorted(rows, key=lambda r: (_day(r), r.result_id))


def hospital_label(name: Optional[str]) -> str:
    return (name or "").strip() or UNKNOWN_HOSPITAL


def _is_number(r: Row) -> bool:
    return r.result_type in (ResultType.numeric.value, ResultType.range.value) and r.value_std is not None


def unit_of(r: Row) -> str:
    """数值所在的单位：有标准单位用标准单位；没有标准单位的项目（比值、自建项目）用原单位。"""
    if r.unit_std:
        return normalize_unit(r.unit_std)  # 自建单位存的是原写法（Thousand/uL），后来登记成 10^9/L 的写法：数值相同
    return normalize_unit(r.unit_raw) if r.unit_raw else ""


def chart_unit(rows: list[Row], std_unit: Optional[str]) -> Optional[str]:
    """画进图里的单位：项目的标准单位（有结果用它时），否则出现最多的单位（并列取最早出现的）。"""
    nums = [r for r in sort_rows(rows) if _is_number(r)]
    if not nums:
        return None
    if std_unit and any(unit_of(r) == std_unit for r in nums):
        return std_unit
    counts = Counter(unit_of(r) for r in nums)
    best = max(counts.values())
    return next(unit_of(r) for r in nums if counts[unit_of(r)] == best)


@dataclass
class Split:
    unit: Optional[str]                 # 图的单位（"" = 没有单位）
    numeric: list[Row] = field(default_factory=list)
    qualitative: list[Row] = field(default_factory=list)
    other: list[tuple[Row, str]] = field(default_factory=list)  # (结果, 没画进图的原因)


def split_rows(rows: list[Row], std_unit: Optional[str]) -> Split:
    """分成：画折线的数值、画色块的定性、只在表里列出的其他结果。"""
    unit = chart_unit(rows, std_unit)
    s = Split(unit)
    for r in sort_rows(rows):
        if _is_number(r):
            if unit_of(r) == unit:
                s.numeric.append(r)
            else:
                s.other.append((r, f"单位 {unit_of(r) or '无'} 与图中的 {unit or '无'} 不同，未画入图中"))
        elif r.result_type == ResultType.qualitative.value:
            s.qualitative.append(r)
        elif r.result_type == ResultType.text.value:
            s.other.append((r, "文字结果"))
        else:
            s.other.append((r, "没有可画的数值"))
    return s


def _decimals(text: str) -> Optional[int]:
    m = re.search(r"\d+(?:\.(\d+))?", text or "")
    return len(m.group(1) or "") if m else None


def format_number(v: float, raw_value: str = "", converted: bool = False) -> str:
    """原单位：保留报告上的小数位数；换算过：保留 3 位有效数字。"""
    if not converted:
        d = _decimals(raw_value)
        if d is not None:
            return f"{v:.{d}f}"
    if v == 0:
        return "0"
    d = max(0, 2 - math.floor(math.log10(abs(v))))
    s = f"{v:.{d}f}"
    return s.rstrip("0").rstrip(".") if "." in s else s


def _converted(r: Row) -> bool:
    return r.value_num is None or abs(r.value_std - r.value_num) > 1e-9 * max(1.0, abs(r.value_num))


def value_label(r: Row) -> str:
    if r.value_std is None:
        return (r.value_text or r.raw_value or "").strip()
    return (r.comparator or "") + format_number(r.value_std, r.raw_value, _converted(r))


def ref_converted(r: Row) -> bool:
    """数值换算过单位、参考范围也有换算后的上下限：参考范围要按换算后的显示（和数值同一个单位）。"""
    return r.value_std is not None and _converted(r) and (r.ref_low is not None or r.ref_high is not None)


def ref_label(r: Row) -> str:
    """参考范围，和 value_label 同一个单位（2026-11-21，用户发现“62.8 μmol/L”配“0.57-1.00”（mg/dL 原文））：
    数值换算过 → 用入库时换算好的 ref_low / ref_high（3 位有效数字；只有一边的 <x / ≥x，符号照报告原文）；
    没换算 → 报告原文。"""
    if not ref_converted(r):
        return r.ref_text or ""
    lo, hi = r.ref_low, r.ref_high
    if lo is not None and hi is not None:
        return f"{format_number(lo, converted=True)}-{format_number(hi, converted=True)}"
    text = (r.ref_text or "").strip()
    if hi is not None:
        return ("≤" if text.startswith(("≤", "<=")) else "<") + format_number(hi, converted=True)
    return (">" if text.startswith(">") and not text.startswith(">=") else "≥") + format_number(lo, converted=True)


def y_extent(rows: list[Row]) -> tuple[float, float]:
    """纵轴范围：包含所有数值和参考范围的上下限，上方多留一点给数值标签；全是非负数时不低于 0。"""
    vals = [r.value_std for r in rows if r.value_std is not None]
    vals += [b for r in rows for b in (r.ref_low, r.ref_high) if b is not None]
    if not vals:
        return 0.0, 1.0
    lo, hi = min(vals), max(vals)
    span = hi - lo or abs(hi) or 1.0
    ymin, ymax = lo - span * 0.12, hi + span * 0.2
    if lo >= 0 and ymin < 0:
        ymin = 0.0
    return ymin, ymax


def segments(days: list[date]) -> list[tuple[int, int]]:
    """每个点的参考范围色带横向占的区间（毫秒）：到相邻日期的中点为止。
    同一天有几条结果时平分这一天的区间。days 必须已排序。"""
    if not days:
        return []
    uniq = sorted(set(days))
    xs = [_ms(d) for d in uniq]
    pad = SINGLE_PAD_DAYS * DAY_MS
    bounds: dict[date, tuple[int, int]] = {}
    for i, d in enumerate(uniq):
        left = (xs[i - 1] + xs[i]) // 2 if i > 0 else xs[i] - ((xs[1] - xs[0]) // 2 if len(xs) > 1 else pad)
        right = (xs[i] + xs[i + 1]) // 2 if i + 1 < len(xs) else xs[i] + ((xs[i] - xs[i - 1]) // 2 if len(xs) > 1 else pad)
        bounds[d] = (left, right)
    count = Counter(days)
    seen: Counter = Counter()
    out = []
    for d in days:
        left, right = bounds[d]
        width = (right - left) / count[d]
        k = seen[d]
        seen[d] += 1
        out.append((round(left + k * width), round(left + (k + 1) * width)))
    return out


def band_zones(low: Optional[float], high: Optional[float], ymin: float, ymax: float) -> list[tuple[str, float, float]]:
    """一个点的参考范围在纵轴上分成的区域：(low|normal|high, 下沿, 上沿)，截在 [ymin, ymax] 内。
    没有参考范围 → 空；只有上限（<5.2）→ 上限以下都算正常；只有下限 → 下限以上都算正常。"""
    if low is None and high is None:
        return []
    cuts = [("low", ymin, low if low is not None else ymin),
            ("normal", low if low is not None else ymin, high if high is not None else ymax),
            ("high", high if high is not None else ymax, ymax)]
    out = []
    for zone, a, b in cuts:
        a, b = max(a, ymin), min(b, ymax)
        if b > a:
            out.append((zone, a, b))
    return out


def _direction(r: Row) -> str:
    if not r.is_abnormal:
        return "none"
    return r.flag if r.flag in ("high", "low") else "abnormal"


def numeric_chart(rows: list[Row], unit: Optional[str]) -> dict[str, Any]:
    """折线图数据：点（每个点带标签、颜色方向、空心与否、医院、报告 ID）和每个点自己的参考范围色带。"""
    rows = sort_rows(rows)
    ymin, ymax = y_extent(rows)
    segs = segments([_day(r) for r in rows])
    points, bands = [], []
    for r, (left, right) in zip(rows, segs):
        h = hospital_label(r.hospital)
        points.append({
            "x": _ms(_day(r)), "date": _day(r).isoformat(), "y": r.value_std, "label": value_label(r),
            "hollow": r.result_type == ResultType.range.value, "dir": _direction(r),
            "hospital": h, "report_id": r.report_id,
            "ref": ref_label(r),
        })
        for zone, a, b in band_zones(r.ref_low, r.ref_high, ymin, ymax):
            bands.append([left, right, a, b, zone])
    return {"unit": unit or "", "ymin": ymin, "ymax": ymax, "points": points, "bands": bands,
            "xmin": segs[0][0] if segs else None, "xmax": segs[-1][1] if segs else None}


def qualitative_blocks(rows: list[Row]) -> list[dict[str, Any]]:
    """定性结果色块：日期、原文、分类、异常方向（颜色以入库时的判断为准）。"""
    out = []
    for r in sort_rows(rows):
        cls = classify_qualitative(r.value_text or r.raw_value)
        out.append({"date": _day(r).isoformat(), "label": (r.value_text or r.raw_value or "").strip() or QUAL_NAMES[cls],
                    "cls": cls, "dir": _direction(r), "hospital": hospital_label(r.hospital),
                    "report_id": r.report_id, "ref": r.ref_text or ""})
    return out


# —— 指标总览 ——
@dataclass(frozen=True)
class ItemMeta:
    code: str
    name: str
    sort_order: int
    std_unit: Optional[str]
    categories: tuple[tuple[int, str], ...] = ()  # (分类排序, 分类名)


@dataclass(frozen=True)
class ItemSummary:
    code: str
    name: str
    count: int
    abnormal_count: int
    latest_label: str
    latest_unit: str
    latest_date: date
    latest_dir: str           # none / high / low / abnormal
    latest_report_id: int


def summarize(rows: list[Row], meta: ItemMeta) -> ItemSummary:
    rows = sort_rows(rows)
    last = rows[-1]
    if _is_number(last):
        label, unit = value_label(last), unit_of(last)
    else:
        label, unit = (last.value_text or last.raw_value or "").strip(), ""
    return ItemSummary(meta.code, meta.name, len(rows), sum(r.is_abnormal for r in rows), label, unit,
                       _day(last), _direction(last), last.report_id)


def overview(rows_by_item: dict[str, list[Row]], metas: dict[str, ItemMeta],
             only_abnormal: bool = False, only_codes: Optional[set[str]] = None) -> list[tuple[str, list[ItemSummary]]]:
    """按分类分组的指标总览。一个项目属于多个分类时只放在排序最靠前的分类；没有分类的放在“其他”。
    only_abnormal：只留至少异常过一次的项目。only_codes：只留这些项目（“只看收藏”）。
    排序：异常多的在前——分类按“异常过的项目数”从多到少，分类内按“异常次数”从多到少；一样多时按字典顺序。"""
    groups: dict[tuple[int, str], list[tuple[int, ItemSummary]]] = {}
    for code, rows in rows_by_item.items():
        if not rows or code not in metas or (only_codes is not None and code not in only_codes):
            continue
        meta = metas[code]
        s = summarize(rows, meta)
        if only_abnormal and not s.abnormal_count:
            continue
        cat = min(meta.categories) if meta.categories else (10 ** 9, OTHER_CATEGORY)
        groups.setdefault(cat, []).append((meta.sort_order, s))
    ordered = sorted(groups.items(), key=lambda g: (-sum(1 for _, s in g[1] if s.abnormal_count), g[0]))
    return [(name, [s for _, s in sorted(items, key=lambda t: (-t[1].abnormal_count, t[0], t[1].name))])
            for (_, name), items in ordered]


# —— 分享 PDF（/trends/share） ——
def item_trend_data(rows: list[Row], std_unit: Optional[str]) -> dict[str, Any]:
    """一个项目的趋势数据（折线图、定性色块、明细表），不含用药标记（由调用方加）。
    extra：图中单位以外、换算不过去的数值，按单位各一张图（只在说明页和指标追踪页画，分享 PDF 只列在表里）。
    table 每行：(结果, 数值文字, 单位, 医院, 没画进图的原因, 参考范围)。"""
    split = split_rows(rows, std_unit)
    why = {r.result_id: reason for r, reason in split.other}
    # 换算不到图中单位的数值（“自己新增的单位”并到基础项目下后常见）：每种单位单独画一张图，不混进同一条线
    by_unit: dict[str, list[Row]] = {}
    for r, _ in split.other:
        if _is_number(r):
            by_unit.setdefault(unit_of(r), []).append(r)
    extra = []
    for unit, urows in by_unit.items():
        extra.append(numeric_chart(urows, unit))
        for r in urows:
            why.pop(r.result_id, None)
    return {
        "chart": numeric_chart(split.numeric, split.unit) if split.numeric else None,
        "extra": extra,
        "qual": qualitative_blocks(split.qualitative),
        "table": [(r, value_label(r), unit_of(r), hospital_label(r.hospital), why.get(r.result_id), ref_label(r))
                  for r in sort_rows(rows)],
        "count": len(rows),
    }


def share_filter_label(only_abnormal: bool, only_fav: bool) -> str:
    """PDF 抬头里说明包含哪些指标。"""
    if only_abnormal and only_fav:
        return "收藏的指标中异常过的"
    if only_abnormal:
        return "异常过的指标"
    if only_fav:
        return "收藏的指标"
    return "全部指标"


def share_filename(today: date) -> str:
    """分享的 PDF 文件名（不带姓名）。"""
    return f"指标记录_{today.isoformat()}.pdf"


def first_day(rows_by_item: dict[str, list[Row]], codes: list[str]) -> Optional[date]:
    """这些项目最早一次结果的日期（决定 PDF 里列出哪些已停用的药）。"""
    days = [_day(r) for c in codes for r in rows_by_item.get(c, [])]
    return min(days) if days else None
