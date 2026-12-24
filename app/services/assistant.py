"""健康助手（纯函数，不依赖数据库）：整理要带入的检查结果、程序判断的就医提示、给模型的对话消息。

原则：
- 只带入用户在“＋”里选的那位成员、那个范围的已确认结果；不带姓名、医院、照片。
- 数值、单位、参考范围照抄已入库的结果；偏高/偏低用入库时按报告参考范围算好的 flag，不重新判断。
- 危险数值和急症症状由这里的规则判断，页面一定显示，不依赖模型的回答。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Optional

from app.services.assistant_actions import PROMPT_RULE, summary, tool_args, tool_name

SCOPES = {"latest": "最近一份", "year": "最近一年", "all": "全部"}
MAX_QUESTION = 2000

SYSTEM_PROMPT = """你是“医迹”里的 AI 健康助手，名字叫“医迹AI”，帮普通家庭看懂化验结果、给出生活方式上的建议，并对身体不适做初步分析。

必须遵守：
1. 你的回答只供参考，不能代替医生。不要下确定的诊断，用“可能”“建议就医确认”这样的说法。
2. 不要推荐任何处方药，不要写任何药物的剂量或用法；需要用药时只说“请在医生指导下用药”。用户自己记录的用药可以提到药名，但不要评价剂量是否合适，不要建议加药、减药、换药或停药，这些都请用户找医生决定。
3. 提到检验结果时，只能用用户带入的数据，数值、单位和参考范围照抄，不要编造没有给出的指标或数值。用户没有带入数据时，不要假装看过检查单，可以请用户点输入框左下角的“＋”带入。
4. 偏高、偏低以数据里标的“↑”“↓”为准（按医院报告上印的参考范围判断）。回答里提到偏高的数值，在数值后面写 ↑；偏低的写 ↓。没有箭头的就是在参考范围内。
5. 数据里附了“指标说明”时，解释和建议以它为准，可以用更口语的话讲。回答里不要提“字典”“资料”“说明里提到”这类来源，直接讲内容。
6. 症状问诊：先说可能的原因和应该看哪个科，再问一两个最关键的问题（持续多久、程度、伴随症状、既往病史等）。出现胸痛、呼吸困难、意识改变、大出血、中风表现等危险信号时，第一句就让用户立即拨打 120 或去急诊。
7. 用简体中文，口语、简洁，最要紧的先说。可以用小标题（###）和列表，不要用表格。
""" + PROMPT_RULE


@dataclass(frozen=True)
class ResultLine:
    """一条已确认的检验结果（来自 TestResult + 项目字典）。"""
    code: str
    name: str
    sampled_at: date
    report_id: int
    result_type: str          # numeric / qualitative / range / text
    raw_value: str
    unit: Optional[str]       # 报告上的单位（已修正的原文）
    ref_text: Optional[str]
    flag: str                 # high / low / abnormal / none
    is_abnormal: bool
    value_std: Optional[float] = None
    unit_std: Optional[str] = None


@dataclass(frozen=True)
class ItemNote:
    """字典里的说明，附在异常指标后面，让小模型少自己发挥。"""
    code: str
    name: str
    high_meaning: Optional[str] = None
    low_meaning: Optional[str] = None
    steps: tuple[str, ...] = ()


@dataclass(frozen=True)
class Alert:
    title: str
    text: str


@dataclass
class Attachment:
    lines: list[ResultLine] = field(default_factory=list)
    text: str = ""
    n_items: int = 0
    n_abnormal: int = 0
    error: Optional[str] = None
    n_meds: int = 0           # 一起带入的用药记录条数（assistant_db 填）
    n_imaging: int = 0        # 一起带入的影像检查（B 超、CT…）项数（assistant_db 填）


NO_RESULTS = ("没有符合条件的已上传结果", "这位家人还没有已上传的检查结果")


@dataclass(frozen=True)
class ImagingLine:
    """一项已确认的影像检查（只有检查名称、方式、日期、结论原文、病灶和测量值的一行摘要；没有医院）。"""
    day: date
    title: str
    modality: str
    conclusion: str
    lesions: tuple[str, ...] = ()
    measures: tuple[str, ...] = ()
    notable: bool = False     # 有病灶、报告里有建议，或测量值超出常用范围（“只带异常过的”时只带这些）


def select_imaging(lines: list[ImagingLine], scope: str, only_abnormal: bool, today: date) -> list[ImagingLine]:
    """latest = 最近一次检查那天的；year = 最近 365 天；all = 全部。"""
    if not lines:
        return []
    if scope == "latest":
        last = max(x.day for x in lines)
        lines = [x for x in lines if x.day == last]
    elif scope == "year":
        lines = [x for x in lines if x.day >= today - timedelta(days=365)]
    if only_abnormal:
        lines = [x for x in lines if x.notable]
    return sorted(lines, key=lambda x: x.day)


def imaging_text(lines: list[ImagingLine]) -> str:
    out = [f"【用户带入的影像检查（B 超、CT 等，共 {len(lines)} 项）】",
           "结论照抄报告原文；病灶和测量值是从报告文字里摘出的，以结论原文为准。"]
    for x in lines:
        conclusion = re.sub(r"(?<=[。；;])\n", "", x.conclusion or "（没有）").replace("\n", "；")
        out.append(f"- {x.day.isoformat()} {x.title or '影像检查'}（{x.modality}）：结论：{conclusion}")
        if x.lesions:
            out.append("  病灶：" + "；".join(x.lesions))
        if x.measures:
            out.append("  测量值：" + "；".join(x.measures))
    return "\n".join(out)


# —— 选择范围 ——

def select_rows(rows: list[ResultLine], scope: str, only_abnormal: bool, today: date) -> list[ResultLine]:
    """latest = 采样日期最新的那份检查单；year = 最近 365 天；all = 全部。only_abnormal：只留范围内异常过的项目（它的全部结果）。"""
    if not rows:
        return []
    if scope == "latest":
        last = max(rows, key=lambda r: (r.sampled_at, r.report_id))
        rows = [r for r in rows if r.report_id == last.report_id]
    elif scope == "year":
        since = today - timedelta(days=365)
        rows = [r for r in rows if r.sampled_at >= since]
    if only_abnormal:
        bad = {r.code for r in rows if r.is_abnormal}
        rows = [r for r in rows if r.code in bad]
    return sorted(rows, key=lambda r: (r.sampled_at, r.report_id))


def _by_item(rows: list[ResultLine]) -> dict[str, list[ResultLine]]:
    out: dict[str, list[ResultLine]] = {}
    for r in sorted(rows, key=lambda r: (r.sampled_at, r.report_id)):
        out.setdefault(r.code, []).append(r)
    return out


def latest_abnormal_codes(rows: list[ResultLine]) -> list[str]:
    """最近一次结果异常的项目（附字典说明用）。"""
    return [code for code, rs in _by_item(rows).items() if rs[-1].is_abnormal]


# —— 给模型的文字 ——

def mark(r: ResultLine) -> str:
    if not r.is_abnormal:
        return ""
    return {"high": " ↑", "low": " ↓"}.get(r.flag, "（异常）")


def _value(r: ResultLine) -> str:
    unit = f" {r.unit}" if r.unit else ""
    return f"{r.raw_value}{unit}{mark(r)}"


def _ref(r: ResultLine) -> str:
    return f"参考 {r.ref_text}" if r.ref_text else "报告上没有参考范围"


def _item_line(rs: list[ResultLine]) -> str:
    name = rs[0].name
    if len(rs) == 1:
        r = rs[0]
        return f"- {name}：{_value(r)}（{_ref(r)}；{r.sampled_at.isoformat()}）"
    parts = [f"{r.sampled_at.isoformat()} {_value(r)}（{_ref(r)}）" for r in rs]
    return f"- {name}：" + "；".join(parts)


def sex_age_text(sex: Optional[str], age: Optional[int]) -> str:
    s = {"male": "男", "female": "女"}.get(sex or "", "未知")
    a = f"{age} 岁" if age is not None else "未知"
    return f"性别：{s}；年龄：{a}"


def context_text(rows: list[ResultLine], *, scope: str, sex: Optional[str], age: Optional[int],
                 notes: list[ItemNote]) -> str:
    """带入给模型的档案文字。只有指标、数值、参考范围、日期，以及性别年龄；没有姓名和医院。"""
    groups = _by_item(rows)
    # 异常的项目排前面，其余按首次出现的顺序
    order = sorted(groups, key=lambda c: (not any(r.is_abnormal for r in groups[c]),))
    lines = [f"【用户带入的检验结果（{SCOPES.get(scope, scope)}，共 {len(groups)} 项）】",
             "数值和参考范围照抄医院报告；“↑/↓”表示超出报告上印的参考范围，没有箭头表示在范围内。",
             sex_age_text(sex, age)]
    lines += [_item_line(groups[c]) for c in order]
    if notes:
        lines.append("")
        lines.append("【指标说明（解释和建议以此为准）】")
        for n in notes:
            last = groups.get(n.code, [None])[-1]
            meaning = n.low_meaning if last is not None and last.flag == "low" else n.high_meaning
            text = f"{n.name}："
            if meaning:
                text += meaning.strip()
            if n.steps:
                text += " 改善建议：" + " ".join(s.strip() for s in n.steps)
            lines.append(text)
    return "\n".join(lines)


def build_attachment(rows: list[ResultLine], *, scope: str, only_abnormal: bool, today: date,
                     sex: Optional[str], age: Optional[int], notes_for, max_chars: int) -> Attachment:
    """notes_for(codes) → list[ItemNote]（由数据库层提供）。超出 max_chars 时不截断，返回 error 让用户缩小范围。"""
    if scope not in SCOPES:
        return Attachment(error="请选择带入的范围")
    picked = select_rows(rows, scope, only_abnormal, today)
    if not picked:
        return Attachment(error="没有符合条件的已上传结果" if rows else "这位家人还没有已上传的检查结果")
    groups = _by_item(picked)
    text = context_text(picked, scope=scope, sex=sex, age=age, notes=notes_for(latest_abnormal_codes(picked)))
    n_bad = sum(1 for rs in groups.values() if any(r.is_abnormal for r in rs))
    att = Attachment(lines=picked, text=text, n_items=len(groups), n_abnormal=n_bad)
    if len(text) > max_chars:
        att.error = f"带入的内容太多（{len(groups)} 项），请改选较小的范围，或勾选“只带异常过的指标”"
    return att


def attach_label(member_name: str, scope: str, n_items: int, only_abnormal: bool, n_imaging: int = 0) -> str:
    """只在页面上显示（不发给模型）。"""
    what = "异常过的指标" if only_abnormal else SCOPES.get(scope, scope)
    if only_abnormal and scope != "all":
        what = f"{SCOPES[scope]}·异常过的指标"
    counts = "，".join(p for p in ((f"{n_items} 项" if n_items or not n_imaging else ""),
                                   (f"影像 {n_imaging} 项" if n_imaging else "")) if p)
    return f"{member_name} · {what}（{counts}）"


# —— 程序判断的就医提示 ——

# 只看每个项目在带入范围里的最新一次结果，单位必须是标准单位。
# (code, 名称, 低于此值, 达到或高于此值, 说明)；阈值来自 data/item_guidance.csv 的就医建议，
# 未写明的用常见危急值（Na ≥160、血糖 <2.8、血红蛋白 <60、血小板 <30），需用户核对。
CRITICAL = (
    ("K", "血钾", 3.0, 6.0, "血钾过高或过低都可能引起危险的心律失常。请尽快去医院急诊复查；如果有心慌、胸闷、四肢无力，请马上拨打 120。"),
    ("NA", "血钠", 125.0, 160.0, "血钠明显异常可能引起头痛、恶心、嗜睡甚至意识改变。请尽快去医院急诊复查。"),
    ("GLU", "血糖", 2.8, 16.7, "血糖过低或过高都可能很危险。伴口渴多尿、恶心呕吐、乏力嗜睡、出汗心慌或意识不清时，请马上拨打 120。"),
    ("GLU_RANDOM", "随机血糖", 2.8, 16.7, "血糖过低或过高都可能很危险。伴口渴多尿、恶心呕吐、乏力嗜睡、出汗心慌或意识不清时，请马上拨打 120。"),
    ("HGB", "血红蛋白", 60.0, None, "血红蛋白很低，属于重度贫血，可能需要尽快处理。请尽快去医院就诊；出现头晕、心慌、气短、黑便时请去急诊。"),
    ("PLT", "血小板", 30.0, None, "血小板很低，容易出血。请尽快去医院就诊；出现大片瘀斑、牙龈或鼻出血不止、黑便时请去急诊。"),
)


def _fmt(v: float) -> str:
    return f"{v:g}"


def value_alerts(rows: list[ResultLine], std_units: dict[str, Optional[str]]) -> list[Alert]:
    groups = _by_item(rows)
    out = []
    for code, name, low, high, text in CRITICAL:
        rs = groups.get(code)
        if not rs:
            continue
        r = rs[-1]
        if r.result_type != "numeric" or r.value_std is None or r.unit_std != std_units.get(code):
            continue
        v = r.value_std
        if (low is not None and v < low) or (high is not None and v >= high):
            when = r.sampled_at.isoformat()
            out.append(Alert(f"{name} {_fmt(v)} {r.unit_std}（{when}）需要尽快就医", text))
    return out


# (关键词, 标题, 说明)：问题里出现就提示，宁可多提示（“没有胸痛”也会触发）
SYMPTOMS = (
    (("胸痛", "胸口痛", "心口痛", "胸闷", "胸口压", "胸口闷"), "胸痛、胸闷可能是急症",
     "胸痛或胸闷可能是心肌梗死等急症。如果正在发生、持续不缓解或伴出汗、气短，请立即拨打 120，不要自己开车去医院。"),
    (("呼吸困难", "喘不上气", "喘不过气", "透不过气", "憋气", "憋得慌"), "呼吸困难需要立即就医",
     "如果正在呼吸困难、嘴唇发紫或说话说不完整，请立即拨打 120。"),
    (("口角歪", "嘴歪", "说话不清", "口齿不清", "半边身体", "一侧肢体", "偏瘫", "突然看不见", "一侧无力"), "可能是中风的表现",
     "突然出现口角歪斜、一侧肢体无力或麻木、说话不清，可能是中风。请立即拨打 120，并记下发病的时间。"),
    (("昏迷", "意识不清", "意识模糊", "叫不醒", "晕倒", "晕厥", "昏倒", "抽搐"), "意识改变或抽搐需要立即就医",
     "出现昏迷、叫不醒、晕倒或抽搐，请立即拨打 120。"),
    (("大出血", "吐血", "呕血", "咯血", "黑便", "柏油样便", "出血不止", "便血"), "出血需要尽快就医",
     "呕血、咯血、黑便或出血止不住，请立即去急诊或拨打 120。"),
    (("剧烈头痛", "头痛欲裂", "最痛的头痛"), "突发剧烈头痛需要立即就医",
     "突然出现从未有过的剧烈头痛，可能是脑出血等急症，请立即拨打 120。"),
    (("自杀", "轻生", "不想活", "结束生命", "伤害自己"), "请马上找人帮忙",
     "如果你或家人有伤害自己的想法，请马上联系身边信任的人，或拨打心理援助热线 12356；情况紧急请拨打 120 或 110。"),
)


def symptom_alerts(text: str) -> list[Alert]:
    t = (text or "").replace(" ", "")
    return [Alert(title, msg) for words, title, msg in SYMPTOMS if any(w in t for w in words)]


# —— 发给模型的消息 ——

@dataclass(frozen=True)
class Turn:
    role: str                         # user / assistant
    content: str
    context_text: Optional[str] = None
    error: bool = False
    action: Optional[dict] = None     # 这条回答生成的操作卡片（assistant_actions），给模型看它的状态


def user_content(question: str, context: Optional[str]) -> str:
    if not context:
        return question
    return f"{context}\n\n【用户的问题】\n{question}"


def build_messages(turns: list[Turn], today: date, members_text: str = "") -> list[dict]:
    """失败的回答和它前面那条没得到回答的问题一起丢掉（避免同一个问题出现两次）；
    那条问题带入的档案转给下一条问题，不会丢。members_text：家庭成员名单（代用户操作时用来认人）。"""
    system = SYSTEM_PROMPT + f"\n\n今天是 {today.isoformat()}。" + (f"\n{members_text}" if members_text else "")
    msgs = [{"role": "system", "content": system}]
    kept: list[Turn] = []
    carry: Optional[str] = None
    for t in turns:
        if t.error:
            if kept and kept[-1].role == "user":
                dropped = kept.pop()
                carry = "\n\n".join(x for x in (carry, dropped.context_text) if x) or None
            continue
        if t.role == "user" and carry:
            t = Turn(t.role, t.content, "\n\n".join(x for x in (carry, t.context_text) if x), t.error, t.action)
            carry = None
        kept.append(t)
    for t in kept:
        if t.role == "user":
            msgs.append({"role": "user", "content": user_content(t.content, t.context_text)})
        elif t.action:
            # 生成过操作卡片：按 Ollama 的工具调用格式重放（工具调用 + 工具结果 = 卡片现在的状态），
            # 只写成文字时，用户补充信息后模型常常不再调用工具
            msgs.append({"role": "assistant", "content": t.content,
                         "tool_calls": [{"function": {"name": tool_name(t.action), "arguments": tool_args(t.action)}}]})
            msgs.append({"role": "tool", "tool_name": tool_name(t.action), "content": summary(t.action)})
        else:
            msgs.append({"role": "assistant", "content": t.content})
    return msgs


def chat_chars(turns: list[Turn]) -> int:
    return sum(len(t.content) + len(t.context_text or "") for t in turns if not t.error)


def chat_title(question: str) -> str:
    q = " ".join((question or "").split())
    return q if len(q) <= 24 else q[:24] + "…"
