"""用药记录：按家庭成员记录用药（药名、每天剂量、开始/停药日期）和其他健康事件（手术、生病……）。

页面 /meds；趋势图上画成 💊（停药加一道杠）/ 灰色小旗（services/meds.chart_marks）。确认提交检查单后的“在用药吗？”卡片也在这里处理。
"""
from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import RedirectResponse
from sqlmodel import Session

from app.db import get_session
from app.deps import render, require_user
from app.enums import ReportStatus
from app.models import FamilyMember, HealthEvent, Medication, Report, User
from app.security import safe_next
from app.services import meds, meds_db, trends_db

router = APIRouter(prefix="/meds", tags=["用药记录"])

MESSAGES = {
    "added": "已添加用药", "saved": "已保存修改", "deleted": "已删除", "stopped": "已记录停药",
    "adjusted": "已调整剂量", "event_added": "已添加事件",
}


def _member(session: Session, user: User, member_id) -> FamilyMember:
    try:
        m = session.get(FamilyMember, int(member_id))
    except (TypeError, ValueError):
        m = None
    if m is None or m.user_id != user.id:
        raise HTTPException(status_code=404, detail="没有这位成员")
    return m


def _med(session: Session, user: User, med_id: int) -> Medication:
    m = meds_db.owned_med(session, user, med_id)
    if m is None:
        raise HTTPException(status_code=404, detail="没有这条用药记录")
    return m


def _event(session: Session, user: User, event_id: int) -> HealthEvent:
    e = meds_db.owned_event(session, user, event_id)
    if e is None:
        raise HTTPException(status_code=404, detail="没有这个事件")
    return e


def _back(member_id: int, next: str = "", msg: str = "") -> RedirectResponse:
    url = safe_next(next) if next else f"/meds?member={member_id}"
    if msg and not next:
        url += f"&msg={msg}"
    return RedirectResponse(url, status_code=303)


def _form(request, session, user, *, mode: str, member: FamilyMember, form=None, errors=None, med=None,
          event=None, next: str = "", status_code: int = 200):
    """mode：new（添加用药）/ edit / stop / adjust / event_new / event_edit。"""
    return render(request, "med_form.html", session, user, status_code=status_code, mode=mode, member=member,
                  form=form, errors=errors or {}, med=med, event=event, next=next,
                  dose_units=meds.DOSE_UNITS, event_kinds=meds.EVENT_KINDS, stop_reasons=meds.STOP_REASONS,
                  name_list=meds_db.name_suggestions(session, user.id))


# —— 列表 ——

@router.get("")
def meds_page(request: Request, member: Optional[str] = Query(None), msg: str = "",
              user: User = Depends(require_user), session: Session = Depends(get_session)):
    m = trends_db.pick_member(request, session, user, member)
    rows = meds_db.member_meds(session, m.id) if m else []
    return render(request, "meds.html", session, user, med_member=m,
                  current=[x for x in rows if x.end_date is None], past=[x for x in rows if x.end_date is not None],
                  events=meds_db.member_events(session, m.id) if m else [],
                  message=MESSAGES.get(msg, ""), event_kinds=meds.EVENT_KINDS)


# —— 用药 ——

@router.get("/new")
def med_new(request: Request, member: str = Query(""), type: str = Query("med"), next: str = Query(""),
            user: User = Depends(require_user), session: Session = Depends(get_session)):
    m = _member(session, user, member)
    if type == "event":
        return _form(request, session, user, mode="event_new", member=m, next=next,
                     form=meds.EventForm(event_date=date.today()))
    return _form(request, session, user, mode="new", member=m, next=next, form=meds.MedForm(start_date=date.today()))


