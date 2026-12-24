"""家庭成员：列表、添加、编辑、删除、切换当前成员。"""
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlmodel import Session, select

from app.db import get_session
from app.deps import list_members, render, require_user
from app.models import FamilyMember, User
from app.security import MEMBER_COOKIE, cookie_opts, safe_next
from app.services import favorites_db, meds_db
from app.services.accounts import RELATION_SUGGESTIONS, MemberForm, holder_name, parse_member_form

router = APIRouter(prefix="/members", tags=["家庭成员"])

MESSAGES = {
    "added": "已添加成员",
    "saved": "已保存修改",
    "deleted": "已删除成员",
    "has_reports": "这位成员已有检查报告，不能删除",
}


def _owned(session: Session, user: User, member_id: int) -> FamilyMember:
    m = session.get(FamilyMember, member_id)
    if m is None or m.user_id != user.id:
        raise HTTPException(status_code=404, detail="没有这位成员")
    return m


def _duplicate(session: Session, user: User, form: MemberForm, exclude_id: int | None = None) -> bool:
    """同一账户下姓名重复就不允许（2026-11-26 用户决定：同名就算重复，不管性别；以前是姓名+性别）。"""
    q = select(FamilyMember).where(FamilyMember.user_id == user.id,
                                   FamilyMember.name == form.name)
    return any(m.id != exclude_id for m in session.exec(q).all())


def _holder(session: Session, user: User) -> str:
    """“关系”都相对账户主人说（2026-11-26 用户要求写明“与XX的关系”）。"""
    return holder_name([(m.name, m.relation) for m in list_members(session, user)], user.username)


def _form_page(request, session, user, form, errors, member_id=None, status_code=200):
    return render(request, "member_form.html", session, user, status_code=status_code,
                  form=form, errors=errors, member_id=member_id, relations=RELATION_SUGGESTIONS,
                  holder=_holder(session, user))


@router.get("")
def member_list(request: Request, msg: str = "", user: User = Depends(require_user),
                session: Session = Depends(get_session)):
    counts = {m.id: len(m.reports) for m in list_members(session, user)}
    return render(request, "members.html", session, user,
                  report_counts=counts, message=MESSAGES.get(msg, ""), holder=_holder(session, user))


@router.get("/new")
def member_new(request: Request, user: User = Depends(require_user),
               session: Session = Depends(get_session)):
    return _form_page(request, session, user, MemberForm(), {})


@router.post("/new")
def member_create(request: Request, name: str = Form(""), gender: str = Form(""),
                  birth_date: str = Form(""), relation: str = Form(""),
                  height: str = Form(""), weight: str = Form(""),
                  user: User = Depends(require_user), session: Session = Depends(get_session)):
    form, errors = parse_member_form(name, gender, birth_date, relation, height=height, weight=weight)
    if not errors and _duplicate(session, user, form):
        errors["name"] = "已有同名的家庭成员，请换一个名字（比如加上称呼）"
    if errors:
        return _form_page(request, session, user, form, errors, status_code=400)
    session.add(FamilyMember(user_id=user.id, name=form.name, gender=form.gender,
                             birth_date=form.birth_date, relation=form.relation or None,
                             height_cm=form.height_cm, weight_kg=form.weight_kg))
    session.commit()
    return RedirectResponse("/members?msg=added", status_code=303)


@router.get("/{member_id}/edit")
def member_edit(member_id: int, request: Request, user: User = Depends(require_user),
                session: Session = Depends(get_session)):
    m = _owned(session, user, member_id)
    form = MemberForm(name=m.name, gender=m.gender, birth_date=m.birth_date, relation=m.relation or "",
                      height_cm=m.height_cm, weight_kg=m.weight_kg)
    return _form_page(request, session, user, form, {}, member_id=m.id)


@router.post("/{member_id}/edit")
def member_update(member_id: int, request: Request, name: str = Form(""), gender: str = Form(""),
                  birth_date: str = Form(""), relation: str = Form(""),
                  height: str = Form(""), weight: str = Form(""),
                  user: User = Depends(require_user), session: Session = Depends(get_session)):
    m = _owned(session, user, member_id)
    form, errors = parse_member_form(name, gender, birth_date, relation, height=height, weight=weight)
    if not errors and _duplicate(session, user, form, exclude_id=m.id):
        errors["name"] = "已有同名的家庭成员，请换一个名字（比如加上称呼）"
    if errors:
        return _form_page(request, session, user, form, errors, member_id=m.id, status_code=400)
    m.name, m.gender, m.birth_date, m.relation = form.name, form.gender, form.birth_date, form.relation or None
    m.height_cm, m.weight_kg = form.height_cm, form.weight_kg
    session.add(m)
    session.commit()
    return RedirectResponse("/members?msg=saved", status_code=303)


@router.post("/{member_id}/delete")
def member_delete(member_id: int, request: Request, user: User = Depends(require_user),
                  session: Session = Depends(get_session)):
    m = _owned(session, user, member_id)
    if m.reports:
        return RedirectResponse("/members?msg=has_reports", status_code=303)
    favorites_db.delete_for(session, member_id=m.id)
    meds_db.delete_for(session, m.id)
    session.delete(m)
    session.commit()
    resp = RedirectResponse("/members?msg=deleted", status_code=303)
    if request.cookies.get(MEMBER_COOKIE) == str(member_id):
        resp.delete_cookie(MEMBER_COOKIE)
    return resp


@router.post("/switch")
def member_switch(member_id: int = Form(...), next: str = Form("/"),
                  user: User = Depends(require_user), session: Session = Depends(get_session)):
    m = _owned(session, user, member_id)
    resp = RedirectResponse(safe_next(next), status_code=303)
    resp.set_cookie(MEMBER_COOKIE, str(m.id), max_age=365 * 24 * 3600, **cookie_opts())
    return resp
