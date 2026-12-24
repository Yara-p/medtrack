"""健康助手代用户操作（纯函数）：模型调用工具 → 这里生成“待确认卡片” → 用户点“确认”后才写入数据库。

新增三种：添加家庭成员、记录用药、记录其他事件（手术、生病、饮食改变……）；
修改家庭成员 / 用药（含停药、调整剂量）/ 事件，以及提交意见反馈在 assistant_edits.py。不能删除，不能碰检查单。
- 模型只负责从对话里把用户说过的信息填进工具参数；没说的留空，不让它猜。
- 卡片上缺什么、还能补充什么，由代码按网站的表单字段生成（不让模型编问题）。
- 写入前用和网页表单完全相同的校验（accounts.parse_member_form / meds.parse_med_form / meds.parse_event_form）。
卡片（action）是一个可以存成 JSON 的 dict：
  {type: members|meds|events, status: draft|done|cancelled|replaced, items: [{字段: 字符串}],
   member_id, members: [{id, name}], ask: [追问], done: [{label, href}]}
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Any, Optional

from app.services import assistant_edits as edits
from app.services import meds
from app.services.accounts import RELATION_SUGGESTIONS, parse_member_form

TYPES = {"members": "添加家庭成员", "meds": "记录用药", "events": "记录其他事件"} | edits.EDIT_TYPES
MAX_ITEMS = 10
GENDER_IN = {"男": "male", "女": "female", "male": "male", "female": "female", "m": "male", "f": "female"}
GENDER_CN = {"male": "男", "female": "女"}
EVENT_KIND_IN = {v: k for k, v in meds.EVENT_KINDS.items()} | {k: k for k in meds.EVENT_KINDS}
# 用户常用的称呼 → 家庭成员表里“关系”可能写的词
RELATION_WORDS = {"爸爸": ("父亲", "爸爸"), "父亲": ("父亲", "爸爸"), "妈妈": ("母亲", "妈妈"), "母亲": ("母亲", "妈妈"),
                  "我": ("本人", "自己"), "自己": ("本人", "自己"), "本人": ("本人", "自己"),
                  "老公": ("丈夫", "老公"), "丈夫": ("丈夫", "老公"), "老婆": ("妻子", "老婆"), "妻子": ("妻子", "老婆"),
                  "儿子": ("儿子",), "女儿": ("女儿",)}
# 关系 → 性别（模型和用户常只说“我妈妈张丽”，性别从关系就能定）
RELATION_GENDER = {"父亲": "male", "儿子": "male", "丈夫": "male", "祖父": "male", "外祖父": "male", "兄弟": "male",
                   "母亲": "female", "女儿": "female", "妻子": "female", "祖母": "female", "外祖母": "female",
                   "姐妹": "female"}
# 用户原话里的称呼 → 写进“关系”的词（相对账户主人）
RELATION_FROM_TEXT = {"爸爸": "父亲", "老爸": "父亲", "父亲": "父亲", "妈妈": "母亲", "老妈": "母亲",
                      "母亲": "母亲", "儿子": "儿子", "女儿": "女儿", "老公": "丈夫", "丈夫": "丈夫",
                      "老婆": "妻子", "妻子": "妻子", "爷爷": "祖父", "奶奶": "祖母", "外公": "外祖父",
                      "姥爷": "外祖父", "外婆": "外祖母", "姥姥": "外祖母", "哥哥": "兄弟", "弟弟": "兄弟",
                      "姐姐": "姐妹", "妹妹": "姐妹", "爸": "父亲", "妈": "母亲"}
RELATION_CHOICES = RELATION_SUGGESTIONS + ["丈夫", "妻子"]
# 原话里能认出的所有关系词：口语称呼 + 标准关系词本身（姐妹、兄弟、配偶…）
REL_WORDS = {r: r for r in RELATION_CHOICES if r != "本人"} | RELATION_FROM_TEXT

_DATE_PROP = {"type": "string", "description": "日期，格式 YYYY-MM-DD；用户没说就留空"}
TOOLS = [
    {"type": "function", "function": {
        "name": "add_family_members",
        "description": "用户要求添加家庭成员时调用。只填用户说过的信息，没说的留空。调用后网页会显示确认卡片，用户确认后才保存。",
        "parameters": {"type": "object", "required": ["members"], "properties": {"members": {
            "type": "array", "items": {"type": "object", "required": ["name"], "properties": {
                "name": {"type": "string", "description": "姓名"},
                "gender": {"type": "string", "enum": ["男", "女", ""], "description": "性别；用户没说就留空"},
                "birth_date": _DATE_PROP,
                "age": {"type": "integer", "description": "年龄（岁）；用户只说了年龄、没说出生日期时填"},
                "relation": {"type": "string", "description": "和用户的关系，如 父亲、母亲、儿子"},
                "height_cm": {"type": "number", "description": "身高（厘米）"},
                "weight_kg": {"type": "number", "description": "体重（公斤）"}}}}}}}},
    {"type": "function", "function": {
        "name": "add_medications",
        "description": "用户要求记录某位家人的用药时调用。只填用户说过的信息。调用后网页会显示确认卡片，用户确认后才保存。",
        "parameters": {"type": "object", "required": ["medications"], "properties": {
            "member": {"type": "string", "description": "哪位家庭成员（姓名或称呼，如 爸爸）"},
            "medications": {"type": "array", "items": {"type": "object", "required": ["name"], "properties": {
                "name": {"type": "string", "description": "药名"},
                "dose_per_day": {"type": "number", "description": "每天的总量（数字）"},
                "dose_unit": {"type": "string", "description": "剂量单位，如 mg、片"},
                "start_date": _DATE_PROP,
                "end_date": {"type": "string", "description": "停药日期 YYYY-MM-DD；还在用就留空"}}}}}}}},
    {"type": "function", "function": {
        "name": "add_health_events",
        "description": "用户要求记录手术、生病、饮食或运动改变等事件时调用。调用后网页会显示确认卡片，用户确认后才保存。",
        "parameters": {"type": "object", "required": ["events"], "properties": {
            "member": {"type": "string", "description": "哪位家庭成员（姓名或称呼）"},
            "events": {"type": "array", "items": {"type": "object", "required": ["title"], "properties": {
                "title": {"type": "string", "description": "是什么事，如 阑尾切除、开始低盐饮食"},
                "kind": {"type": "string", "enum": list(meds.EVENT_KINDS.values())},
                "date": _DATE_PROP,
                "note": {"type": "string", "description": "备注"}}}}}}}},
]
TOOLS += edits.EDIT_TOOLS
TOOL_TYPES = {"add_family_members": "members", "add_medications": "meds", "add_health_events": "events"} | edits.EDIT_TOOL_TYPES

PROMPT_RULE = """8. 你可以帮用户操作网站：添加或修改家庭成员；记录用药、修改用药、停药、调整剂量；记录或修改手术/生病/饮食运动改变等事件；提交意见反馈。用户明确要求时调用对应的工具。只填用户说过的信息，没说的留空，不要猜；“上个月”“去年三月”这类日期按今天的日期换算成 YYYY-MM-DD。工具只会生成一张待确认的卡片，用户点“确认”后才保存，所以不要说“已经改好了”。用户补充信息后，重新调用工具，带上这件事的全部信息。用户没有要求操作时不要调用工具。回答里不要提“工具”“调用”这类词，也不要把卡片内容再用表格写一遍。
9. 你不能删除任何东西（家庭成员、用药、事件、对话），也不能上传、核对、修改或删除检查单和化验结果。用户要求这些时，告诉他需要自己在页面上操作：删除家庭成员在“家庭成员”页，删除用药或事件在“用药记录”页，检查单在“上传检查单”页。"""


@dataclass(frozen=True)
class MemberInfo:
    id: int
    name: str
    gender: Optional[str] = None     # male / female
    relation: Optional[str] = None


def members_prompt(members: list[MemberInfo], holder: str = "你") -> str:
    """附在系统提示后面：让模型知道“爸爸”是谁。只有姓名、性别、关系（关系都相对账户主人）。"""
    if not members:
        return "用户还没有添加家庭成员。"
    parts = []
    for m in members:
        extra = "，".join(x for x in (GENDER_CN.get(m.gender or ""), m.relation) if x)
        parts.append(f"{m.name}（{extra}）" if extra else m.name)
    who = "" if holder in ("", "你") else f"（账户主人是{holder}，关系都是相对{holder}说的）"
    return f"用户的家庭成员{who}：" + "、".join(parts) + "。"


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


def match_member(hint: str, members: list[MemberInfo]) -> Optional[int]:
    """模型给的姓名或称呼 → 唯一的家庭成员；只有一位成员且没说是谁时就是他。找不到或不唯一 → None（卡片上让用户选）。"""
    h = _s(hint)
    if not h:
        return members[0].id if len(members) == 1 else None
    same = [m for m in members if m.name == h]
    if len(same) == 1:
        return same[0].id
    words = RELATION_WORDS.get(h, (h,))
    rel = [m for m in members if (m.relation or "") in words]
    return rel[0].id if len(rel) == 1 else None


def _member_items(args: dict, today: date) -> list[dict]:
    out = []
    for a in (args.get("members") or [])[:MAX_ITEMS]:
        if not isinstance(a, dict):
            continue
        it = {"name": _s(a.get("name")), "gender": GENDER_IN.get(_s(a.get("gender")).lower(), ""),
              "birth_date": _date(a.get("birth_date")), "relation": _s(a.get("relation"), 32),
              "height": _num(a.get("height_cm")), "weight": _num(a.get("weight_kg"))}
        if not it["name"]:
            continue
        if not it["gender"] and it["relation"] in ("男", "女"):   # 模型偶尔把性别填进“关系”
            it["gender"], it["relation"] = GENDER_IN[it["relation"]], ""
        # 口语称呼换成关系词（妈妈 → 母亲、老公 → 丈夫），这样也能定性别
        it["relation"] = RELATION_FROM_TEXT.get(it["relation"].removeprefix("我的").removeprefix("我"), it["relation"]) \
            if it["relation"] not in ("我", "自己") else "本人"
        age = a.get("age")
        if not it["birth_date"] and isinstance(age, (int, float)) and 0 <= age <= 120:
            # 只说了年龄：按“今年 − 年龄”的 1 月 1 日估算出生日期，卡片上注明，可以改
            it["birth_date"] = date(today.year - int(age), 1, 1).isoformat()
            it["est_age"] = str(int(age))
        out.append(it)
    return out


_EVENT_GUESS = (("surgery", re.compile(r"手术|切除|开刀|置换|植入")), ("illness", re.compile(r"病|炎|发烧|感冒|住院|骨折")),
                ("diet", re.compile(r"饮食|吃素|戒糖|低盐|低脂|减肥餐")), ("exercise", re.compile(r"运动|跑步|健身|游泳|锻炼")))


def _med_items(args: dict) -> list[dict]:
    out = []
    for a in (args.get("medications") or [])[:MAX_ITEMS]:
        if isinstance(a, dict) and _s(a.get("name")):
            dose = _num(a.get("dose_per_day"))
            out.append({"name": _s(a.get("name"), 40), "dose": dose,
                        "dose_unit": _s(a.get("dose_unit"), 16) or ("mg" if dose else ""),
                        "start": _date(a.get("start_date")), "end": _date(a.get("end_date"))})
    return out


def _event_items(args: dict) -> list[dict]:
    out = []
    for a in (args.get("events") or [])[:MAX_ITEMS]:
        if isinstance(a, dict) and _s(a.get("title")):
            title = _s(a.get("title"), 40)
            kind = EVENT_KIND_IN.get(_s(a.get("kind"))) or next(
                (k for k, words in _EVENT_GUESS if words.search(title)), "other")
            out.append({"title": title, "kind": kind,
                        "date": _date(a.get("date")), "note": _s(a.get("note"), 200)})
    return out


def _age(it: dict) -> Optional[int]:
    if it.get("est_age"):
        return int(it["est_age"])
    return None


def questions(kind: str, items: list[dict], member_id: Optional[int], holder: str = "你") -> list[str]:
    """卡片里的追问，口语（2026-11-19 用户要求：只用对话反问，不出表格）：先问必须知道的，再问可以补充的。"""
    must, may = [], ""
    if kind == "members":
        for it in items:
            if not it["gender"]:
                age = _age(it)
                must.append(f"{it['name']}是男孩还是女孩？" if age is not None and age < 18 else f"{it['name']}是男是女？")
        missing = [label for key, label in (("height", "身高"), ("weight", "体重"), ("relation", f"和{holder or '你'}的关系"))
                   if any(not it.get(key) for it in items)]
        if missing:
            may = "另外，" + "、".join(missing) + "方便告诉我吗？不说也可以。"
        if any(it.get("est_age") for it in items):
            may += "生日如果知道也可以说一下，现在是按年龄估算的。"
    elif kind == "meds":
        if member_id is None:
            must.append("是哪位家人在用？")
        must += [f"{it['name']}是哪天开始用的？" for it in items if not it["start"]]
        no_dose = [it["name"] for it in items if not it["dose"]]
        if no_dose:
            may = f"{'、'.join(no_dose)}每天用多少？不说也可以。"
    else:
        if member_id is None:
            must.append("是哪位家人？")
        must += [f"“{it['title']}”是哪天？" for it in items if not it["date"]]
    out = []
    if must:
        out.append("还想问一下：" + "".join(must))
    if may:
        out.append(may)
    return out


def _day(text: str, today: date) -> str:
    d = meds.parse_date(text)
    if d is None:
        return ""
    return f"{d.month}月{d.day}日" if d.year == today.year else f"{d.year}年{d.month}月{d.day}日"


def relation_text(relation: str, holder: str = "你") -> str:
    """卡片里写明是谁的什么人：“林小明的母亲”；本人就写“本人”。"""
    r = (relation or "").strip()
    if not r or r in ("本人", "自己"):
        return r
    return f"{holder or '你'}的{r}"


def describe(kind: str, items: list[dict], member_id: Optional[int], members: list[dict], today: date,
             holder: str = "你") -> dict:
    """卡片上像对话一样的几句话：{intro, lines, note}（追问在 ask 里）。"""
    who = next((m["name"] for m in members if m["id"] == member_id), "")
    lines, dated = [], False
    for it in items:
        if kind == "members":
            age = _age(it)
            bits = [GENDER_CN.get(it.get("gender", ""), ""),
                    f"约 {age} 岁" if age is not None else _born_text(it, today),
                    relation_text(it.get("relation", ""), holder), it.get("height") and f"身高 {it['height']} cm", it.get("weight") and f"体重 {it['weight']} kg"]
            bits = [b for b in bits if b]
            lines.append(it["name"] + (f"（{'，'.join(bits)}）" if bits else ""))
        elif kind == "meds":
            bits = [f"每天 {it['dose']} {it.get('dose_unit', '')}".strip() if it.get("dose") else "",
                    f"{_day(it['start'], today)}开始" if it.get("start") else "",
                    f"{_day(it['end'], today)}停药" if it.get("end") else ""]
            dated = dated or bool(it.get("start") or it.get("end"))
            lines.append(it["name"] + "，" + "，".join(b for b in bits if b) if any(bits) else it["name"])
        else:
            bits = [meds.EVENT_KINDS.get(it.get("kind", ""), ""), _day(it["date"], today) if it.get("date") else ""]
            dated = dated or bool(it.get("date"))
            lines.append(it["title"] + (f"（{'，'.join(b for b in bits if b)}）" if any(bits) else ""))
    if kind == "members":
        intro = f"好的，我来添加 {len(items)} 位家人："
    elif kind == "meds":
        intro = f"好的，帮{who}记录用药：" if who else "好的，记录用药："
    else:
        intro = f"好的，帮{who}记一下：" if who else "好的，记一下："
    return {"intro": intro, "lines": lines, "note": "日期是按你说的推算的，不对请告诉我。" if dated else ""}


_MISSING = {"gender": "还没说是男是女", "member": "还没说是哪位家人", "start": "还没说哪天开始用",
            "date": "还没说是哪天", "name": "还没有名字", "title": "还没说是什么事"}
_LABEL = {"birth_date": "出生日期", "relation": "关系", "height": "身高", "weight": "体重", "dose": "用量",
          "end": "停药日期", "note": "备注"}


def error_text(kind: str, items: list[dict], errors: list[dict]) -> str:
    """确认时没通过校验 → 一句话（在卡片里显示），请用户在对话里补充或更正。"""
    parts = []
    for it, err in zip(items, errors):
        name = itemName(kind, it)
        for key, msg in err.items():
            if key in _MISSING and (not it.get(key) or key == "member"):
                parts.append(f"{name}{_MISSING[key]}" if key != "member" else _MISSING[key])
            else:
                parts.append(f"{name}的{_LABEL.get(key, '')}{'：' if key in _LABEL else ''}{msg}")
    return ("；".join(dict.fromkeys(parts)) + "。可以点卡片上的按钮选，也可以直接告诉我。") if parts else ""


def itemName(kind: str, it: dict) -> str:
    return (it.get("title") if kind == "events" else it.get("name")) or ""


def build_action(tool: str, args: Any, members: list[MemberInfo], today: date,
                 records: Optional[edits.Records] = None, holder: str = "你", said: str = "") -> Optional[dict]:
    """把模型的一次工具调用变成待确认卡片；没认出的工具或什么都没填 → None。
    records：账户现有的记录（修改类卡片要在里面找改哪一条）。holder：账户主人（“与XX的关系”）。
    said：用户的原话，代码从里面补模型漏掉的关系、剂量、是哪位家人（fill_from_text）。"""
    kind = TOOL_TYPES.get(tool)
    if kind is None or not isinstance(args, dict):
        return None
    if kind in edits.EDIT_TYPES:
        if records is None:
            records = edits.Records(members=[edits.MemberRec(m.id, m.name, m.gender or "", relation=m.relation or "")
                                             for m in members])
        return edits.build_edit(kind, args, records, today)
    member_id = None
    if kind == "members":
        items = _member_items(args, today)
    else:
        items = _med_items(args) if kind == "meds" else _event_items(args)
        member_id = match_member(_s(args.get("member")), members)
    if not items:
        return None
    if said:
        member_id = fill_from_text(kind, items, said, today, member_id, members)
    if kind == "members":
        for it in items:
            if not it["gender"] and it["relation"] in RELATION_GENDER:
                it["gender"] = RELATION_GENDER[it["relation"]]
    member_list = [{"id": m.id, "name": m.name} for m in members] if kind != "members" else []
    return refresh({"type": kind, "status": "draft", "items": items, "member_id": member_id, "members": member_list,
                    "holder": holder or "你", "done": []}, today)


def refresh(action: dict, today: date) -> dict:
    """按卡片现在的内容重写说明和追问（新建卡片、点卡片上的按钮改了字段之后）。"""
    kind, holder = action["type"], action.get("holder") or "你"
    action["text"] = describe(kind, action["items"], action.get("member_id"), action.get("members") or [], today, holder)
    action["ask"] = questions(kind, action["items"], action.get("member_id"), holder)
    return action


_DOSE_RE = re.compile(r"(?:每天|每日|一天|一日)(?:总共|共)?\s*(\d+(?:\.\d+)?)\s*(mg|毫克|g|克|μg|ug|微克|IU|U|mL|ml|毫升|片|粒|袋|滴)")
_UNIT_CN = {"毫克": "mg", "克": "g", "微克": "μg", "ug": "μg", "毫升": "mL", "ml": "mL"}


_BORN_RE = re.compile(r"(\d{4})\s*年(?:\s*(\d{1,2})\s*月)?(?:\s*(\d{1,2})\s*[日号])?\s*(?:出生|生)")


def _born_text(it: dict, today: date) -> str:
    d = meds.parse_date(it.get("birth_date", ""))
    if d is None:
        return ""
    if it.get("est_day") == "y":
        return f"{d.year}年出生"
    if it.get("est_day") == "ym":
        return f"{d.year}年{d.month}月出生"
    return f"{_day(it['birth_date'], today)}出生"


def only_said_members(action: Optional[dict], user_text: str, today: date) -> Optional[dict]:
    """添加家人卡片里只留用户说过名字的人（实测：模型把已有成员和账户主人当新家人加了进去，还编了个“未知”）。"""
    if not action or action.get("type") != "members":
        return action
    keep, fake = [], []
    for it in action["items"]:
        if not it.get("name") or it["name"] not in (user_text or ""):
            continue
        (fake if it["name"] in NOT_NAMES else keep).append(it)
    # 模型把“母亲”“我”当成了一个人名（实测：“周小梅。女” → “1972年5月一日，母亲，160cm…”出了两个人）：
    # 只有一个真名字时，把这个“人”的信息并到真名字上（只补空的），称呼当作关系
    if fake and len(keep) == 1:
        real = keep[0]
        for f in fake:
            for key in ("gender", "birth_date", "height", "weight", "est_age", "est_day"):
                if f.get(key) and not real.get(key):
                    real[key] = f[key]
            if f["name"] in ("男", "女") and not real.get("gender"):
                real["gender"] = GENDER_IN[f["name"]]
            if not real.get("relation"):
                real["relation"] = "本人" if f["name"] in ("我", "自己", "本人") else RELATION_FROM_TEXT.get(f["name"], f["name"]) \
                    if f["name"] not in ("男", "女") else ""
            if not real.get("gender") and real.get("relation") in RELATION_GENDER:
                real["gender"] = RELATION_GENDER[real["relation"]]
    action["items"] = keep
    return refresh(action, today) if action["items"] else None


# 不是人名的“名字”（模型偶尔把称呼、性别当成名字）
NOT_NAMES = set(RELATION_FROM_TEXT) | set(RELATION_CHOICES) | {"我", "自己", "本人", "男", "女", "家人", "成员"}


def mark_duplicates(action: Optional[dict], records: Optional[edits.Records]) -> Optional[dict]:
    """和数据库里已有的记录重复的不写入（2026-11-26 用户要求）：家人同名（不论性别）、同一位家人同名同开始日期的药、
    同名同日期的事件。卡片上写明重复了，隐藏“确认提交”，请用户在对话里改。"""
    if not action or records is None or action.get("type") not in ("members", "meds", "events"):
        return action
    dups = duplicate_lines(action, records)
    action["dups"] = dups
    action["ready"] = not dups
    action.pop("dup", None)
    if dups and action["type"] == "members":
        # 重名的家人（用户要求）：不再列“好的，我来添加…”，直接说重复了，问要不要编辑这位家人（编辑 / 取消）
        names = [it["name"] for it in action.get("items") or [] if any(m.name == it.get("name") for m in records.members)]
        action["dup"] = names
        action["text"] = {"intro": "家庭成员里已经有" + "、".join(f"“{n}”" for n in names) + "了，不能重复添加。",
                          "lines": [], "note": ""}
        if len(names) == 1:
            action["ask"] = [f"要编辑{names[0]}的信息吗？"]
            action["ready"], action["ok"] = True, "编辑"
        else:
            action["ask"] = ["请换一个名字（比如加上称呼），或者到“家庭成员”页编辑。"]
        return action
    if dups:
        action["ask"] = [d + "，不能重复添加。请换一个名字（比如加上称呼），或告诉我要改哪一项。"
                         if action["type"] == "members" else d + "，不用再记一次。如果不一样，请告诉我要改哪一项。"
                         for d in dups] + [a for a in action.get("ask") or [] if not a.startswith("还想问")]
    return action


_TARGET_KEYS = {"edit_member": ("member",), "edit_med": ("member", "medication"), "edit_event": ("member", "event")}


def keep_target(draft: dict, out: Any, said: list[str], records: edits.Records) -> Any:
    """修改卡片已经找到要改的记录：补充信息时不让模型换对象（2026-11-26 实测：周小梅的修改卡片上说“改成姐妹”，
    模型把要改的人换成了郑明远，用户点了确认，改错了人）。只有用户这次明确说了另一位家人的名字才换。
    修改家人时，原话里的称呼（姐妹、母亲…）也由代码补进“关系”。"""
    kind = draft.get("type")
    if kind not in _TARGET_KEYS or not draft.get("target_id") or not isinstance(out, dict):
        return out
    text = "\n".join(said)
    dargs = draft.get("args") or {}
    target_member = dargs.get("member")
    if kind == "edit_member":
        t = next((m for m in records.members if m.id == draft["target_id"]), None)
        target_member = t.name if t else target_member
    others = [m.name for m in records.members if m.name and m.name != target_member and m.name in text]
    if others:
        return out
    out = dict(out)
    for key in _TARGET_KEYS[kind]:
        value = target_member if key == "member" else dargs.get(key)
        if value:
            out[key] = value
    if kind == "edit_member" and not out.get("relation"):
        found = {REL_WORDS[w] for w in REL_WORDS if w in text}
        if re.search(r"改成?(?:我)?(?:自己|本人)", text):
            found.add("本人")
        if len(found) == 1:
            out["relation"] = found.pop()
    return out


def dup_to_edit(action: dict, records: edits.Records, today: date) -> Optional[dict]:
    """重名卡片上点“编辑”（或在对话里说“要/好的”）：变成修改这位家人的卡片，用户这次说的信息作为要改的内容
    （和现在一样的字段不算修改；什么都没说 → 卡片问“要改成什么呢？”）。"""
    names = action.get("dup") or []
    it = next((x for x in action.get("items") or [] if names and x.get("name") == names[0]), None)
    if it is None:
        return None
    args: dict = {"member": it["name"]}
    if it.get("gender"):
        args["gender"] = GENDER_CN.get(it["gender"], "")
    if it.get("est_age"):
        args["age"] = int(it["est_age"])
    elif it.get("birth_date"):
        args["birth_date"] = it["birth_date"]
    for key, src in (("relation", "relation"), ("height_cm", "height"), ("weight_kg", "weight")):
        if it.get(src):
            args[key] = it[src] if key == "relation" else _num_or_none(it[src])
    return edits.build_edit("edit_member", args, records, today)


def duplicate_lines(action: dict, records: edits.Records) -> list[str]:
    kind, mid = action["type"], action.get("member_id")
    out = []
    for it in action.get("items") or []:
        if kind == "members":
            if any(m.name == it.get("name") for m in records.members):
                out.append(f"家庭成员里已经有“{it['name']}”了")
        elif kind == "meds":
            if mid is not None and any(x.member_id == mid and x.name == it.get("name") and x.start == it.get("start")
                                       for x in records.meds):
                out.append(f"“{it['name']}”这一天开始的用药已经记过了")
        elif mid is not None and any(e.member_id == mid and e.title == it.get("title") and e.date == it.get("date")
                                     for e in records.events):
            out.append(f"“{it['title']}”这一天已经记过了")
    return out


_CN_DIGIT = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_DATE_ANY = re.compile(r"((?:19|20)\d{2})\s*[年/.\-]\s*(\d{1,2}|[一二三四五六七八九十]{1,3})\s*(?:月|[/.\-])"
                       r"\s*(?:(\d{1,2}|[一二三四五六七八九十]{1,3})\s*[日号]?)?")
_HEIGHT_M = re.compile(r"身高\s*[:：是为]?\s*([12](?:\.\d{1,2})?)\s*(?:米|m)(?![a-z])", re.I)
_HEIGHT = re.compile(r"(?:身高\s*[:：是为]?\s*(\d{2,3}(?:\.\d)?))|(?:(\d{2,3}(?:\.\d)?)\s*(?:cm|厘米|公分))", re.I)
_WEIGHT = re.compile(r"(?:体重\s*[:：是为]?\s*(\d{1,3}(?:\.\d)?)\s*(斤)?)|(?:(\d{1,3}(?:\.\d)?)\s*(kg|公斤|千克|斤))", re.I)
_GENDER = re.compile(r"(?<![孙侄甥儿外])(男|女)(?![儿婿])")


def _cn_int(s: Optional[str]) -> Optional[int]:
    """“5” / “五” / “十一” / “二十一” → 整数；None / 认不出 → None。"""
    if not s:
        return None
    if s.isdigit():
        return int(s)
    if "十" in s:
        a, _, b = s.partition("十")
        return (_CN_DIGIT.get(a, 1) if a else 1) * 10 + (_CN_DIGIT.get(b, 0) if b else 0)
    return _CN_DIGIT.get(s)


def fill_single_member(it: dict, text: str, today: date) -> None:
    """只添加一位家人时，用户分几句补充的信息（“1972年5月一日，母亲，160cm, 55kg”）直接由代码解析补上：
    模型在用户没重复名字时常把它当成另一个人或干脆漏掉（实测 3 次里 2 次）。只补空着的字段。"""
    t = text or ""
    if not it.get("birth_date") or it.get("est_age"):
        m = _DATE_ANY.search(t)
        if m:
            y, mo, d = int(m.group(1)), _cn_int(m.group(2)), _cn_int(m.group(3)) or 1
            try:
                born = date(y, mo or 0, d)
            except ValueError:
                born = None
            if born and born <= today:
                it["birth_date"] = born.isoformat()
                it.pop("est_age", None)
                if m.group(3):
                    it.pop("est_day", None)
                else:
                    it["est_day"] = "ym"
    if not it.get("height"):
        m = _HEIGHT_M.search(t)
        if m:
            it["height"] = f"{float(m.group(1)) * 100:g}"
        else:
            m = _HEIGHT.search(t)
            if m:
                it["height"] = f"{float(m.group(1) or m.group(2)):g}"
    if not it.get("weight"):
        m = _WEIGHT.search(t)
        if m:
            v, jin = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4) == "斤")
            w = float(v) / (2 if jin else 1)
            if w > 0:
                it["weight"] = f"{w:g}"
    if not it.get("relation"):
        found = {REL_WORDS[w] for w in REL_WORDS if w in t}
        if re.search(r"我(?:自己|本人)|是我本人|^本人", t):
            found.add("本人")
        if len(found) == 1:
            it["relation"] = found.pop()
    if not it.get("gender"):
        genders = {GENDER_IN[g] for g in _GENDER.findall(t)}
        if len(genders) == 1:
            it["gender"] = genders.pop()
        elif it.get("relation") in RELATION_GENDER:
            it["gender"] = RELATION_GENDER[it["relation"]]


def fill_from_text(kind: str, items: list[dict], text: str, today: date, member_id: Optional[int],
                   members: list[MemberInfo]) -> Optional[int]:
    """模型常漏掉原话里明明说了的信息（实测：“我妈妈张丽”没填关系，“每天5mg”丢了，“我爸”没对上成员）。
    只补空着的字段，不改模型填了的；返回（可能补上的）家人 id。"""
    t = text or ""
    if kind == "members":
        words = sorted(RELATION_FROM_TEXT, key=len, reverse=True)
        for it in items:
            if it["relation"] or not it["name"]:
                continue
            n = re.escape(it["name"])
            for w in words:   # “我妈妈张丽”“妈妈：张丽” 或 “张丽是我妈妈”“张丽（我妈）”
                if re.search(w + r"\s*[：:，,]?\s*" + n, t) or re.search(n + r"[^。；;\n]{0,12}?(?:是)?我的?" + w, t) \
                        or re.search(n + r"\s*[（(，,]?\s*是" + w, t):
                    it["relation"] = RELATION_FROM_TEXT[w]
                    break
            if not it["relation"] and (re.search(r"我(?:自己|本人)?(?:叫|是)\s*" + n, t)
                                       or re.search(n + r"\s*[（(，,]?\s*是我(?:自己|本人)", t)):
                it["relation"] = "本人"
        for it in items:   # “1965年3月出生”：模型常丢掉只有年月的生日，或换成“约 61 岁”（实测）
            if (it["birth_date"] and not it.get("est_age")) or not it["name"]:
                continue
            seg = t if len(items) == 1 else (t[t.find(it["name"]):][:30] if it["name"] in t else "")
            m = _BORN_RE.search(seg)
            if m:
                y, mo, d = int(m.group(1)), int(m.group(2) or 1), int(m.group(3) or 1)
                try:
                    born = date(y, mo, d)
                except ValueError:
                    continue
                if 1900 <= y and born <= today:
                    it["birth_date"] = born.isoformat()
                    it.pop("est_age", None)
                    if not m.group(3):
                        it["est_day"] = "y" if not m.group(2) else "ym"   # 只说了年（月）：卡片上不写出“1日”
        if len(items) == 1 and items[0].get("name"):
            name = items[0]["name"]
            fill_single_member(items[0], t.replace(name, " "), today)   # 名字里的字不算（“李女”的“女”）
        return member_id
    if kind == "meds":
        m = _DOSE_RE.search(t)
        if m and len(items) == 1 and not items[0]["dose"]:
            items[0]["dose"] = f"{float(m.group(1)):g}"
            items[0]["dose_unit"] = _UNIT_CN.get(m.group(2), m.group(2))
        for it in items:   # 开始 / 停药日期不能在将来（模型偶尔编一个）：留空，让卡片问
            for key in ("start", "end"):
                d = meds.parse_date(it.get(key, ""))
                if d and d > today:
                    it[key] = ""
    if member_id is None and members:
        found = {match_member(RELATION_FROM_TEXT[w], members) for w in RELATION_FROM_TEXT if w in t} - {None}
        found |= {m.id for m in members if m.name and m.name in t}
        if not found and re.search(r"我(?!们)", t):
            self_id = match_member("我", members)
            if self_id:
                found.add(self_id)
        if len(found) == 1:
            return found.pop()
    return member_id


# —— 卡片上的按钮 / 下拉 / 日期框（2026-11-26 用户要求：性别、出生日期、关系直接选，也可以在对话里说）——
SETTABLE = {"members": ("gender", "birth_date", "relation"), "meds": ("member", "start"), "events": ("member", "date")}


def set_field(action: dict, index: int, field: str, value: str, today: date) -> Optional[str]:
    """改卡片里一项的一个字段（不经过模型，立刻生效）；返回错误（给卡片显示）或 None。最后仍要点“确认”才保存。"""
    kind = action.get("type")
    if action.get("status") != "draft" or field not in SETTABLE.get(kind, ()):
        return "这张卡片不能这样改"
    v = _s(value, 40)
    if field == "member":
        ids = {m["id"] for m in action.get("members") or []}
        try:
            mid = int(v)
        except ValueError:
            mid = None
        if mid not in ids:
            return "请选择家庭成员"
        action["member_id"] = mid
        refresh(action, today)
        return None
    items = action.get("items") or []
    if not 0 <= index < len(items):
        return "没有这一项"
    it = items[index]
    if field == "gender":
        if v not in ("male", "female"):
            return "请选择性别"
        it["gender"] = v
    elif field == "relation":
        if len(v) > 32:
            return "关系描述过长"
        it["relation"] = v
        if v in RELATION_GENDER and not it.get("gender"):
            it["gender"] = RELATION_GENDER[v]
    else:   # 日期：birth_date / start / date
        d = meds.parse_date(v) if v else None
        if v and d is None:
            return "日期格式不对"
        if d and d > today:
            return "日期不能晚于今天"
        if d and d.year < 1900:
            return "请检查年份"
        it[field] = d.isoformat() if d else ""
        if field == "birth_date":
            it.pop("est_age", None)   # 填了真实生日，不再是“按年龄估算”
            it.pop("est_day", None)
    refresh(action, today)
    return None


# —— 卡片还在等确认时，对话里一句“确认 / 好的 / 取消”直接当作点按钮（用户 2026-11-26 选择）——
_CONFIRM_RE = re.compile(r"^(?:确认|确定|好的?|好啊|可以|对|对的|没问题|是的?|嗯+|ok|okay|保存|添加|记录|就这样|行|没错|同意|要的?|编辑|改吧|修改)"
                         r"(?:添加|保存|记录|提交|修改)?(?:吧|了|的|啊|呀|哈)?[!！。.~～]*$", re.I)
_CANCEL_RE = re.compile(r"^(?:取消|不用了?|算了|不要了?|先不(?:加|记|改)了?)(?:吧|了|啊)?[!！。.~～]*$")


def is_confirm(text: str) -> bool:
    return bool(_CONFIRM_RE.match(re.sub(r"\s+", "", text or "")))


def is_cancel(text: str) -> bool:
    return bool(_CANCEL_RE.match(re.sub(r"\s+", "", text or "")))


def _item_text(kind: str, it: dict) -> str:
    if kind == "members":
        bits = [GENDER_CN.get(it.get("gender", ""), "性别未填"),
                (f"约{it['est_age']}岁" if it.get("est_age") else (f"出生{it['birth_date']}" if it.get("birth_date") else "")),
                it.get("relation", ""), it.get("height") and f"{it['height']}cm", it.get("weight") and f"{it['weight']}kg"]
        return f"{it['name']}（{'，'.join(b for b in bits if b)}）"
    if kind == "meds":
        dose = f"每天{it['dose']}{it.get('dose_unit', '')}" if it.get("dose") else "剂量未填"
        return f"{it['name']}（{dose}，开始{it.get('start') or '未填'}{'，停药' + it['end'] if it.get('end') else ''}）"
    return f"{it['title']}（{meds.EVENT_KINDS.get(it.get('kind', ''), '其他')}，{it.get('date') or '日期未填'}）"


def summary(action: dict) -> str:
    """给模型看的卡片说明（放在这条回答后面），让它知道卡片现在的状态。"""
    kind = action.get("type", "")
    tool = tool_name(action)
    if kind in edits.EDIT_TYPES:
        items = edits.summary_text(action)
    else:
        items = "、".join(_item_text(kind, it) for it in action.get("items") or [])
    state = {"draft": f"已生成待确认卡片，等用户确认。用户补充或修改这些信息时，必须重新调用工具 {tool}，"
                      "带上全部信息（包括没有变的），不要只用文字回答",
             "done": "用户已确认，已保存", "cancelled": "用户取消了",
             "replaced": "已被后面的新卡片替代"}.get(action.get("status", ""), "")
    if kind in edits.EDIT_TYPES:
        return f"【{items}。{state}】"
    return f"【{TYPES.get(kind, '操作')}：{items}。{state}】"


def tool_name(action: dict) -> str:
    return next((t for t, k in TOOL_TYPES.items() if k == action.get("type")), "")


def _num_or_none(v: Any) -> Optional[float]:
    try:
        return float(v) if str(v).strip() else None
    except (TypeError, ValueError):
        return None


def tool_args(action: dict) -> dict:
    """卡片 → 当初的工具参数（对话历史里按 Ollama 的工具调用格式重放，模型才会在用户补充信息时再调用工具）。"""
    if isinstance(action.get("args"), dict):   # 修改 / 反馈卡片：原样重放模型给的参数
        return action["args"]
    kind, items = action.get("type"), action.get("items") or []
    member = next((m["name"] for m in action.get("members") or [] if m.get("id") == action.get("member_id")), "")
    if kind == "members":
        out = []
        for it in items:
            a = {"name": it.get("name", ""), "gender": GENDER_CN.get(it.get("gender", ""), "")}
            if it.get("est_age"):
                a["age"] = int(it["est_age"])
            elif it.get("birth_date"):
                a["birth_date"] = it["birth_date"]
            for key, src in (("relation", "relation"), ("height_cm", "height"), ("weight_kg", "weight")):
                v = _num_or_none(it.get(src)) if key != "relation" else it.get(src)
                if v:
                    a[key] = v
            out.append(a)
        return {"members": out}
    if kind == "meds":
        return {"member": member, "medications": [
            {k: v for k, v in (("name", it.get("name")), ("dose_per_day", _num_or_none(it.get("dose"))),
                               ("dose_unit", it.get("dose_unit") if it.get("dose") else ""),
                               ("start_date", it.get("start")), ("end_date", it.get("end"))) if v} for it in items]}
    return {"member": member, "events": [
        {k: v for k, v in (("title", it.get("title")), ("kind", meds.EVENT_KINDS.get(it.get("kind", ""), "")),
                           ("date", it.get("date")), ("note", it.get("note"))) if v} for it in items]}


def validate(kind: str, items: list[dict], member_id: Optional[int], today: date) -> tuple[list, list[dict]]:
    """用和网页表单相同的规则校验用户在卡片上确认的内容。返回 (解析结果, 每项的错误 {字段: 信息})。"""
    parsed, errors = [], []
    for it in items[:MAX_ITEMS]:
        it = {k: _s(v, 200) for k, v in (it or {}).items()}
        if kind == "members":
            form, err = parse_member_form(it.get("name", ""), it.get("gender", ""), it.get("birth_date", ""),
                                          it.get("relation", ""), today=today, height=it.get("height", ""),
                                          weight=it.get("weight", ""))
        elif kind == "meds":
            form, err = meds.parse_med_form(it.get("name", ""), it.get("dose", ""), it.get("dose_unit", ""),
                                            it.get("start", ""), it.get("end", ""), "", "", today)
        else:
            form, err = meds.parse_event_form(it.get("kind", ""), it.get("title", ""), it.get("date", ""),
                                              it.get("note", ""), today)
        parsed.append(form)
        errors.append(err)
    if kind == "members":   # 同一张卡片里同名（不管性别）
        seen = set()
        for form, err in zip(parsed, errors):
            key = form.name
            if key and key in seen:
                err["name"] = "卡片里有两个同名的成员"
            seen.add(key)
    elif member_id is None and items:
        errors[0]["member"] = "请选择家庭成员"
    return parsed, errors


def pending_draft(turns: list) -> tuple[Optional[dict], list[str]]:
    """对话里还在等确认的最近一张卡片，以及它之后用户说的话（asv.Turn 列表；失败的回答忽略）。"""
    for i in range(len(turns) - 1, -1, -1):
        t = turns[i]
        if t.role == "assistant" and not t.error and t.action:
            if t.action.get("status") != "draft":
                return None, []
            return t.action, [x.content for x in turns[i + 1:] if x.role == "user"]
    return None, []


def update_request(action: dict, user_texts: list[str], members_text: str, today: date) -> tuple[str, str, dict]:
    """补救：卡片还在等确认，用户补充了信息但模型只用文字回答、没有重新调用工具时，
    再用结构化输出让模型给出更新后的完整卡片。返回 (system, prompt, JSON Schema)。"""
    import json

    tool = tool_name(action)
    schema = next(t["function"]["parameters"] for t in TOOLS if t["function"]["name"] == tool)
    system = ("你负责根据用户的话更新一张待确认的卡片。只用用户明确说过的信息，没说的保持原样，不要猜。"
              "日期写成 YYYY-MM-DD。输出更新后的完整卡片。")
    prompt = (f"今天是 {today.isoformat()}。{members_text}\n\n当前卡片（{TYPES.get(action.get('type'), '')}）：\n"
              + json.dumps(tool_args(action), ensure_ascii=False)
              + "\n\n用户之后说：\n" + "\n".join(f"- {u}" for u in user_texts)
              + "\n\n如果用户的话和这张卡片无关，原样输出当前卡片。")
    return system, prompt, schema


_NUM_KEYS = ("height", "weight", "dose")
_DATE_KEYS = ("birth_date", "start", "end", "date")
_DATE_WORDS = re.compile(r"\d{4}|\d+\s*[年月号日岁/.-]|[零一二三四五六七八九十]+[岁月号日年]|昨|前天|今天|去年|前年|上个?月|上周|上星期|这个?月|本月|生日|出生")


def guard_update(new: Optional[dict], old: dict, said: list[str]) -> Optional[dict]:
    """补救 1 的结果再过一道代码检查（实测：用户只说“m2身高160，是我女儿”，模型给 m2 编了体重 45.5 kg）：
    和原卡片不同的数字必须在用户的话里出现过，改了的日期用户的话里要有日期样的词；否则改回原卡片的值。"""
    if not new or new.get("type") != old.get("type") or new["type"] not in ("members", "meds", "events"):
        return new
    text = "\n".join(said)
    numbers = {f"{float(x):g}" for x in re.findall(r"\d+(?:\.\d+)?", text)}
    olds = {itemName(old["type"], it): it for it in old.get("items") or []}
    for it in new.get("items") or []:
        before = olds.get(itemName(new["type"], it), {})
        for key in _NUM_KEYS:
            v = it.get(key)
            if v and v != before.get(key, "") and v not in numbers:
                it[key] = before.get(key, "")
                if key == "dose":
                    it["dose_unit"] = before.get("dose_unit", "")
        if before.get("est_day") and it.get("birth_date") == before.get("birth_date"):
            it["est_day"] = before["est_day"]
        for key in _DATE_KEYS:
            v = it.get(key)
            if v and v != before.get(key, "") and not _DATE_WORDS.search(text):
                it[key] = before.get(key, "")
                if key == "birth_date" and before.get("est_age"):
                    it["est_age"] = before["est_age"]
    return refresh(new, date.today()) if new.get("text") else new


def same_card(new: Optional[dict], old: dict) -> bool:
    """更新后的卡片和原来的一样（用户说的和卡片无关）→ 不再显示新卡片。"""
    return new is None or (new.get("items") == old.get("items") and new.get("member_id") == old.get("member_id"))


# —— 补救 2：用户明确要求操作（动词 + 对象），模型却只用文字回答、没有调用工具（qwen3.5:9b 实测约一半）——
_VERB = re.compile(r"添加|新增|新建|增加|加入|加进|再加|加一个|加个|加两|加三|加上|添上|录入|登记|记录|记一下|记下|帮我记|记上")
_KIND_WORDS = (("members", re.compile(r"家庭成员|家人|成员")),
               ("meds", re.compile(r"用药|服药|吃药|药")),
               ("events", re.compile(r"手术|开刀|生病|住院|发烧|感冒|饮食|运动|事件")))


def detect_kind(text: str) -> Optional[str]:
    """用户这句话是不是要求添加成员 / 记用药 / 记事件；不是 → None（宁可漏，也不乱弹卡片）。"""
    t = text or ""
    edit = edits.detect_edit(t)   # 修改 / 停药 / 反馈 先认
    if edit:
        return edit
    if not _VERB.search(t):
        return None
    return next((kind for kind, words in _KIND_WORDS if words.search(t)), None)


INTENT_TURNS = 4   # 说了要添加之后，最多再看几句用户的话


def pending_intent(turns: list) -> tuple[Optional[str], list[str]]:
    """用户说了要添加 / 记录 / 修改，但信息分几句才说完（2026-11-26 实测：“增加一个家庭成员” → “周小梅。女” →
    “1972年5月一日，母亲…”，一直没出卡片，模型却说“已添加”）。从最后往前找：这之后还没出过卡片的那句要求，
    返回 (类型, 从那句起用户说的所有话)；没有 → (None, [])。用户说“取消/算了”就不算了。"""
    said: list[str] = []
    for t in reversed(turns):
        if t.role == "assistant":
            if t.action:          # 已经出过卡片（不管确认没有）：之前的要求已经处理过
                return None, []
            continue
        said.insert(0, t.content)
        if is_cancel(t.content) or len(said) > INTENT_TURNS:
            return None, []
        kind = detect_kind(t.content)
        if kind:
            return kind, said
    return None, []


def ask_first(kind: str, holder: str = "你") -> str:
    """要求里还缺最基本的信息（家人的名字、药名、什么事）：代码直接问，不用等模型。"""
    if kind == "members":
        return f"好的，要添加的家人叫什么名字？性别、出生日期、和{holder or '你'}的关系也可以一起告诉我。"
    if kind == "meds":
        return "好的，是哪位家人、用的什么药？哪天开始用、每天用多少也可以一起告诉我。"
    return "好的，是哪位家人、什么事（比如手术、生病、开始运动）？大概是哪天？"


# 模型的普通回答里说“已添加 / 已保存”，其实什么都没写（实测）→ 回答后面由代码补一句提示
_CLAIM_RE = re.compile(r"已(?:经)?(?:为您|帮您|为你|帮你|给您|给你)?(?:成功)?(?:添加|保存|记录|录入|提交|修改|更新|写入|加入)"
                       r"|(?:添加|保存|记录|录入|提交|修改)(?:成功|好了|完成)")
CLAIM_NOTE = "\n\n（提示：这次还没有保存任何内容。要添加或修改，请把信息告诉我，我会给出一张卡片，点卡片上的“确认提交”后才会保存。）"


def claims_saved(text: str) -> bool:
    return bool(_CLAIM_RE.search(text or ""))


def extract_request(kind: str, text: str, members_text: str, today: date) -> tuple[str, str, dict]:
    """补救 2 的结构化调用：从用户这句话里取出卡片内容。返回 (system, prompt, JSON Schema)。"""
    tool = next(t for t, k in TOOL_TYPES.items() if k == kind)
    schema = next(t["function"]["parameters"] for t in TOOLS if t["function"]["name"] == tool)
    system = ("你负责把用户的要求填进表单。只用用户明确说过的信息，没说的留空，不要猜。"
              "“上个月”“上周三”这类日期按今天的日期换算成 YYYY-MM-DD。性别只填“男”或“女”；"
              "用药的每天用量和单位分开填（如 5 和 mg）；“我”“自己”指用户本人；修改类表单只填要改的字段；"
              "用药的 op：以前记错了选“修改”，医生改了剂量（“从今天起改成”“加量”“减量”）选“调整剂量”，不用了选“停药”。")
    prompt = f"今天是 {today.isoformat()}。{members_text}\n\n用户说：{text}\n\n要填的表单：{TYPES[kind]}。"
    return system, prompt, schema