@router.post("/new")
def med_create(request: Request, member: str = Form(""), name: str = Form(""), dose: str = Form(""),
               dose_unit: str = Form(""), start: str = Form(""), end: str = Form(""), stop_reason: str = Form(""),
               note: str = Form(""), next: str = Form(""),
               user: User = Depends(require_user), session: Session = Depends(get_session)):
    m = _member(session, user, member)
    form, errors = meds.parse_med_form(name, dose, dose_unit, start, end, stop_reason, note, date.today())
    if errors:
        return _form(request, session, user, mode="new", member=m, form=form, errors=errors, next=next, status_code=400)
    session.add(Medication(user_id=user.id, member_id=m.id, name=form.name, dose=form.dose,
                           dose_unit=form.dose_unit if form.dose is not None else None,
                           start_date=form.start_date, end_date=form.end_date,
                           stop_reason=(form.stop_reason or None) if form.end_date else None, note=form.note or None))
    session.commit()
    return _back(m.id, next, "added")


def _med_form(x: Medication) -> meds.MedForm:
    return meds.MedForm(name=x.name, dose=x.dose, dose_raw=meds.fmt_num(x.dose), dose_unit=x.dose_unit or "mg",
                        start_date=x.start_date, end_date=x.end_date, stop_reason=x.stop_reason or "",
                        note=x.note or "")


@router.get("/{med_id}/edit")
def med_edit(med_id: int, request: Request, next: str = Query(""),
             user: User = Depends(require_user), session: Session = Depends(get_session)):
    x = _med(session, user, med_id)
    return _form(request, session, user, mode="edit", member=_member(session, user, x.member_id), med=x,
                 form=_med_form(x), next=next)


@router.post("/{med_id}/edit")
def med_update(med_id: int, request: Request, name: str = Form(""), dose: str = Form(""),
               dose_unit: str = Form(""), start: str = Form(""), end: str = Form(""), stop_reason: str = Form(""),
               note: str = Form(""), next: str = Form(""),
               user: User = Depends(require_user), session: Session = Depends(get_session)):
    x = _med(session, user, med_id)
    m = _member(session, user, x.member_id)
    form, errors = meds.parse_med_form(name, dose, dose_unit, start, end, stop_reason, note, date.today())
    if errors:
        return _form(request, session, user, mode="edit", member=m, med=x, form=form, errors=errors, next=next,
                     status_code=400)
    x.name, x.dose = form.name, form.dose
    x.dose_unit = form.dose_unit if form.dose is not None else None
    x.start_date, x.end_date = form.start_date, form.end_date
    x.stop_reason = (form.stop_reason or None) if form.end_date else None
    x.note = form.note or None
    session.add(x)
    session.commit()
    return _back(m.id, next, "saved")


@router.post("/{med_id}/delete")
def med_delete(med_id: int, next: str = Form(""), user: User = Depends(require_user),
               session: Session = Depends(get_session)):
    x = _med(session, user, med_id)
    member_id = x.member_id
    session.delete(x)
    session.commit()
    return _back(member_id, next, "deleted")


@router.get("/{med_id}/stop")
def med_stop_form(med_id: int, request: Request, next: str = Query(""),
                  user: User = Depends(require_user), session: Session = Depends(get_session)):
    x = _med(session, user, med_id)
    form = _med_form(x)
    form.end_date = date.today()
    return _form(request, session, user, mode="stop", member=_member(session, user, x.member_id), med=x,
                 form=form, next=next)


@router.post("/{med_id}/stop")
def med_stop(med_id: int, request: Request, end: str = Form(""), stop_reason: str = Form(""), next: str = Form(""),
             user: User = Depends(require_user), session: Session = Depends(get_session)):
    x = _med(session, user, med_id)
    d, reason, err = meds.parse_stop(end, stop_reason, x.start_date, date.today())
    if err:
        form = _med_form(x)
        form.end_date, form.stop_reason = meds.parse_date(end), reason
        return _form(request, session, user, mode="stop", member=_member(session, user, x.member_id), med=x,
                     form=form, errors={"end": err}, next=next, status_code=400)
    x.end_date, x.stop_reason = d, reason or None
    session.add(x)
    session.commit()
    return _back(x.member_id, next, "stopped")


