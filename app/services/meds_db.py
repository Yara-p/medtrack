"""用药记录和健康事件：数据库读写。调用方负责检查成员属于当前账号。"""
from datetime import date
from typing import Optional

from sqlalchemy.orm.attributes import flag_modified
from sqlmodel import Session, select

from app.enums import ReportStatus
from app.models import FamilyMember, HealthEvent, Medication, Report, User
from app.services import meds


def member_meds(session: Session, member_id: int) -> list[Medication]:
    q = select(Medication).where(Medication.member_id == member_id)
    return meds.sort_meds(session.exec(q).all())


def member_events(session: Session, member_id: int) -> list[HealthEvent]:
    q = (select(HealthEvent).where(HealthEvent.member_id == member_id)
         .order_by(HealthEvent.event_date.desc(), HealthEvent.id.desc()))
    return list(session.exec(q).all())


def name_suggestions(session: Session, user_id: int) -> list[str]:
    """这个账户输入过的药名（最近用的在前）。"""
    q = select(Medication.name).where(Medication.user_id == user_id).order_by(Medication.created_at.desc())
    return meds.name_suggestions(session.exec(q).all())


def owned_med(session: Session, user: User, med_id: int) -> Optional[Medication]:
    m = session.get(Medication, med_id)
    return m if m is not None and m.user_id == user.id else None


def owned_event(session: Session, user: User, event_id: int) -> Optional[HealthEvent]:
    e = session.get(HealthEvent, event_id)
    return e if e is not None and e.user_id == user.id else None


def adjust_errors(x: Medication, form: meds.MedForm, errors: dict) -> dict:
    """调整剂量的额外检查（用药记录页和 AI 助手共用）。"""
    if form.dose is None and "dose" not in errors:
        errors["dose"] = "请填写新的每天剂量"
    if form.start_date and form.start_date < x.start_date:
        errors["start"] = f"不能早于这次用药的开始日期 {x.start_date.isoformat()}"
    if form.start_date and x.end_date and form.start_date > x.end_date:
        errors["start"] = "这条记录已经停药，请新建用药"
    return errors


def apply_adjust(session: Session, x: Medication, form: meds.MedForm) -> None:
    """调整剂量：旧记录在新剂量开始的前一天结束，再新建一条同名记录；从第一天起就是新剂量 → 直接改。"""
    old_end = meds.adjust_end(x.start_date, form.start_date)
    if old_end is None:
        x.dose, x.dose_unit = form.dose, form.dose_unit
    else:
        session.add(Medication(user_id=x.user_id, member_id=x.member_id, name=x.name, dose=form.dose,
                               dose_unit=form.dose_unit, start_date=form.start_date, end_date=x.end_date,
                               stop_reason=x.stop_reason, note=x.note))
        x.end_date, x.stop_reason = old_end, "调整剂量"
    session.add(x)


def chart_marks(session: Session, member_id: int, xmin: Optional[int], xmax: Optional[int]) -> dict:
    return meds.chart_marks(member_meds(session, member_id), member_events(session, member_id), xmin, xmax)


def delete_for(session: Session, member_id: int) -> None:
    """删除家庭成员前，先删掉他的用药和事件（外键）。不提交。"""
    for model in (Medication, HealthEvent):
        for row in session.exec(select(model).where(model.member_id == member_id)).all():
            session.delete(row)
    session.flush()


# —— 确认提交后的卡片（状态存在 Report.draft_json["stored"]["med_prompt"]，不改表结构） ——

def prompt_state(report: Report) -> Optional[dict]:
    """没有 med_prompt（这个功能之前入库的检查单）→ None，不显示卡片。"""
    stored = (report.draft_json or {}).get("stored")
    if not isinstance(stored, dict) or not isinstance(stored.get("med_prompt"), dict):
        return None
    state = stored["med_prompt"]
    return {"done": bool(state.get("done")), "kept": list(state.get("kept", [])), "notes": list(state.get("notes", []))}


def save_prompt_state(session: Session, report: Report, state: dict) -> None:
    draft = dict(report.draft_json)
    stored = dict(draft["stored"])
    stored["med_prompt"] = state
    draft["stored"] = stored
    report.draft_json = draft
    flag_modified(report, "draft_json")
    session.add(report)


def start_prompt(session: Session, report: Report) -> None:
    """刚确认提交（检查单页 ?msg=stored）时开始问；以前入库的检查单不问。"""
    stored = (report.draft_json or {}).get("stored")
    if (report.status == ReportStatus.confirmed and isinstance(stored, dict) and "med_prompt" not in stored
            and report.member_id is not None and report.sampled_at is not None):
        save_prompt_state(session, report, {"done": False, "kept": [], "notes": []})
        session.commit()


def report_day(report: Report) -> Optional[date]:
    return report.sampled_at.date() if report.sampled_at else None


def is_newest(session: Session, report: Report) -> bool:
    """这位成员没有采样日期更晚的已确认检查单。"""
    q = select(Report.id).where(Report.member_id == report.member_id, Report.status == ReportStatus.confirmed,
                                Report.sampled_at > report.sampled_at, Report.id != report.id)
    return session.exec(q).first() is None


def prompt_ctx(session: Session, report: Report) -> Optional[dict]:
    """检查单页上的用药卡片要显示的内容；已回答完 / 关掉了 / 没有成员或日期 → None。"""
    if report.status != ReportStatus.confirmed or report.member_id is None or report.sampled_at is None:
        return None
    state = prompt_state(report)
    if state is None or state.get("done"):
        return None
    member = session.get(FamilyMember, report.member_id)
    rows = member_meds(session, report.member_id)
    newest = is_newest(session, report)
    kept = set(state.get("kept", [])) | {m.id for m in rows if m.report_id == report.id}  # 刚在卡片里记的不再问
    ask, info = meds.prompt_questions(rows, report_day(report), newest, kept)
    return {"report": report, "member": member, "day": report_day(report), "newest": newest, "ask": ask,
            "info": info, "notes": state.get("notes", []), "has_any": bool(rows),
            "name_list": name_suggestions(session, report.user_id), "dose_units": meds.DOSE_UNITS,
            "stop_reasons": meds.STOP_REASONS}
