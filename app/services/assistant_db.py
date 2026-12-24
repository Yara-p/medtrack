"""健康助手的数据库部分：取成员的已确认结果、字典说明，读写对话记录。"""
from __future__ import annotations

from datetime import date
from typing import Optional

from sqlmodel import Session, select

from app.config import settings
from app.models import AssistantChat, AssistantMessage, FamilyMember, TestItemMaster, TestResult, User
from app.models._common import utcnow
from app.services import assistant as asv
from app.services import guidance, imaging_db, meds, meds_db, pipeline


def result_lines(session: Session, member_id: int) -> list[asv.ResultLine]:
    q = (select(TestResult, TestItemMaster).join(TestItemMaster, TestResult.item_id == TestItemMaster.id)
         .where(TestResult.member_id == member_id))
    return [asv.ResultLine(
        code=it.code, name=it.name_cn, sampled_at=r.sampled_at.date(), report_id=r.report_id,
        result_type=r.result_type.value, raw_value=r.raw_value, unit=r.unit_raw, ref_text=r.ref_text,
        flag=r.flag.value, is_abnormal=r.is_abnormal, value_std=r.value_std, unit_std=r.unit_std,
    ) for r, it in session.exec(q).all()]


def notes_for(session: Session, codes: list[str]) -> list[asv.ItemNote]:
    if not codes:
        return []
    items = {it.code: it for it in session.exec(select(TestItemMaster).where(TestItemMaster.code.in_(codes))).all()}
    out = []
    for code in codes:
        it = items.get(code)
        if it is None:
            continue
        g = guidance.get(pipeline.DATA_DIR, code)
        steps = tuple(f"【{s.tag}】{s.text}" if s.tag else s.text for s in g.steps) if g else ()
        out.append(asv.ItemNote(code, it.name_cn, it.high_meaning, it.low_meaning, steps))
    return out


def std_units(session: Session, codes: list[str]) -> dict[str, Optional[str]]:
    if not codes:
        return {}
    return {it.code: it.std_unit for it in
            session.exec(select(TestItemMaster).where(TestItemMaster.code.in_(codes))).all()}


def owned_member(session: Session, user: User, member_id) -> Optional[FamilyMember]:
    try:
        m = session.get(FamilyMember, int(member_id))
    except (TypeError, ValueError):
        return None
    return m if m is not None and m.user_id == user.id else None


def attachment(session: Session, member: FamilyMember, scope: str, only_abnormal: bool,
               today: date) -> asv.Attachment:
    rows = result_lines(session, member.id)
    att = asv.build_attachment(
        rows, scope=scope, only_abnormal=only_abnormal, today=today,
        sex=member.gender.value if member.gender else None, age=member.age_at(today),
        notes_for=lambda codes: notes_for(session, codes), max_chars=settings.assistant_max_context_chars)
    if att.lines and not att.error:
        # 用户记录的用药：带入结果的最早日期之前就停了的不带（只有药名、每天剂量、起止日期）
        extra = meds.meds_context(meds_db.member_meds(session, member.id), since=att.lines[0].sampled_at)
        if extra:
            att.text += "\n\n" + extra
            att.n_meds = extra.count("\n- ")
    # 影像检查（B 超、CT…）的结论：同样的范围一起带入；只有影像检查、没有化验结果也可以带
    picked = asv.select_imaging(imaging_lines(session, member.id), scope, only_abnormal, today) \
        if scope in asv.SCOPES else []
    if picked and (not att.error or att.error in asv.NO_RESULTS):
        if att.error:
            att = asv.Attachment(text="\n".join(["【用户带入的检查结果】", asv.sex_age_text(
                member.gender.value if member.gender else None, member.age_at(today))]))
        att.text += "\n\n" + asv.imaging_text(picked)
        att.n_imaging = len(picked)
        if len(att.text) > settings.assistant_max_context_chars:
            att.error = "带入的内容太多，请改选较小的范围，或勾选“只带异常过的指标”"
    return att


def imaging_lines(session: Session, member_id: int) -> list[asv.ImagingLine]:
    """成员已确认的影像检查 → 给模型的摘要（没有医院、没有图片）。"""
    from app.services import imaging_lesions as ils
    from app.services import imaging_measures as ims
    exams = imaging_db.for_member(session, member_id)
    ids = [e.id for e in exams]
    findings = imaging_db.findings_by_exam(session, ids)
    meas = imaging_db.measures_by_exam(session, ids)
    names = imaging_db.site_names()
    defs = ims.by_code(imaging_db.measures())
    out = []
    for e in exams:
        ms = meas.get(e.id, [])
        mtext = tuple(f"{defs[m.code].name if m.code in defs else m.code}{'（' + m.side + '）' if m.side else ''} "
                      f"{ims.fmt_value({'code': m.code, 'value': m.value}, defs.get(m.code))}" for m in ms)
        out_of_range = any(m.code in defs and ims.status(m.value, defs[m.code]) for m in ms)
        lesions = tuple(ils.summary({"site": f.site, "side": f.side, "location": f.location, "name": f.name,
                                     "kind": f.kind, "size": f.size_raw, "size_mm": f.size_mm, "largest": f.largest,
                                     "grade": f.grade_raw, "grade_system": f.grade_system,
                                     "grade_value": f.grade_value}, names) for f in findings.get(e.id, []))
        out.append(asv.ImagingLine(
            day=e.exam_date.date(), title=e.title, modality=e.modality, conclusion=e.conclusion,
            lesions=lesions, measures=mtext,
            notable=bool(lesions) or bool(ims.hints(e.conclusion)) or out_of_range))
    return out


def links(lines: list[asv.ResultLine]) -> dict[str, str]:
    """回答里出现这些指标名时，页面把它变成指标说明页的链接。"""
    return {r.name: r.code for r in lines}


# —— 对话记录 ——

def list_chats(session: Session, user: User) -> list[AssistantChat]:
    return list(session.exec(select(AssistantChat).where(AssistantChat.user_id == user.id)
                             .order_by(AssistantChat.updated_at.desc(), AssistantChat.id.desc())).all())


def owned_chat(session: Session, user: User, chat_id: int) -> Optional[AssistantChat]:
    c = session.get(AssistantChat, chat_id)
    return c if c is not None and c.user_id == user.id else None


def messages(session: Session, chat_id: int) -> list[AssistantMessage]:
    return list(session.exec(select(AssistantMessage).where(AssistantMessage.chat_id == chat_id)
                             .order_by(AssistantMessage.id)).all())


def turns(msgs: list[AssistantMessage]) -> list[asv.Turn]:
    return [asv.Turn(m.role, m.content, m.context_text, m.error, m.action) for m in msgs]


def delete_chat(session: Session, chat: AssistantChat) -> None:
    for m in messages(session, chat.id):
        session.delete(m)
    session.flush()  # 先删消息（没有 relationship，SQLAlchemy 不知道删除顺序，外键会报错）
    session.delete(chat)
    session.commit()


def touch(chat: AssistantChat) -> None:
    chat.updated_at = utcnow()