@router.get("/{med_id}/adjust")
def med_adjust_form(med_id: int, request: Request, next: str = Query(""),
                    user: User = Depends(require_user), session: Session = Depends(get_session)):
    x = _med(session, user, med_id)
    form = _med_form(x)
    form.start_date = date.today()
    return _form(request, session, user, mode="adjust", member=_member(session, user, x.member_id), med=x,
                 form=form, next=next)


@router.post("/{med_id}/adjust")
def med_adjust(med_id: int, request: Request, dose: str = Form(""), dose_unit: str = Form(""),
               start: str = Form(""), next: str = Form(""),
               user: User = Depends(require_user), session: Session = Depends(get_session)):
    """调整剂量：旧记录在新剂量开始的前一天结束，再新建一条同名记录（图上画一面“剂量调整”旗）。"""
    x = _med(session, user, med_id)
    m = _member(session, user, x.member_id)
    form, errors = meds.parse_med_form(x.name, dose, dose_unit, start, "", "", x.note or "", date.today())
    errors = meds_db.adjust_errors(x, form, errors)
    if errors:
        return _form(request, session, user, mode="adjust", member=m, med=x, form=form, errors=errors, next=next,
                     status_code=400)
    meds_db.apply_adjust(session, x, form)
    session.commit()
    return _back(m.id, next, "adjusted")


# —— 其他事件 ——

@router.post("/events/new")
def event_create(request: Request, member: str = Form(""), kind: str = Form(""), title: str = Form(""),
                 when: str = Form(""), note: str = Form(""), next: str = Form(""),
                 user: User = Depends(require_user), session: Session = Depends(get_session)):
    m = _member(session, user, member)
    form, errors = meds.parse_event_form(kind, title, when, note, date.today())
    if errors:
        return _form(request, session, user, mode="event_new", member=m, form=form, errors=errors, next=next,
                     status_code=400)
    session.add(HealthEvent(user_id=user.id, member_id=m.id, event_date=form.event_date, kind=form.kind,
                            title=form.title, note=form.note or None))
    session.commit()
    return _back(m.id, next, "event_added")


@router.get("/events/{event_id}/edit")
def event_edit(event_id: int, request: Request, next: str = Query(""),
               user: User = Depends(require_user), session: Session = Depends(get_session)):
    e = _event(session, user, event_id)
    form = meds.EventForm(kind=e.kind, title=e.title, event_date=e.event_date, note=e.note or "")
    return _form(request, session, user, mode="event_edit", member=_member(session, user, e.member_id), event=e,
                 form=form, next=next)


@router.post("/events/{event_id}/edit")
def event_update(event_id: int, request: Request, kind: str = Form(""), title: str = Form(""), when: str = Form(""),
                 note: str = Form(""), next: str = Form(""),
                 user: User = Depends(require_user), session: Session = Depends(get_session)):
    e = _event(session, user, event_id)
    form, errors = meds.parse_event_form(kind, title, when, note, date.today())
    if errors:
        return _form(request, session, user, mode="event_edit", member=_member(session, user, e.member_id), event=e,
                     form=form, errors=errors, next=next, status_code=400)
    e.kind, e.title, e.event_date, e.note = form.kind, form.title, form.event_date, form.note or None
    session.add(e)
    session.commit()
    return _back(e.member_id, next, "saved")


@router.post("/events/{event_id}/delete")
def event_delete(event_id: int, next: str = Form(""), user: User = Depends(require_user),
                 session: Session = Depends(get_session)):
    e = _event(session, user, event_id)
    member_id = e.member_id
    session.delete(e)
    session.commit()
    return _back(member_id, next, "deleted")


# —— 确认提交检查单后的“在用药吗？”卡片（检查单页上，可以关掉，不阻塞） ——

def _prompt_report(session: Session, user: User, report_id: int) -> Report:
    r = session.get(Report, report_id)
    if r is None or r.user_id != user.id or r.status != ReportStatus.confirmed or r.member_id is None \
            or r.sampled_at is None or meds_db.prompt_state(r) is None:
        raise HTTPException(status_code=404, detail="没有这份检查单")
    return r


