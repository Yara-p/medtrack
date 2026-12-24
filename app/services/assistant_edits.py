"""健康助手代用户“修改”和“提交意见反馈”（纯函数；新增见 assistant_actions.py，两者共用卡片流程）。

2026-11-19 用户决定的权限：可以新增、修改家庭成员 / 用药 / 其他事件，可以提交意见反馈；
**不能删除任何东西，不能碰检查单和化验结果**（没有对应的工具，模型做不到）。
- 改哪一条由代码在账户的记录里找（Records），卡片上的“改前”也取自数据库，不让模型写旧值。
- 卡片只记“要改成什么”（changes）；确认时重新读数据库，合并后用网页表单相同的校验。
卡片字段（在 assistant_actions 的通用字段之外）：
  target_id（要改的记录，找不到/不唯一为 None）、op（用药：edit|stop|adjust）、changes、args（模型给的参数，重放用）、
  ready（能否确认）、ok（确认按钮文字）
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Optional

from app.services import feedback as fsvc
from app.services import meds

GENDER_IN = {"男": "male", "女": "female", "male": "male", "female": "female"}
GENDER_CN = {"male": "男", "female": "女"}
MED_OPS = {"修改": "edit", "停药": "stop", "调整剂量": "adjust"}
FEATURE_IN = {v: k for k, v in fsvc.FEATURES.items()} | {"其他": "other"}
_DATE = {"type": "string", "description": "日期 YYYY-MM-DD；用户没说就留空"}
_WHO = {"type": "string", "description": "哪位家庭成员（姓名或称呼，如 爸爸）"}

EDIT_TOOLS = [
    {"type": "function", "function": {
        "name": "edit_family_member",
        "description": "用户要求修改某位家庭成员的信息（姓名、性别、出生日期、关系、身高、体重）时调用。只填要改的字段。"
                       "调用后网页显示确认卡片，用户确认后才保存。不能删除成员。",
        "parameters": {"type": "object", "required": ["member"], "properties": {
            "member": _WHO,
            "name": {"type": "string", "description": "新姓名（改名时才填）"},
            "gender": {"type": "string", "enum": ["男", "女", ""]},
            "birth_date": _DATE,
            "age": {"type": "integer", "description": "只说了年龄时填"},
            "relation": {"type": "string", "description": "和用户的关系"},
            "height_cm": {"type": "number"}, "weight_kg": {"type": "number"}}}}},
    {"type": "function", "function": {
        "name": "edit_medication",
        "description": "用户要求修改已经记录的用药、停药或调整剂量时调用。op：修改（以前记错了，如“记错了”“应该是”）、"
                       "停药（填 end_date 和 stop_reason）、调整剂量（医生改了剂量，如“从今天起改成每天10mg”“加量”“减量”，"
                       "填新的 dose_per_day 和 dose_unit，从 start_date 那天起）。"
                       "只填要改的字段。调用后网页显示确认卡片，用户确认后才保存。不能删除用药记录。",
        "parameters": {"type": "object", "required": ["medication", "op"], "properties": {
            "member": _WHO,
            "medication": {"type": "string", "description": "要改的是哪种药（现在记录里的药名）"},
            "op": {"type": "string", "enum": list(MED_OPS)},
            "name": {"type": "string", "description": "新药名（改药名时才填）"},
            "dose_per_day": {"type": "number", "description": "每天的总量"},
            "dose_unit": {"type": "string"},
            "start_date": {"type": "string", "description": "修改：新的开始日期；调整剂量：新剂量从哪天开始"},
            "end_date": {"type": "string", "description": "停药日期 YYYY-MM-DD"},
            "stop_reason": {"type": "string", "description": "停药原因"}}}}},
    {"type": "function", "function": {
        "name": "edit_health_event",
        "description": "用户要求修改已经记录的事件（手术、生病、饮食或运动改变等）时调用。只填要改的字段。"
                       "调用后网页显示确认卡片，用户确认后才保存。不能删除事件。",
        "parameters": {"type": "object", "required": ["event"], "properties": {
            "member": _WHO,
            "event": {"type": "string", "description": "要改的是哪件事（现在记录里的名称）"},
            "title": {"type": "string", "description": "新名称"},
            "kind": {"type": "string", "enum": list(meds.EVENT_KINDS.values())},
            "date": _DATE, "note": {"type": "string"}}}}},
    {"type": "function", "function": {
        "name": "add_feedback",
        "description": "用户要求给网站提意见、反馈时调用（意见反馈只有网站作者能看到）。调用后网页显示确认卡片，用户确认后才提交。",
        "parameters": {"type": "object", "properties": {
            "favorites": {"type": "array", "items": {"type": "string", "enum": list(fsvc.FEATURES.values())},
                          "description": "最喜欢的功能"},
            "improvements": {"type": "array", "items": {"type": "string", "enum": [*fsvc.FEATURES.values(), "其他"]},
                             "description": "需要改进的功能"},
            "message": {"type": "string", "description": "用户想说的话（照用户的意思写）"}}}}},
]
EDIT_TOOL_TYPES = {"edit_family_member": "edit_member", "edit_medication": "edit_med",
                   "edit_health_event": "edit_event", "add_feedback": "feedback"}
EDIT_TYPES = {"edit_member": "修改家庭成员", "edit_med": "修改用药", "edit_event": "修改其他事件", "feedback": "提交意见反馈"}


@dataclass(frozen=True)
class MemberRec:
    id: int
    name: str
    gender: str = ""            # male / female
    birth_date: str = ""        # YYYY-MM-DD
    relation: str = ""
    height: str = ""
    weight: str = ""


@dataclass(frozen=True)
class MedRec:
    id: int
    member_id: int
    name: str
    dose: str = ""
    dose_unit: str = ""
    start: str = ""
    end: str = ""
    stop_reason: str = ""


@dataclass(frozen=True)
class EventRec:
    id: int
    member_id: int
    title: str
    kind: str = "other"
    date: str = ""
    note: str = ""


@dataclass
class Records:
    """账户里现有的记录（路由从数据库读出）：改哪一条、改前是什么，都从这里找。"""
    members: list[MemberRec] = field(default_factory=list)
    meds: list[MedRec] = field(default_factory=list)
    events: list[EventRec] = field(default_factory=list)
    holder: str = "你"   # 账户主人：卡片里写明“与XX的关系”


def _s(v: Any, limit: int = 64) -> str:
    if v is None or isinstance(v, (dict, list)):
        return ""
    return re.sub(r"\s+", " ", str(v)).strip()[:limit]


def _num(v: Any) -> str:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return ""
    return f"{f:g}" if f > 0 else ""


def _date(v: Any) -> str:
    d = meds.parse_date(_s(v, 10))
    return d.isoformat() if d else ""


def _day(text: str, today: date) -> str:
    d = meds.parse_date(text)
    if d is None:
        return "未填"
    return f"{d.month}月{d.day}日" if d.year == today.year else f"{d.year}年{d.month}月{d.day}日"


def _match_member(hint: str, records: Records) -> Optional[int]:
    from app.services.assistant_actions import MemberInfo, match_member

    infos = [MemberInfo(m.id, m.name, m.gender or None, m.relation or None) for m in records.members]
    return match_member(hint, infos)


def _member_name(records: Records, member_id: Optional[int]) -> str:
    return next((m.name for m in records.members if m.id == member_id), "")


def _norm(s: str) -> str:
    return re.sub(r"[\s（）()·,，]", "", s or "").lower()


def _find(rows: list, key: str, hint: str) -> list:
    """按名称找记录：完全相同优先，否则互相包含（“阑尾切除” ↔ “阑尾切除手术”）。"""
    h = _norm(hint)
    if not h:
        return []
    same = [r for r in rows if _norm(getattr(r, key)) == h]
    return same or [r for r in rows if h in _norm(getattr(r, key)) or _norm(getattr(r, key)) in h]


def _pick_med(found: list[MedRec]) -> Optional[MedRec]:
    if len(found) == 1:
        return found[0]
    ongoing = [m for m in found if not m.end]
    return ongoing[0] if len(ongoing) == 1 else None


# —— 生成卡片 ——

def _base(kind: str, args: dict, records: Records) -> dict:
    return {"type": kind, "status": "draft", "args": args, "done": [],
            "members": [{"id": m.id, "name": m.name} for m in records.members]}


def _member_changes(args: dict, today: date) -> dict:
    ch = {}
    if _s(args.get("name")):
        ch["name"] = _s(args.get("name"))
    g = GENDER_IN.get(_s(args.get("gender")))
    if g:
        ch["gender"] = g
    bd = _date(args.get("birth_date"))
    age = args.get("age")
    if bd:
        ch["birth_date"] = bd
    elif isinstance(age, (int, float)) and 0 <= age <= 120:
        ch["birth_date"], ch["est_age"] = date(today.year - int(age), 1, 1).isoformat(), str(int(age))
    if _s(args.get("relation"), 32):
        ch["relation"] = _s(args.get("relation"), 32)
    for key, src in (("height", "height_cm"), ("weight", "weight_kg")):
        if _num(args.get(src)):
            ch[key] = _num(args.get(src))
    return ch


_MEMBER_LABELS = (("name", "姓名", ""), ("gender", "性别", ""), ("birth_date", "出生日期", ""),
                  ("relation", "关系", ""), ("height", "身高", " cm"), ("weight", "体重", " kg"))


def _member_card(args: dict, records: Records, today: date) -> dict:
    a = _base("edit_member", args, records)
    a["member_id"] = a["target_id"] = _match_member(_s(args.get("member")), records)
    target = next((m for m in records.members if m.id == a["target_id"]), None)
    ch = _member_changes(args, today)
    if target:   # 和现在一样的字段不算修改
        ch = {k: v for k, v in ch.items() if k == "est_age" or getattr(target, k, None) != v}
        if set(ch) == {"est_age"}:
            ch = {}
    a["changes"] = ch
    lines = []
    for key, label, unit in _MEMBER_LABELS:
        if key == "relation":
            label = f"与{records.holder or '你'}的关系"
        if key in ch and target:
            show = (lambda v: GENDER_CN.get(v, v or "未填")) if key == "gender" else (
                (lambda v: _day(v, today)) if key == "birth_date" else (lambda v: (v + unit) if v else "未填"))
            after = show(ch[key]) + (f"（按 {ch['est_age']} 岁估算）" if key == "birth_date" and ch.get("est_age") else "")
            lines.append(f"{label} {show(getattr(target, key))} → {after}")
    rel = "" if not (target and target.relation) else (
        "（本人）" if target.relation in ("本人", "自己") else f"（{records.holder or '你'}的{target.relation}）")
    a["text"] = {"intro": f"好的，修改 {target.name}{rel}：" if target else "好的，修改家庭成员：", "lines": lines, "note": ""}
    a["ask"] = (["是哪位家人？"] if not target else []) + (["要改成什么呢？"] if target and not ch else [])
    a["ready"], a["ok"] = bool(target and ch), "确认修改"
    return a


def _med_card(args: dict, records: Records, today: date) -> dict:
    a = _base("edit_med", args, records)
    op = MED_OPS.get(_s(args.get("op")), "edit")
    member_id = _match_member(_s(args.get("member")), records)
    pool = [m for m in records.meds if member_id is None or m.member_id == member_id]
    hint = _s(args.get("medication")) or _s(args.get("name"))
    found = _find(pool, "name", hint)
    target = _pick_med(found)
    a.update(op=op, target_id=target.id if target else None, member_id=target.member_id if target else member_id)
    who = _member_name(records, a["member_id"])
    ch: dict = {}
    if op == "edit":
        for key, val in (("name", _s(args.get("name"), 40)), ("dose", _num(args.get("dose_per_day"))),
                         ("dose_unit", _s(args.get("dose_unit"), 16)), ("start", _date(args.get("start_date"))),
                         ("end", _date(args.get("end_date")))):
            if val and (not target or getattr(target, key) != val):
                ch[key] = val
        if target and target.name == ch.get("name"):
            ch.pop("name")
    elif op == "stop":
        ch = {"end": _date(args.get("end_date")), "stop_reason": _s(args.get("stop_reason"), 64)}
    else:
        ch = {"dose": _num(args.get("dose_per_day")),
              "dose_unit": _s(args.get("dose_unit"), 16) or (target.dose_unit if target else "") or "mg",
              "start": _date(args.get("start_date")) or today.isoformat()}
    a["changes"] = ch
    name = target.name if target else hint
    lines, ask, note = [], [], ""
    if target:
        dose_now = f"每天 {target.dose} {target.dose_unit}".strip() if target.dose else "剂量未填"
        if op == "edit":
            labels = {"name": "药名", "dose": "每天的量", "dose_unit": "单位", "start": "开始日期", "end": "停药日期"}
            for key, label in labels.items():
                if key in ch:
                    before, after = getattr(target, key), ch[key]
                    if key in ("start", "end"):
                        before, after = _day(before, today), _day(after, today)
                    elif key == "dose":
                        before = f"{before} {target.dose_unit}".strip() if before else ""
                        after = f"{after} {ch.get('dose_unit') or target.dose_unit}".strip()
                    elif key == "dose_unit" and "dose" in ch:
                        continue
                    lines.append(f"{label} {before or '未填'} → {after}")
            if not ch:
                ask.append("要改成什么呢？")
            intro = f"好的，修改{who}的用药“{name}”："
        elif op == "stop":
            intro = f"好的，{who}的“{name}”停药："
            if target.end:
                ask.append(f"这条记录已经在 {_day(target.end, today)} 停药了，要改停药日期吗？")
            if ch["end"]:
                lines.append(f"停药日期：{_day(ch['end'], today)}")
            else:
                ask.append("是哪天停的？")
            if ch["stop_reason"]:
                lines.append(f"原因：{ch['stop_reason']}")
        else:
            intro = f"好的，调整{who}的“{name}”剂量："
            if ch["dose"]:
                lines.append(f"{dose_now} → 每天 {ch['dose']} {ch['dose_unit']}")
            else:
                ask.append("新的剂量是每天多少？")
            lines.append(f"从 {_day(ch['start'], today)} 起（之前的记录在前一天结束）")
        dated = any(ch.get(k) for k in ("start", "end")) and (op != "adjust" or _date(args.get("start_date")))
        note = "日期是按你说的推算的，不对请告诉我。" if dated else ""
    else:
        intro = "好的，修改用药："
        if len(found) > 1:
            opts = "、".join(f"{_day(m.start, today)}开始的（{'还在用' if not m.end else '已停用'}）" for m in found[:4])
            ask.append(f"有 {len(found)} 条“{hint}”的记录：{opts}，是哪一条？")
        else:
            ask.append(f"没有找到{who or ''}“{hint}”的用药记录，药名或家人对吗？" if hint else "要改哪种药？")
    a["text"] = {"intro": intro, "lines": lines, "note": note}
    a["ask"] = ask
    a["ready"] = bool(target) and not ask
    a["ok"] = {"edit": "确认修改", "stop": "确认停药", "adjust": "确认调整"}[op]
    return a


def _event_card(args: dict, records: Records, today: date) -> dict:
    a = _base("edit_event", args, records)
    member_id = _match_member(_s(args.get("member")), records)
    pool = [e for e in records.events if member_id is None or e.member_id == member_id]
    hint = _s(args.get("event")) or _s(args.get("title"))
    found = _find(pool, "title", hint)
    target = found[0] if len(found) == 1 else None
    a.update(target_id=target.id if target else None, member_id=target.member_id if target else member_id)
    ch = {}
    kind = {v: k for k, v in meds.EVENT_KINDS.items()}.get(_s(args.get("kind")), "")
    for key, val in (("title", _s(args.get("title"), 40)), ("kind", kind), ("date", _date(args.get("date"))),
                     ("note", _s(args.get("note"), 200))):
        if val and (not target or getattr(target, key) != val):
            ch[key] = val
    a["changes"] = ch
    lines, ask = [], []
    if target:
        labels = {"title": "名称", "kind": "类型", "date": "日期", "note": "备注"}
        for key, label in labels.items():
            if key in ch:
                before, after = getattr(target, key), ch[key]
                if key == "date":
                    before, after = _day(before, today), _day(after, today)
                if key == "kind":
                    before, after = meds.EVENT_KINDS.get(before, before), meds.EVENT_KINDS.get(after, after)
                lines.append(f"{label} {before or '未填'} → {after}")
        if not ch:
            ask.append("要改成什么呢？")
    elif len(found) > 1:
        ask.append(f"有 {len(found)} 件“{hint}”：" + "、".join(f"{_day(e.date, today)}的" for e in found[:4]) + "，是哪一件？")
    else:
        ask.append(f"没有找到“{hint}”这件事的记录，名称或家人对吗？" if hint else "要改哪件事？")
    a["text"] = {"intro": f"好的，修改“{target.title}”：" if target else "好的，修改事件：", "lines": lines,
                 "note": "日期是按你说的推算的，不对请告诉我。" if "date" in ch else ""}
    a["ask"], a["ready"], a["ok"] = ask, bool(target and ch), "确认修改"
    return a


def _features(values: Any, allowed: dict) -> list[str]:
    out = []
    for v in values if isinstance(values, list) else []:
        t = _s(v, 20)
        code = allowed.get(t) or next((c for label, c in allowed.items() if t and (t in label or label in t)), None)
        if code and code not in out:
            out.append(code)
    return out


def _feedback_card(args: dict, records: Records) -> dict:
    a = _base("feedback", args, records)
    fav = _features(args.get("favorites"), {v: k for k, v in fsvc.FEATURES.items()})
    imp = _features(args.get("improvements"), FEATURE_IN)
    msg = _s(args.get("message"), fsvc.MAX_MESSAGE)
    a["changes"] = {"favorites": fav, "improvements": imp, "message": msg}
    a["member_id"] = a["target_id"] = None
    lines = ([f"最喜欢：{'、'.join(fsvc.labels(fav))}"] if fav else []) + \
            ([f"需要改进：{'、'.join(fsvc.labels(imp))}"] if imp else []) + ([f"留言：{msg}"] if msg else [])
    a["text"] = {"intro": "好的，帮你提交意见反馈：", "lines": lines, "note": "意见反馈只有网站作者能看到。"}
    a["ask"] = [] if lines else ["想反馈什么呢？"]
    a["ready"], a["ok"] = bool(lines), "确认提交"
    return a


def build_edit(kind: str, args: dict, records: Records, today: date) -> Optional[dict]:
    if kind == "edit_member":
        a = _member_card(args, records, today)
    elif kind == "edit_med":
        a = _med_card(args, records, today)
    elif kind == "edit_event":
        a = _event_card(args, records, today)
    elif kind == "feedback":
        a = _feedback_card(args, records)
    else:
        return None
    # 通用字段：items 用来判断“更新后和原来一样”（assistant_actions.same_card）
    a["items"] = [{"_target": a.get("target_id"), "_op": a.get("op", ""), **a["changes"]}]
    return a


def summary_text(action: dict) -> str:
    t = action.get("text") or {}
    lines = "；".join(t.get("lines") or []) or "（还没有内容）"
    return f"{EDIT_TYPES.get(action.get('type'), '操作')}：{t.get('intro', '').removeprefix('好的，')}{lines}"


# —— 确认时：合并“改前（数据库）+ 改成（卡片）”，交给网页表单相同的校验 ——

def merged_member(target: MemberRec, ch: dict) -> dict:
    return {k: ch.get(k, getattr(target, k)) for k in ("name", "gender", "birth_date", "relation", "height", "weight")}


def merged_med(target: MedRec, ch: dict) -> dict:
    return {k: ch.get(k, getattr(target, k)) for k in ("name", "dose", "dose_unit", "start", "end", "stop_reason")}


def merged_event(target: EventRec, ch: dict) -> dict:
    return {k: ch.get(k, getattr(target, k)) for k in ("title", "kind", "date", "note")}


# —— 补救 2 的识别：要求修改 / 反馈 ——
_EDIT_VERB = re.compile(r"改成|改为|改一下|修改|更正|写错|记错|改下|停了|停药|不吃了|不用了|调整|加量|减量|换成|更新")
_EDIT_WORDS = (("edit_med", re.compile(r"药|剂量|mg|毫克|片|停了|不吃了|不用了|加量|减量")),   # 停了：药名里常没有“药”字
               ("edit_event", re.compile(r"手术|开刀|切除|生病|住院|骨折|事件|饮食|运动|日期")),
               ("edit_member", re.compile(r"家人|成员|身高|体重|生日|出生|姓名|名字|性别|关系|爸|妈|儿子|女儿")))
_FEEDBACK = re.compile(r"反馈|提意见|提个意见|提建议|提个建议|给作者|告诉作者|给网站提")


def detect_edit(text: str) -> Optional[str]:
    t = text or ""
    if _FEEDBACK.search(t):
        return "feedback"
    if not _EDIT_VERB.search(t):
        return None
    return next((kind for kind, words in _EDIT_WORDS if words.search(t)), None)
