"""健康总结（半年 / 一年 / 自然年 / 自选时间段）：哪些指标改善、待改善、持续异常、保持正常（用户要求不用“恶化”这类说法）。纯函数，不访问数据库。

判断规则全部在代码里（不交给模型）：
- 正常 / 偏高 / 偏低 / 异常 一律用入库时存下的 is_abnormal + flag（按每份检查单自己印的参考范围，不重新计算），
  所以“高才是好”的项目（乙肝表面抗体等）入库时已经处理好了。
- 比较时间段里第一次和最后一次结果；时间段里只有一次时，和时间段开始前最近的一次比。
- 数值升降只在两次单位相同、都是确定数值（不是 <0.5 这种区间）时比较；变化要超过门槛（change_threshold）才算“有变化”，
  避免把测量误差和舍入当成变化。
- 正常 ↔ 异常的翻转必须有数值同方向的明显变化才算改善 / 待改善；否则多半是各医院参考范围不同或在界限附近 → “界限附近”。
- 没有参考范围、也没判为异常的结果不算“正常”，不参与比较。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Optional

from app.enums import ResultType
from app.services.abnormal import classify_qualitative
from app.services.trends import ItemMeta, Row, hospital_label, ref_label, sort_rows, unit_of, value_label

REL_CHANGE = 0.05        # 数值变化至少是前一次的 5% …
RANGE_CHANGE = 0.25      # … 或参考范围宽度的 25%（取两者中较小的）才算“有变化”
DEFAULT_PERIOD = "year"
MAX_STEPS = 3            # 每个需要关注的指标最多显示几条建议

# 分组：顺序就是页面上的顺序
KINDS = {
    "worse": "待改善",
    "persist": "持续异常",
    "border": "界限附近",
    "better": "改善",
    "stable": "保持正常",
    "single": "只有一次结果",   # 页面和 AI 总结都不显示（用户要求只说重点）
    "nocompare": "无法比较",    # 同上
}
SHOWN = ("worse", "persist", "border", "better", "stable")
ATTENTION = ("worse", "persist", "border")


# —— 时间段 ——
@dataclass(frozen=True)
class Period:
    key: str            # half / year / y2025 / custom
    label: str
    start: date
    end: date


def months_back(d: date, n: int) -> date:
    """n 个月前的同一天（没有这一天时取那个月的最后一天）。"""
    y, m = divmod(d.year * 12 + d.month - 1 - n, 12)
    m += 1
    for day in (d.day, 30, 29, 28):
        try:
            return date(y, m, day)
        except ValueError:
            continue
    return date(y, m, 28)


def _parse_date(s: Optional[str]) -> Optional[date]:
    try:
        return date.fromisoformat((s or "").strip())
    except ValueError:
        return None


def resolve_period(key: Optional[str], start: Optional[str], end: Optional[str],
                   today: date) -> tuple[Period, Optional[str]]:
    """把网址参数变成时间段；返回 (时间段, 错误提示)。认不出的参数 → 最近一年。"""
    key = (key or DEFAULT_PERIOD).strip()
    if key == "half":
        return Period("half", "最近半年", months_back(today, 6) + timedelta(days=1), today), None
    m = re.fullmatch(r"y(\d{4})", key)
    if m and 1900 < int(m.group(1)) <= today.year:
        y = int(m.group(1))
        return Period(key, f"{y} 年", date(y, 1, 1), date(y, 12, 31)), None
    if key == "custom":
        a, b = _parse_date(start), _parse_date(end)
        if a is None or b is None:
            err = "请选择开始和结束日期"
        elif a > b:
            err = "开始日期不能晚于结束日期"
        else:
            return Period("custom", f"{a.isoformat()} 至 {b.isoformat()}", a, b), None
        return _year(today), err
    return _year(today), None


def _year(today: date) -> Period:
    return Period("year", "最近一年", months_back(today, 12) + timedelta(days=1), today)


def years_with_data(rows_by_item: dict[str, list[Row]]) -> list[int]:
    return sorted({_day(r).year for rows in rows_by_item.values() for r in rows}, reverse=True)


# —— 单条结果的状态 ——
def _day(r: Row) -> date:
    return r.sampled_at.date() if isinstance(r.sampled_at, datetime) else r.sampled_at


def has_ref(r: Row) -> bool:
    """有能判断正常与否的参考范围：有上下限，或文字里有数字 / 阴性阳性（“NotEstab.” 这类不算）。"""
    if r.ref_low is not None or r.ref_high is not None:
        return True
    text = (r.ref_text or "").strip()
    return bool(re.search(r"\d", text)) or classify_qualitative(text) != "unknown"


def state(r: Row) -> str:
    """normal / high / low / abnormal（异常但没有方向，如阳性）/ unknown（没有参考范围，判断不了）。"""
    if r.is_abnormal:
        return r.flag if r.flag in ("high", "low") else "abnormal"
    return "normal" if has_ref(r) else "unknown"


def _is_plain_number(r: Row) -> bool:
    return r.result_type == ResultType.numeric.value and r.value_std is not None and not r.comparator


def comparable(a: Row, b: Row) -> bool:
    """两次结果能不能比大小：都是确定数值（不是 <0.5）、单位相同。"""
    return _is_plain_number(a) and _is_plain_number(b) and unit_of(a) == unit_of(b)


def _step(r: Row) -> float:
    """报告上最后一位数字代表的大小（换算到 value_std 的单位）。"""
    m = re.search(r"\d+(?:\.(\d+))?", r.raw_value or "")
    if not m:
        return 0.0
    step = 10.0 ** -len(m.group(1) or "")
    if r.value_num:
        step *= abs(r.value_std / r.value_num)
    return step


def change_threshold(a: Row, b: Row) -> float:
    """多大的变化才算“有变化”：min(前一次的 5%, 参考范围宽度的 25%)，且不小于两次报告的舍入误差。"""
    thr = abs(a.value_std) * REL_CHANGE
    if a.ref_low is not None and a.ref_high is not None and a.ref_high > a.ref_low:
        thr = min(thr, (a.ref_high - a.ref_low) * RANGE_CHANGE)
    return max(thr, _step(a), _step(b))


def movement(a: Row, b: Row) -> Optional[int]:
    """数值从 a 到 b：+1 明显升高，-1 明显下降，0 没有明显变化；不能比较 → None。"""
    if not comparable(a, b):
        return None
    d = b.value_std - a.value_std
    if abs(d) <= change_threshold(a, b) + 1e-9 * max(1.0, abs(a.value_std)):
        return 0
    return 1 if d > 0 else -1


def qual_rank(r: Row) -> Optional[int]:
    """定性结果的强弱：阴性 0 < 弱阳性 1 < 阳性 / + 2 < ++ 3 …；认不出 → None。"""
    text = (r.value_text or r.raw_value or "").strip()
    cls = classify_qualitative(text)
    if cls == "negative":
        return 0
    if cls == "weak_positive":
        return 1
    if cls == "positive":
        plus = text.count("+") or (int(text[0]) if text[:1].isdigit() else 0)
        return 1 + max(plus, 1)
    return None


# —— 一个指标的比较 ——
@dataclass(frozen=True)
class Point:
    day: date
    value: str
    unit: str
    ref: str
    state: str
    report_id: int
    hospital: str


def point(r: Row) -> Point:
    is_num = r.value_std is not None and r.result_type in (ResultType.numeric.value, ResultType.range.value)
    return Point(_day(r), value_label(r), unit_of(r) if is_num else "", ref_label(r), state(r), r.report_id,
                 hospital_label(r.hospital))


@dataclass(frozen=True)
class ItemChange:
    code: str
    name: str
    kind: str                     # KINDS 的键
    label: str                    # 页面上的小标签：改善 / 待改善 / 偏离加大 / 有所减轻 / 持续偏高 / 界限附近 / 保持正常 …
    last: Point
    prev: Optional[Point] = None
    prev_before: bool = False     # prev 在时间段开始之前
    move: Optional[int] = None    # +1 / -1 / 0 / None（不能比较）
    note: str = ""
    count: int = 0                # 时间段里的结果数
    abnormal_count: int = 0       # 其中异常的次数
    direction: str = "none"       # 解释和建议按哪个方向取：high / low / abnormal / none
    sort_key: tuple = ()


_DIR_WORD = {"high": "偏高", "low": "偏低", "abnormal": "异常"}


def judge_pair(prev: Row, last: Row, high_is_normal: bool = False) -> tuple[str, str, str]:
    """两次结果 → (分组, 标签, 说明)。prev、last 的状态都不是 unknown。"""
    a, b = state(prev), state(last)
    mv = movement(prev, last)
    if a == "normal" and b == "normal":
        return "stable", "保持正常", ""
    if a != "normal" and b == "normal":
        back = {"high": -1, "low": 1}.get(a)
        if back is None or mv is None:
            return "better", "改善", ("" if back is None else "按各次报告的参考范围判断")
        if mv == back:
            return "better", "改善", ""
        return "border", "界限附近", "数值变化不大，多半是各医院参考范围不同或在界限附近波动"
    if a == "normal":
        away = {"high": 1, "low": -1}.get(b)
        if away is None or mv is None:
            return "worse", "待改善", ("" if away is None else "按各次报告的参考范围判断")
        if mv == away:
            return "worse", "待改善", ""
        return "border", "界限附近", "数值变化不大，多半是各医院参考范围不同或在界限附近波动"
    # 两次都异常
    if {a, b} == {"high", "low"}:
        return "worse", "方向改变", f"从{_DIR_WORD[a]}变成{_DIR_WORD[b]}"
    if a == b and a in ("high", "low"):
        away = 1 if a == "high" else -1
        if mv == away:
            return "worse", "偏离加大", ""
        if mv == -away:
            return "persist", "有所减轻", f"仍然{_DIR_WORD[a]}"
        return "persist", f"持续{_DIR_WORD[a]}", ""
    ra, rb = qual_rank(prev), qual_rank(last)
    if ra is not None and rb is not None and ra != rb:
        worse = (rb > ra) != high_is_normal
        return ("worse", "偏离加大", "") if worse else ("persist", "有所减轻", "仍然异常")
    return "persist", "持续异常", ""


def item_change(rows: list[Row], meta: ItemMeta, period: Period, high_is_normal: bool = False) -> Optional[ItemChange]:
    """一个指标在时间段里的变化；时间段里没有结果 → None。"""
    rows = sort_rows(rows)
    inside = [r for r in rows if period.start <= _day(r) <= period.end]
    if not inside:
        return None
    count, n_abn = len(inside), sum(r.is_abnormal for r in inside)
    cat = min(meta.categories) if meta.categories else (10 ** 9, "")
    base = dict(code=meta.code, name=meta.name, count=count, abnormal_count=n_abn,
                sort_key=(cat, meta.sort_order, meta.name))
    known = [r for r in inside if state(r) != "unknown"]
    if not known:
        return ItemChange(kind="nocompare", label="无法比较", last=point(inside[-1]),
                          note=_why_nocompare(inside[-1]), **base)
    last = known[-1]
    prev, before = (known[0], False) if len(known) >= 2 else (None, False)
    if prev is None:
        earlier = [r for r in rows if _day(r) < period.start and state(r) != "unknown"]
        if earlier:
            prev, before = earlier[-1], True
    if prev is None:
        s = state(last)
        return ItemChange(kind="single", label="正常" if s == "normal" else _DIR_WORD[s], last=point(last),
                          direction="none" if s == "normal" else s, **base)
    kind, label, note = judge_pair(prev, last, high_is_normal)
    mv = movement(prev, last)
    if kind == "stable" and n_abn:
        note = f"期间 {count} 次中有 {n_abn} 次异常"
    elif kind == "stable" and mv:
        note = f"数值明显{'升高' if mv > 0 else '下降'}，仍在参考范围内"
    s_last, s_prev = state(last), state(prev)
    direction = s_last if s_last != "normal" else (s_prev if kind == "border" else "none")
    return ItemChange(kind=kind, label=label, last=point(last), prev=point(prev), prev_before=before,
                      move=mv, note=note, direction=direction, **base)


def _why_nocompare(r: Row) -> str:
    if r.result_type == ResultType.text.value:
        return "文字结果"
    return "报告上没有可用的参考范围"


@dataclass
class Summary:
    period: Period
    groups: dict[str, list[ItemChange]] = field(default_factory=dict)

    def count(self, kind: str) -> int:
        return len(self.groups.get(kind, []))

    @property
    def total(self) -> int:
        return sum(len(v) for v in self.groups.values())

    @property
    def attention(self) -> list[ItemChange]:
        return [c for k in ATTENTION for c in self.groups.get(k, [])]


def build_summary(rows_by_item: dict[str, list[Row]], metas: dict[str, ItemMeta], period: Period,
                  high_is_normal: set[str] = frozenset()) -> Summary:
    out = Summary(period, {k: [] for k in KINDS})
    for code, rows in rows_by_item.items():
        if code not in metas or not rows:
            continue
        c = item_change(rows, metas[code], period, code in high_is_normal)
        if c:
            out.groups[c.kind].append(c)
    for v in out.groups.values():
        v.sort(key=lambda c: c.sort_key)
    return out


# —— 解释和建议（来自已整理好的指标说明和 item_guidance.csv）——
_OPPOSITE = {"high": ("偏低", "降低"), "low": ("偏高", "升高"), "abnormal": ()}
_SAME = {"high": ("偏高", "升高"), "low": ("偏低", "降低"), "abnormal": ("阳性",)}


def pick_steps(steps: list, direction: str, limit: int = MAX_STEPS) -> list:
    """从“如何改善”里挑最多 limit 条：去掉开头写着相反方向的（偏高时不要“偏低时…”），写着同方向的排前面。"""
    if direction not in _OPPOSITE:
        return []
    keep = [s for s in steps if not s.text.startswith(_OPPOSITE[direction])]
    keep.sort(key=lambda s: 0 if s.text.startswith(_SAME[direction]) else 1)  # 稳定排序，其余保持原顺序
    return keep[:limit]


def meaning(direction: str, high_meaning: Optional[str], low_meaning: Optional[str]) -> Optional[str]:
    """偏高 / 阳性 → 偏高的含义；偏低 → 偏低的含义。"""
    if direction in ("high", "abnormal"):
        return high_meaning
    if direction == "low":
        return low_meaning
    return None


# —— 给本地模型的材料（只有代码算好的结果；不含姓名、医院）——
SUMMARY_PROMPT = """下面是一位家庭成员在一段时间里化验结果的变化，分类（改善、待改善、持续异常、界限附近、保持正常）已经由程序按每份检查单印的参考范围算好。
请用通顺的口语写一段总结，帮他看懂：
1. 先用一两句话说整体情况；
2. 再说需要关注的指标（待改善、持续异常、界限附近）意味着什么、平时可以怎么做，解释和建议以附带的“指标说明”为准；
3. 再简单肯定改善和保持正常的方面；
4. 最后提醒按时复查、有问题找医生。
必须遵守：
- 只能使用下面给出的数值、日期和分类，不要改变分类，不要编造没有给出的指标或数字，也不要自己推算新的数字。
- “界限附近”表示数值变化不大，可能是各医院参考范围不同，不要说成明显好转或变差。
- 语气平和，不要用“恶化”“严重”这类吓人的词。
- 不超过 400 字。"""


def _pt(p: Point) -> str:
    mark = {"high": "↑", "low": "↓", "abnormal": "（异常）"}.get(p.state, "")
    ref = f"，参考范围 {p.ref}" if p.ref else ""
    unit = f" {p.unit}" if p.unit else ""
    return f"{p.day.isoformat()} {p.value}{unit}{mark}{ref}"


def ai_context(s: Summary, sex_age: str, notes: dict[str, tuple[Optional[str], list[str]]]) -> str:
    """notes：code → (含义, 建议列表)，只给需要关注的指标。"""
    lines = [f"时间段：{s.period.label}（{s.period.start.isoformat()} 至 {s.period.end.isoformat()}）"]
    if sex_age:
        lines.append(f"成员：{sex_age}")
    for kind in SHOWN:
        title, items = KINDS[kind], s.groups.get(kind) or []
        if not items:
            continue
        lines.append(f"\n【{title}】")
        for c in items:
            if c.prev:
                when = "（时间段前）" if c.prev_before else ""
                text = f"- {c.name}：{_pt(c.prev)}{when} → {_pt(c.last)}；{c.label}"
            else:
                text = f"- {c.name}：{_pt(c.last)}；{c.label}"
            if c.note:
                text += f"（{c.note}）"
            lines.append(text)
            mean, steps = notes.get(c.code, (None, []))
            if mean:
                lines.append(f"  指标说明：{mean}")
            for st in steps:
                lines.append(f"  建议：{st}")
    return "\n".join(lines)


def ai_messages(system_prompt: str, context: str, today: date) -> list[dict]:
    return [{"role": "system", "content": system_prompt + f"\n\n今天是 {today.isoformat()}。"},
            {"role": "user", "content": SUMMARY_PROMPT + "\n\n" + context}]


_NUM = re.compile(r"\d+(?:\.\d+)?")


def unknown_numbers(answer: str, context: str) -> list[str]:
    """回答里出现、但给模型的材料里没有的数字（列表序号、12 以内的整数和 120 不算）。"""
    allowed = set(_NUM.findall(context)) | {"120"}
    for n in list(allowed):  # 5.40 和 5.4 算同一个数
        allowed.add(n.rstrip("0").rstrip(".") if "." in n else n)
    out = []
    for n in _NUM.findall(answer):
        norm = n.rstrip("0").rstrip(".") if "." in n else n
        if n in allowed or norm in allowed or ("." not in n and int(n) <= 12):
            continue
        if n not in out:
            out.append(n)
    return out