def _prompt_reply(request: Request, session: Session, user: User, report: Report, errors: Optional[dict] = None,
                  form: Optional[dict] = None, open_add: bool = False):
    """HTMX → 只换卡片（回答完 → 空，卡片消失）；没有 JS → 回到检查单页。"""
    if request.headers.get("HX-Request") != "true":
        return RedirectResponse(f"/reports/{report.id}", status_code=303)
    return render(request, "_med_prompt.html", session, user, med_prompt=meds_db.prompt_ctx(session, report),
                  mp_errors=errors or {}, mp_form=form or {}, mp_open_add=open_add)


@router.post("/prompt/{report_id}/add")
def prompt_add(report_id: int, request: Request, name: str = Form(""), dose: str = Form(""),
               dose_unit: str = Form(""), start: str = Form(""),
               user: User = Depends(require_user), session: Session = Depends(get_session)):
    r = _prompt_report(session, user, report_id)
    form, errors = meds.parse_med_form(name, dose, dose_unit, start, "", "", "", date.today())
    if errors:
        return _prompt_reply(request, session, user, r, errors=errors, open_add=True,
                             form={"name": form.name, "dose": form.dose_raw, "dose_unit": form.dose_unit,
                                   "start": start})
    session.add(Medication(user_id=user.id, member_id=r.member_id, name=form.name, dose=form.dose,
                           dose_unit=form.dose_unit if form.dose is not None else None,
                           start_date=form.start_date, report_id=r.id))
    state = meds_db.prompt_state(r)
    state["notes"].append(f"已记录用药：{form.name}" + (f"，{meds.dose_text(form.dose, form.dose_unit)}" if form.dose else "")
                          + f"，{form.start_date.isoformat()} 开始")
    meds_db.save_prompt_state(session, r, state)
    session.commit()
    return _prompt_reply(request, session, user, r)


@router.post("/prompt/{report_id}/keep/{med_id}")
def prompt_keep(report_id: int, med_id: int, request: Request,
                user: User = Depends(require_user), session: Session = Depends(get_session)):
    r = _prompt_report(session, user, report_id)
    x = _med(session, user, med_id)
    state = meds_db.prompt_state(r)
    if x.member_id == r.member_id and x.id not in state["kept"]:
        state["kept"].append(x.id)
        meds_db.save_prompt_state(session, r, state)
        session.commit()
    return _prompt_reply(request, session, user, r)


@router.post("/prompt/{report_id}/stop/{med_id}")
def prompt_stop(report_id: int, med_id: int, request: Request, end: str = Form(""), stop_reason: str = Form(""),
                user: User = Depends(require_user), session: Session = Depends(get_session)):
    r = _prompt_report(session, user, report_id)
    x = _med(session, user, med_id)
    if x.member_id != r.member_id:
        raise HTTPException(status_code=404, detail="没有这条用药记录")
    d, reason, err = meds.parse_stop(end, stop_reason, x.start_date, date.today())
    if err:
        return _prompt_reply(request, session, user, r, errors={f"stop{x.id}": err},
                             form={f"end{x.id}": end, f"reason{x.id}": reason})
    x.end_date, x.stop_reason = d, reason or None
    session.add(x)
    state = meds_db.prompt_state(r)
    state["notes"].append(f"已记录停药：{x.name}，{d.isoformat()}")
    meds_db.save_prompt_state(session, r, state)
    session.commit()
    return _prompt_reply(request, session, user, r)


@router.post("/prompt/{report_id}/close")
def prompt_close(report_id: int, request: Request,
                 user: User = Depends(require_user), session: Session = Depends(get_session)):
    r = _prompt_report(session, user, report_id)
    state = meds_db.prompt_state(r)
    state["done"] = True
    meds_db.save_prompt_state(session, r, state)
    session.commit()
    return _prompt_reply(request, session, user, r)
