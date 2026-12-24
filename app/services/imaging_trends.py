"""影像检查第 3 步：同一部位前后对比的趋势数据。纯函数（输入已入库的检查 / 病灶 / 测量值的简单数据）。

- 病灶大小：按（类型，左右）分组，每次检查取这一组里最大的那个的最大径。两次检查的病灶是不是同一个不判断。
- 分级：按（分级体系，类型，左右）分组，同一体系内画阶梯线；每次取最高的一级。
- 测量值：按（测量项，左右）分组；词表里有正常范围的画参考线。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from app.services.imaging_measures import FATTY_LIVER, Measure


@dataclass(frozen=True)
class ExamRow:
    id: int
    report_id: int
    day: str            # ISO 日期
    title: str


@dataclass(frozen=True)
class FindingRow:
    exam_id: int
    site: str
    kind: str
    side: str
    max_mm: Optional[float]
    largest: bool
    grade_system: str
    grade_value: str
    grade_num: Optional[float]


@dataclass(frozen=True)
class MeasureRow:
    exam_id: int
    code: str
    side: str
    value: float


def _point(e: ExamRow, v: float, label: str) -> dict:
    return {"d": e.day, "v": v, "label": label, "url": f"/reports/{e.report_id}", "title": e.title}


def _side(side: str) -> str:
    return f"{side}侧 " if side in ("左", "右") else ("双侧 " if side == "双侧" else "")


def series(site: str, exams: list[ExamRow], findings: list[FindingRow], measures: list[MeasureRow],
           defs: dict[str, Measure]) -> list[dict]:
    """[{key, title, note, unit, step, normal_low, normal_high, points:[{d, v, label, url, title}]}]，按日期排序。"""
    by_id = {e.id: e for e in exams}
    out: list[dict] = []

    sizes: dict[tuple[str, str], dict[int, tuple[float, bool]]] = {}
    grades: dict[tuple[str, str, str], dict[int, tuple[float, str]]] = {}
    for f in findings:
        if f.site != site or f.exam_id not in by_id:
            continue
        if f.max_mm is not None:
            cur = sizes.setdefault((f.kind, f.side), {}).get(f.exam_id)
            if cur is None or f.max_mm > cur[0]:
                sizes[(f.kind, f.side)][f.exam_id] = (f.max_mm, f.largest)
        if f.grade_num is not None and f.grade_system:
            cur = grades.setdefault((f.grade_system, f.kind, f.side), {}).get(f.exam_id)
            if cur is None or f.grade_num > cur[0]:
                grades[(f.grade_system, f.kind, f.side)][f.exam_id] = (f.grade_num, f.grade_value)

    for (kind, side), pts in sorted(sizes.items()):
        points = [_point(by_id[i], v, f"{v:g}") for i, (v, _) in pts.items()]
        out.append({"key": f"size-{kind}-{side}", "title": f"{_side(side)}{kind} · 最大径", "unit": "mm",
                    "note": "每次检查取这一组里最大的那个；两次的病灶不一定是同一个。",
                    "step": False, "normal_low": None, "normal_high": None, "points": _sorted(points)})
    for (system, kind, side), pts in sorted(grades.items()):
        points = [_point(by_id[i], v, f"{val}类") for i, (v, val) in pts.items()]
        out.append({"key": f"grade-{system}-{kind}-{side}", "title": f"{_side(side)}{kind} · {system} 分级",
                    "unit": "类", "note": "每次检查取这一组里最高的一级。", "step": True,
                    "normal_low": None, "normal_high": None, "points": _sorted(points)})

    groups: dict[tuple[str, str], list[dict]] = {}
    for m in measures:
        d = defs.get(m.code)
        if m.exam_id not in by_id or d is None or d.site != site:
            continue
        label = {1.0: "轻度", 1.5: "轻-中度", 2.0: "中度", 2.5: "中-重度", 3.0: "重度"}.get(m.value, f"{m.value:g}") \
            if m.code == FATTY_LIVER else f"{m.value:g}"
        groups.setdefault((m.code, m.side), []).append(_point(by_id[m.exam_id], m.value, label))
    order = list(defs)
    for (code, side), points in sorted(groups.items(), key=lambda kv: (order.index(kv[0][0]), kv[0][1])):
        d = defs[code]
        out.append({"key": f"m-{code}-{side}", "title": f"{d.name}{'（' + side + '）' if side else ''}",
                    "unit": "" if code == FATTY_LIVER else d.unit,
                    "note": "1 = 轻度，2 = 中度，3 = 重度" if code == FATTY_LIVER else "",
                    "step": code == FATTY_LIVER, "normal_low": d.normal_low, "normal_high": d.normal_high,
                    "points": _sorted(points)})
    return out


def _sorted(points: list[dict]) -> list[dict]:
    return sorted(points, key=lambda p: p["d"])
