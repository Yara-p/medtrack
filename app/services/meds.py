"""用药记录和健康事件（纯函数，不依赖数据库）：表单校验、某天在用的药、趋势图上的小旗和用药区间。

用药对象只需要有 name / dose / dose_unit / start_date / end_date / stop_reason 属性（Medication 或测试里的替身）；
事件对象需要 event_date / kind / title。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Iterable, Optional

DOSE_UNITS = ("mg", "g", "μg", "IU", "U", "片", "粒", "袋", "mL", "滴")
EVENT_KINDS = {"surgery": "手术", "illness": "生病", "diet": "饮食改变", "exercise": "运动", "other": "其他"}
STOP_REASONS = ("医生建议停药", "指标已正常", "副作用", "疗程结束", "自己停的")
MAX_NAME, MAX_REASON, MAX_NOTE = 64, 64, 200
MAX_DOSE = 100000
DAY_MS = 86400000


def ms(d: date) -> int:
    """日期 → 按 UTC 0 点算的毫秒数（与 services/trends.py 一致）。"""
    return (d - date(1970, 1, 1)).days * DAY_MS


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip())


def parse_date(text: str) -> Optional[date]:
    try:
        return date.fromisoformat((text or "").strip())
    except ValueError:
        return None


def parse_dose(text: str) -> tuple[Optional[float], Optional[str]]:
    """每天的量：空 → None；返回 (数值, 错误)。"""
    t = (text or "").strip().replace("，", ".").replace(",", ".")
    if not t:
        return None, None
    try:
        v = float(t)
    except ValueError:
        return None, "请填写数字，如 2 或 0.5"
    if not (0 < v <= MAX_DOSE):
        return None, "数量要大于 0"
    return round(v, 3), None


def fmt_num(v: Optional[float]) -> str:
    return "" if v is None else f"{v:g}"


def dose_text(dose: Optional[float], unit: Optional[str]) -> str:
    """“每天 2 mg”；没填剂量 → 空字符串。"""
    if dose is None:
        return ""
    return f"每天 {fmt_num(dose)}{(' ' + unit) if unit else ''}"


@dataclass
class MedForm:
    name: str = ""
    dose: Optional[float] = None
    dose_raw: str = ""
    dose_unit: str = "mg"
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    stop_reason: str = ""
    note: str = ""


def parse_med_form(name: str, dose: str, dose_unit: str, start: str, end: str, stop_reason: str, note: str,
                   today: date) -> tuple[MedForm, dict[str, str]]:
    f = MedForm(name=_clean(name)[:MAX_NAME + 1], dose_raw=(dose or "").strip(), dose_unit=_clean(dose_unit),
                stop_reason=_clean(stop_reason), note=_clean(note))
    errors: dict[str, str] = {}
    if not f.name:
        errors["name"] = "请填写药名"
    elif len(f.name) > MAX_NAME:
        errors["name"] = f"药名最多 {MAX_NAME} 个字"
    f.dose, err = parse_dose(dose)
    if err:
        errors["dose"] = err
    if f.dose is not None and not f.dose_unit:
        errors["dose"] = "请选择单位"
    if len(f.dose_unit) > 16:
        errors["dose"] = "单位太长"
    f.start_date = parse_date(start)
    if f.start_date is None:
        errors["start"] = "请填写开始日期"
    elif f.start_date > today:
        errors["start"] = "开始日期不能晚于今天"
    if (end or "").strip():
        f.end_date = parse_date(end)
        if f.end_date is None:
            errors["end"] = "日期格式不对"
        elif f.end_date > today:
            errors["end"] = "停药日期不能晚于今天；还在用就空着"
        elif f.start_date and f.end_date < f.start_date:
            errors["end"] = "停药日期不能早于开始日期"
    if len(f.stop_reason) > MAX_REASON:
        errors["stop_reason"] = f"最多 {MAX_REASON} 个字"
    if len(f.note) > MAX_NOTE:
        errors["note"] = f"最多 {MAX_NOTE} 个字"
    return f, errors


def parse_stop(end: str, stop_reason: str, start: date, today: date) -> tuple[Optional[date], str, Optional[str]]:
    """停药：返回 (停药日期, 原因, 错误)。"""
    d = parse_date(end)
    reason = _clean(stop_reason)
    if d is None:
        return None, reason, "请填写停药日期"
    if d > today:
        return None, reason, "停药日期不能晚于今天"
    if d < start:
        return None, reason, "停药日期不能早于开始日期"
    if len(reason) > MAX_REASON:
        return None, reason, f"停药原因最多 {MAX_REASON} 个字"
    return d, reason, None


def adjust_end(start: date, new_start: date) -> Optional[date]:
    """调整剂量：旧记录在新剂量开始的前一天结束；新剂量从旧记录第一天起 → None（直接改旧记录的剂量）。"""
    return None if new_start <= start else new_start - timedelta(days=1)


@dataclass
class EventForm:
    kind: str = "other"
    title: str = ""
    event_date: Optional[date] = None
    note: str = ""


def parse_event_form(kind: str, title: str, when: str, note: str, today: date) -> tuple[EventForm, dict[str, str]]:
    f = EventForm(kind=kind if kind in EVENT_KINDS else "other", title=_clean(title), note=_clean(note))
    errors: dict[str, str] = {}
    if not f.title:
        errors["title"] = "请写一下是什么事，如：阑尾切除、开始低盐饮食"
    elif len(f.title) > MAX_NAME:
        errors["title"] = f"最多 {MAX_NAME} 个字"
    f.event_date = parse_date(when)
    if f.event_date is None:
        errors["date"] = "请填写日期"
    elif f.event_date > today:
        errors["date"] = "日期不能晚于今天"
    if len(f.note) > MAX_NOTE:
        errors["note"] = f"最多 {MAX_NOTE} 个字"
    return f, errors


# —— 查询辅助 ——

def is_active(m, day: date) -> bool:
    return m.start_date <= day and (m.end_date is None or m.end_date >= day)


def active_on(meds: Iterable, day: date) -> list:
    return [m for m in meds if is_active(m, day)]


def ongoing(meds: Iterable) -> list:
    """还在用的（没有结束日期）。"""
    return [m for m in meds if m.end_date is None]


def sort_meds(meds: Iterable) -> list:
    """在用的在前，各自按开始日期从新到旧。"""
    return sorted(meds, key=lambda m: (m.end_date is not None, -m.start_date.toordinal(), m.name))


def name_suggestions(names: Iterable[str]) -> list[str]:
    """用户输入过的药名，去重（保留第一次出现的写法；调用方按最近使用排序后传入）。"""
    seen, out = set(), []
    for n in names:
        k = _clean(n)
        if k and k.lower() not in seen:
            seen.add(k.lower())
            out.append(k)
    return out


def _is_adjust_pair(old, new) -> bool:
    return (old is not new and old.end_date is not None and _clean(old.name).lower() == _clean(new.name).lower()
            and new.start_date == old.end_date + timedelta(days=1))


# —— 趋势图 ——

def chart_marks(meds_list: Iterable, events: Iterable, xmin: Optional[int], xmax: Optional[int]) -> dict[str, list]:
    """趋势图上的标记（只要落在图的时间范围里的）：用药 💊，停药 💊 加一道杠，其他事件灰色小旗。

    marks: [{x, date, cls: med|event, stop, items: [{cls, kind: start|stop|adjust|event, name, text}]}]
    同一天的开始/调整/事件合成一个标记（悬停时逐条列出；有用药就画 💊），同一天的停药单独一个加杠的 💊（stop），
    两个都有时 pair = True（页面把两个并排画）。
    同名药一条结束、下一条第二天开始 → 算调整剂量：画“剂量调整”，不画停药。
    """
    meds_list = list(meds_list)
    if xmin is None or xmax is None:
        return {"marks": []}
    by_day: dict[date, list[dict]] = {}

    def add(d: date, **kw):
        if xmin <= ms(d) <= xmax:
            by_day.setdefault(d, []).append(kw)

    for m in meds_list:
        dose = dose_text(m.dose, m.dose_unit)
        prev = next((o for o in meds_list if _is_adjust_pair(o, m)), None)
        nxt = next((o for o in meds_list if _is_adjust_pair(m, o)), None)
        if prev is not None:
            add(m.start_date, cls="med", kind="adjust", name=m.name,
                text=f"剂量调整：{dose_text(prev.dose, prev.dose_unit) or '未填'} → {dose or '未填'}")
        else:
            add(m.start_date, cls="med", kind="start", name=m.name, text="开始用药" + (f" · {dose}" if dose else ""))
        if m.end_date is not None and nxt is None:
            add(m.end_date, cls="med", kind="stop", name=m.name,
                text="停药" + (f" · {m.stop_reason}" if getattr(m, "stop_reason", None) else ""))
    for e in events:
        add(e.event_date, cls="event", kind="event", name=e.title, text=EVENT_KINDS.get(e.kind, "其他"))
    marks = []
    for d in sorted(by_day):
        items = sorted(by_day[d], key=lambda i: (i["cls"] != "med", i["name"]))
        groups = [g for g in ([i for i in items if i["kind"] != "stop"], [i for i in items if i["kind"] == "stop"]) if g]
        for g in groups:
            marks.append({"x": ms(d), "date": d.isoformat(),
                          "cls": "med" if any(i["cls"] == "med" for i in g) else "event",
                          "stop": g[0]["kind"] == "stop", "pair": len(groups) == 2, "items": g})
    return {"marks": marks}


def meds_context(meds: Iterable, since: Optional[date] = None) -> str:
    """给 AI 健康助手的用药文字（只有药名、每天剂量、起止日期；since 之前就停了的不带）。"""
    rows = [m for m in sort_meds(meds) if since is None or m.end_date is None or m.end_date >= since]
    if not rows:
        return ""
    lines = ["【用户记录的用药（用户自己填写）】"]
    for m in rows:
        when = f"{m.start_date.isoformat()} 起" + ("，仍在用" if m.end_date is None else f"，{m.end_date.isoformat()} 停")
        dose = dose_text(m.dose, m.dose_unit)
        lines.append(f"- {m.name}：{dose + '，' if dose else ''}{when}")
    return "\n".join(lines)


# —— 确认提交检查单后的“在用药吗？”卡片 ——

def prompt_questions(meds_list: Iterable, day: date, newest: bool, kept: Iterable[int]) -> tuple[list, list]:
    """返回 (要问“还在用吗”的药, 只列出来的药)。

    newest：这份检查单是这位成员采样日期最新的一份 → 逐个问还没停的药（开始日期不晚于采样日期、还没回答过）。
    不是最新的（补传旧单子）→ 不问“现在停了没”，只列出采样那天在用的药。
    """
    kept = set(kept)
    meds_list = list(meds_list)
    if newest:
        ask = [m for m in meds_list if m.end_date is None and m.start_date <= day and m.id not in kept]
        info = [m for m in meds_list if m.end_date is None and m.start_date <= day and m.id in kept]
        return ask, info
    return [], active_on(meds_list, day)


# —— 分享 PDF ——

def share_meds(meds_list: Iterable, since: Optional[date]) -> list[dict[str, Any]]:
    """分享的 PDF 里列出的用药：还在用的，加上 since（PDF 里最早一次结果）当天或之后才停的；在用的在前。"""
    out = []
    for m in sort_meds(meds_list):
        if m.end_date is not None and since is not None and m.end_date < since:
            continue
        out.append({"name": m.name, "dose": dose_text(m.dose, m.dose_unit), "start": m.start_date.isoformat(),
                    "end": m.end_date.isoformat() if m.end_date else None,
                    "reason": (getattr(m, "stop_reason", None) or "") if m.end_date else ""})
    return out
