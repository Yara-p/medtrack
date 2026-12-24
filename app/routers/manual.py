"""手动录入化验数据：没有图片，直接生成草稿，进入“待确认”。患者必须从本账号的家庭成员里选。

注意：这个路由要在 reports 路由之前注册，否则 /reports/manual 会被 /reports/{report_id} 抢先匹配。
"""
from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm.attributes import flag_modified
from sqlmodel import Session, select

from app.db import get_session
from app.deps import list_members, pick_current_member, render, require_user
from app.enums import ReportStatus
from app.models import FamilyMember, Report, UnitConversion, User
from app.services import manual as msvc
from app.services import pipeline
from app.services.typical import load_typical_ranges
from app.services.verify import verify_draft

router = APIRouter(tags=["手动录入"])

BLANK_ROWS = 1  # 新建时只显示一行，需要时点“添加项目”


def _owned_manual(session: Session, user: User, report_id: int) -> Report:
    r = session.get(Report, report_id)
    if r is None or r.user_id != user.id or not msvc.is_manual(r.draft_json):
        raise HTTPException(status_code=404, detail="没有这份检查单")
    return r


async def _read_form(request: Request) -> msvc.ManualForm:
    f = await request.form()

    def one(k):
        v = f.get(k, "")
        return " ".join(v.split()) if isinstance(v, str) else ""

    def many(k):
        return [v if isinstance(v, str) else "" for v in f.getlist(k)]

    return msvc.ManualForm(one("hospital"), one("sampled_date"), one("member_id"),
                           msvc.make_rows(many("name"), many("value"), many("unit"), many("ref"),
                                          many("sample_type")))


def _member(session: Session, user: User, raw: str) -> tuple[Optional[int], Optional[str]]:
    """返回（成员 ID, 错误）。必须从本账号的家庭成员里选一个。"""
    if not raw:
        return None, "请选择患者"
    m = session.get(FamilyMember, int(raw)) if raw.isdigit() else None
    if m is None or m.user_id != user.id:
        return None, "请重新选择患者"
    return m.id, None


def _catalog(session: Session, user_id: int) -> list[dict]:
    """录入提示用的项目目录（含本账户添加的别名和项目）。"""
    items = pipeline.visible_items(session, user_id)
    typical = load_typical_ranges(pipeline.DATA_DIR)
    aliases: dict[int, list[str]] = {}
    for a in pipeline.visible_aliases(session, user_id):
        aliases.setdefault(a.item_id, []).append(a.alias)
    return msvc.build_catalog([
        msvc.CatalogSource(it.code, it.name_cn, it.abbr or "", it.std_unit or "", it.context or "",
                           [(c.code, c.name_cn) for c in sorted(it.categories, key=lambda c: c.sort_order)],
                           aliases.get(it.id, []), it.sort_order,
                           msvc.typical_text(it.code, t.low, t.high) if (t := typical.get(it.code)) else "")
        for it in items])


def _choices(session: Session, user_id: int) -> dict:
    """项目名称和单位的输入提示（字典里的标准名称、常用单位）。"""
    items = pipeline.visible_items(session, user_id)
    units = {it.std_unit for it in items if it.std_unit}
    units |= {c.from_unit for c in session.exec(select(UnitConversion)).all()}
    return {"catalog": _catalog(session, user_id), "unit_options": sorted(units, key=str.lower)}


def _form_page(request, session, user, form, errors, report=None, status_code=200):
    rows = form.rows or [msvc.ManualRow() for _ in range(BLANK_ROWS)]
    return render(request, "manual.html", session, user, status_code=status_code, form=form, rows=rows,
                  errors=errors, report=report, sample_types=msvc.SAMPLE_TYPES, **_choices(session, user.id))


def _save(session: Session, report: Report, draft: dict, member_id: Optional[int]) -> None:
    report.draft_json = verify_draft(draft, {}, pipeline.load_verify_context(session, report.user_id))
    flag_modified(report, "draft_json")
    report.member_id = member_id
    report.status = ReportStatus.pending_review
    report.error_message = None
    session.add(report)
    session.commit()


async def _submit(request: Request, session: Session, user: User, report: Optional[Report]):
    form = await _read_form(request)
    member_id, err = _member(session, user, form.member_id)
    member = session.get(FamilyMember, member_id) if member_id else None
    # 分段的参考范围（男/女、≥60岁）按所选成员的性别和采样日年龄选默认一段
    draft, errors = msvc.build_manual_draft(form, date.today(), member.birth_date if member else None,
                                            member.gender.value if member else None)
    if err:
        errors["member"] = err
    if errors:
        return _form_page(request, session, user, form, errors, report, status_code=400)
    if report is None:
        report = Report(user_id=user.id)
        session.add(report)
        session.flush()
    _save(session, report, draft, member_id)
    return RedirectResponse(f"/reports/{report.id}/review", status_code=303)  # 保存后直接进入核对页


@router.get("/reports/manual")
def manual_new(request: Request, user: User = Depends(require_user), session: Session = Depends(get_session)):
    current = pick_current_member(request, list_members(session, user))
    form = msvc.ManualForm(member_id=str(current.id) if current else "")
    return _form_page(request, session, user, form, {})


@router.post("/reports/manual")
async def manual_create(request: Request, user: User = Depends(require_user),
                        session: Session = Depends(get_session)):
    return await _submit(request, session, user, None)


@router.get("/reports/{report_id}/manual")
def manual_edit(report_id: int, request: Request, user: User = Depends(require_user),
                session: Session = Depends(get_session)):
    report = _owned_manual(session, user, report_id)
    if report.status != ReportStatus.pending_review:
        return RedirectResponse(f"/reports/{report.id}?msg=locked_edit", status_code=303)
    return _form_page(request, session, user, msvc.form_from_draft(report.draft_json, report.member_id), {}, report)


@router.post("/reports/{report_id}/manual")
async def manual_update(report_id: int, request: Request, user: User = Depends(require_user),
                        session: Session = Depends(get_session)):
    report = _owned_manual(session, user, report_id)
    if report.status != ReportStatus.pending_review:
        return RedirectResponse(f"/reports/{report.id}?msg=locked_edit", status_code=303)
    return await _submit(request, session, user, report)
