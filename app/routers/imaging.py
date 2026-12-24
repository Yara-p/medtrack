"""影像检查（B 超、CT…）：核对页上的修改 / 删除 / 添加（HTMX），成员的影像报告时间线 /imaging。
识别在 pipeline._extract（services/imaging.py），确认提交时由 store_db 写入 ImagingExam。"""
import json
from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm.attributes import flag_modified
from sqlmodel import Session

from app.db import get_session
from app.deps import render, require_user
from app.models import Report, User
from app.routers.review import _editable, _owned
from app.services import imaging, imaging_db, imaging_trends, trends_db
from app.services import imaging_lesions as lesions_svc
from app.services import imaging_measures as measures_svc

router = APIRouter(tags=["影像检查"])


def _exams(report: Report) -> list[dict]:
    return list((report.draft_json or {}).get("imaging") or [])


def _save(session: Session, report: Report, exams: list[dict]) -> None:
    report.draft_json = {**report.draft_json, "imaging": exams}
    flag_modified(report, "draft_json")
    session.add(report)
    session.commit()


def _section(request, session, user, report, focus: Optional[int] = None):
    """重新渲染核对页的整块“影像检查”。focus = 刚改过的那一项（页面滚回它并闪一下）。"""
    resp = render(request, "_review_imaging.html", session, user, **section_ctx(report))
    if focus:
        resp.headers["HX-Trigger-After-Settle"] = json.dumps({"im-saved": {"id": focus}})
    return resp


def section_ctx(report: Report) -> dict:
    return dict(report=report, editable=_editable(report), **imaging_db.review_ctx(report))


def _exam_or_404(report: Report, exam_id: int) -> tuple[list[dict], int]:
    exams = _exams(report)
    i = imaging.find(exams, exam_id)
    if i is None or exams[i].get("removed"):
        raise HTTPException(status_code=404, detail="没有这项检查")
    return exams, i


def _editable_or_409(session: Session, user: User, report_id: int) -> Report:
    report = _owned(session, user, report_id)
    if not _editable(report):
        raise HTTPException(status_code=409, detail="这份检查单现在不能修改")
    return report


@router.get("/reports/{report_id}/review/imaging/new", response_class=HTMLResponse)
def new_form(report_id: int, request: Request, user: User = Depends(require_user),
             session: Session = Depends(get_session)):
    report = _editable_or_409(session, user, report_id)
    return render(request, "_imaging_edit.html", session, user, report=report, e=imaging.new_exam(_exams(report)),
                  form=None, errors={}, is_new=True)


@router.get("/reports/{report_id}/review/imaging/{exam_id}/edit", response_class=HTMLResponse)
def edit_form(report_id: int, exam_id: int, request: Request, user: User = Depends(require_user),
              session: Session = Depends(get_session)):
    report = _editable_or_409(session, user, report_id)
    exams, i = _exam_or_404(report, exam_id)
    return render(request, "_imaging_edit.html", session, user, report=report, e=exams[i], form=None, errors={},
                  is_new=False)


@router.get("/reports/{report_id}/review/imaging", response_class=HTMLResponse)
def section(report_id: int, request: Request, user: User = Depends(require_user),
            session: Session = Depends(get_session)):
    """“取消”修改：重新显示整块。"""
    return _section(request, session, user, _owned(session, user, report_id))


# 必须在 /{exam_id} 之前，否则 “restore” 被当成编号（422）
@router.post("/reports/{report_id}/review/imaging/restore", response_class=HTMLResponse)
def restore(report_id: int, request: Request, user: User = Depends(require_user),
            session: Session = Depends(get_session)):
    """撤销删除：恢复最近删掉的一项。"""
    report = _editable_or_409(session, user, report_id)
    exams = _exams(report)
    gone = [i for i, e in enumerate(exams) if e.get("removed")]
    if not gone:
        return _section(request, session, user, report)
    i = max(gone, key=lambda j: exams[j].get("removed_order", 0))
    exams[i] = {k: v for k, v in exams[i].items() if k not in ("removed", "removed_order")}
    _save(session, report, exams)
    return _section(request, session, user, report, exams[i]["id"])


@router.post("/reports/{report_id}/review/imaging/{exam_id}", response_class=HTMLResponse)
def save(report_id: int, exam_id: int, request: Request, title: str = Form(""), exam_date: str = Form(""),
         findings: str = Form(""), conclusion: str = Form(""),
         user: User = Depends(require_user), session: Session = Depends(get_session)):
    """exam_id = 0：添加漏掉的检查。"""
    report = _editable_or_409(session, user, report_id)
    exams = _exams(report)
    if exam_id == 0:
        exam, i = imaging.new_exam(exams), None
    else:
        exams, i = _exam_or_404(report, exam_id)
        exam = exams[i]
    errors = imaging.edit_errors(title, exam_date, findings, conclusion, date.today())
    if errors:
        resp = render(request, "_imaging_edit.html", session, user, report=report, e=exam, errors=errors,
                      form={"title": title, "exam_date": exam_date, "findings": findings, "conclusion": conclusion},
                      is_new=exam_id == 0)
        resp.headers["HX-Retarget"] = f"#im-{exam_id}" if exam_id else "#im-new-slot"
        resp.headers["HX-Reswap"] = "outerHTML" if exam_id else "innerHTML"
        return resp
    new = imaging.apply_edit(exam, title, exam_date, findings, conclusion, imaging_db.sites())
    new = lesions_svc.reverify(new, imaging_db.terms(), imaging_db.sites())  # 原文改了：病灶按新原文重新核对
    if i is None:
        exams.append(new)
    else:
        exams[i] = new
    _save(session, report, exams)
    return _section(request, session, user, report, new["id"])


@router.post("/reports/{report_id}/review/imaging/{exam_id}/delete", response_class=HTMLResponse)
def delete(report_id: int, exam_id: int, request: Request, user: User = Depends(require_user),
           session: Session = Depends(get_session)):
    report = _editable_or_409(session, user, report_id)
    exams, i = _exam_or_404(report, exam_id)
    exams[i] = {**exams[i], "removed": True,
                "removed_order": max([e.get("removed_order", 0) for e in exams] + [0]) + 1}
    _save(session, report, exams)
    return _section(request, session, user, report)


# —— 病灶 ——
def _lesion_form_ctx(report: Report, exam: dict, les: dict, form: Optional[dict], errors: dict, is_new: bool) -> dict:
    ctx = imaging_db.review_ctx(report)
    return dict(report=report, e=exam, les=les, form=form, errors=errors, is_new=is_new,
                lesion_kinds=ctx["lesion_kinds"], all_sites=ctx["all_sites"], sides=lesions_svc.SIDES)


def _lesion_or_404(exam: dict, lesion_id: int) -> int:
    i = next((j for j, x in enumerate(exam.get("lesions") or []) if x["id"] == lesion_id), None)
    if i is None:
        raise HTTPException(status_code=404, detail="没有这个病灶")
    return i


@router.get("/reports/{report_id}/review/imaging/{exam_id}/lesions/new", response_class=HTMLResponse)
def lesion_new_form(report_id: int, exam_id: int, request: Request, user: User = Depends(require_user),
                    session: Session = Depends(get_session)):
    report = _editable_or_409(session, user, report_id)
    exams, i = _exam_or_404(report, exam_id)
    return render(request, "_lesion_edit.html", session, user,
                  **_lesion_form_ctx(report, exams[i], {"id": 0}, None, {}, True))


@router.get("/reports/{report_id}/review/imaging/{exam_id}/lesions/{lesion_id}/edit", response_class=HTMLResponse)
def lesion_edit_form(report_id: int, exam_id: int, lesion_id: int, request: Request,
                     user: User = Depends(require_user), session: Session = Depends(get_session)):
    report = _editable_or_409(session, user, report_id)
    exams, i = _exam_or_404(report, exam_id)
    les = exams[i]["lesions"][_lesion_or_404(exams[i], lesion_id)]
    return render(request, "_lesion_edit.html", session, user,
                  **_lesion_form_ctx(report, exams[i], les, None, {}, False))


@router.post("/reports/{report_id}/review/imaging/{exam_id}/lesions/{lesion_id}", response_class=HTMLResponse)
async def lesion_save(report_id: int, exam_id: int, lesion_id: int, request: Request,
                      user: User = Depends(require_user), session: Session = Depends(get_session)):
    """lesion_id = 0：添加漏掉的病灶。用户填的直接采用（不对照原文）。"""
    report = _editable_or_409(session, user, report_id)
    exams, i = _exam_or_404(report, exam_id)
    exam = dict(exams[i])
    lesions = list(exam.get("lesions") or [])
    j = None if lesion_id == 0 else _lesion_or_404(exam, lesion_id)
    raw = await request.form()
    form = {k: str(raw.get(k) or "") for k in lesions_svc.EDIT_FIELDS}
    ctx = imaging_db.review_ctx(report)
    errors = lesions_svc.edit_errors(form, ctx["lesion_kinds"], [s.code for s in ctx["all_sites"]])
    if errors:
        resp = render(request, "_lesion_edit.html", session, user,
                      **_lesion_form_ctx(report, exam, lesions[j] if j is not None else {"id": 0}, form, errors,
                                         j is None))
        resp.headers["HX-Retarget"] = f"#les-slot-{exam_id}"
        resp.headers["HX-Reswap"] = "innerHTML"
        return resp
    new_id = max([x["id"] for x in lesions] + [0]) + 1
    les = lesions_svc.apply_edit(lesions[j] if j is not None else None, form, new_id, exam,
                                 imaging_db.terms(), imaging_db.sites())
    if j is None:
        lesions.append(les)
    else:
        lesions[j] = les
    exams[i] = {**exam, "lesions": lesions}
    _save(session, report, exams)
    return _section(request, session, user, report, exam_id)


@router.post("/reports/{report_id}/review/imaging/{exam_id}/lesions/{lesion_id}/delete", response_class=HTMLResponse)
def lesion_delete(report_id: int, exam_id: int, lesion_id: int, request: Request,
                  user: User = Depends(require_user), session: Session = Depends(get_session)):
    report = _editable_or_409(session, user, report_id)
    exams, i = _exam_or_404(report, exam_id)
    j = _lesion_or_404(exams[i], lesion_id)
    exams[i] = {**exams[i], "lesions": [x for k, x in enumerate(exams[i]["lesions"]) if k != j]}
    _save(session, report, exams)
    return _section(request, session, user, report, exam_id)


# —— 测量值 ——
def _measure_or_404(exam: dict, measure_id: int) -> int:
    i = next((j for j, x in enumerate(exam.get("measures") or []) if x["id"] == measure_id), None)
    if i is None:
        raise HTTPException(status_code=404, detail="没有这个测量值")
    return i


def _measure_form(request, session, user, report, exam, x, form, errors, is_new):
    return render(request, "_measure_edit.html", session, user, report=report, e=exam, x=x, form=form,
                  errors=errors, is_new=is_new, measure_defs=imaging_db.review_ctx(report)["measure_defs"])


@router.get("/reports/{report_id}/review/imaging/{exam_id}/measures/new", response_class=HTMLResponse)
def measure_new_form(report_id: int, exam_id: int, request: Request, user: User = Depends(require_user),
                     session: Session = Depends(get_session)):
    report = _editable_or_409(session, user, report_id)
    exams, i = _exam_or_404(report, exam_id)
    return _measure_form(request, session, user, report, exams[i], {"id": 0, "value": None}, None, {}, True)


@router.get("/reports/{report_id}/review/imaging/{exam_id}/measures/{measure_id}/edit", response_class=HTMLResponse)
def measure_edit_form(report_id: int, exam_id: int, measure_id: int, request: Request,
                      user: User = Depends(require_user), session: Session = Depends(get_session)):
    report = _editable_or_409(session, user, report_id)
    exams, i = _exam_or_404(report, exam_id)
    x = exams[i]["measures"][_measure_or_404(exams[i], measure_id)]
    return _measure_form(request, session, user, report, exams[i], x, None, {}, False)


@router.post("/reports/{report_id}/review/imaging/{exam_id}/measures/{measure_id}", response_class=HTMLResponse)
def measure_save(report_id: int, exam_id: int, measure_id: int, request: Request, code: str = Form(""),
                 side: str = Form(""), value: str = Form(""),
                 user: User = Depends(require_user), session: Session = Depends(get_session)):
    """measure_id = 0：添加。"""
    report = _editable_or_409(session, user, report_id)
    exams, i = _exam_or_404(report, exam_id)
    exam = dict(exams[i])
    items = list(exam.get("measures") or [])
    j = None if measure_id == 0 else _measure_or_404(exam, measure_id)
    value = value.strip().replace("，", ".")
    errors = measures_svc.edit_errors(code, side, value, imaging_db.measures())
    if errors:
        resp = _measure_form(request, session, user, report, exam, items[j] if j is not None else {"id": 0},
                             {"code": code, "side": side, "value": value}, errors, j is None)
        resp.headers["HX-Retarget"] = f"#ms-slot-{exam_id}"
        resp.headers["HX-Reswap"] = "innerHTML"
        return resp
    x = measures_svc.apply_edit(items[j] if j is not None else None, code, side, value,
                                max([m["id"] for m in items] + [0]) + 1)
    if j is None:
        items.append(x)
    else:
        items[j] = x
    exams[i] = {**exam, "measures": items}
    _save(session, report, exams)
    return _section(request, session, user, report, exam_id)


@router.post("/reports/{report_id}/review/imaging/{exam_id}/measures/{measure_id}/delete", response_class=HTMLResponse)
def measure_delete(report_id: int, exam_id: int, measure_id: int, request: Request,
                   user: User = Depends(require_user), session: Session = Depends(get_session)):
    report = _editable_or_409(session, user, report_id)
    exams, i = _exam_or_404(report, exam_id)
    j = _measure_or_404(exams[i], measure_id)
    exams[i] = {**exams[i], "measures": [x for k, x in enumerate(exams[i]["measures"]) if k != j]}
    _save(session, report, exams)
    return _section(request, session, user, report, exam_id)


# —— 成员的影像报告时间线 ——
@router.get("/imaging", response_class=HTMLResponse)
def timeline(request: Request, member: Optional[str] = Query(None), site: str = Query(""),
             session: Session = Depends(get_session), user: User = Depends(require_user)):
    m = trends_db.pick_member(request, session, user, member)
    rows = imaging_db.for_member(session, m.id) if m else []
    names = imaging_db.site_names()
    present = [s.code for s in imaging_db.sites() if any(s.code in (r.sites or []) for r in rows)]
    shown = [r for r in rows if site in (r.sites or [])] if site in present else rows
    return render(request, "imaging.html", session, user, trend_member=m, exams=shown, total=len(rows),
                  im_findings=imaging_db.findings_by_exam(session, [r.id for r in shown]),
                  im_measures=imaging_db.measures_by_exam(session, [r.id for r in shown]),
                  measure_defs=measures_svc.by_code(imaging_db.measures()),
                  site=site if site in present else "", present_sites=present, site_names=names)


@router.get("/imaging/site/{site}", response_class=HTMLResponse)
def site_compare(site: str, request: Request, member: Optional[str] = Query(None),
                 session: Session = Depends(get_session), user: User = Depends(require_user)):
    """同一部位前后对比：病灶大小、分级、测量值的趋势图，下面是历次结论（新的在上）。"""
    names = imaging_db.site_names()
    if site not in names:
        raise HTTPException(status_code=404, detail="没有这个部位")
    m = trends_db.pick_member(request, session, user, member)
    rows = [r for r in (imaging_db.for_member(session, m.id) if m else []) if site in (r.sites or [])]
    ids = [r.id for r in rows]
    findings = imaging_db.findings_by_exam(session, ids)
    meas = imaging_db.measures_by_exam(session, ids)
    defs = measures_svc.by_code(imaging_db.measures())
    charts = imaging_trends.series(
        site, [imaging_trends.ExamRow(r.id, r.report_id, r.exam_date.date().isoformat(), r.title) for r in rows],
        [imaging_trends.FindingRow(f.exam_id, f.site, f.kind, f.side, f.max_mm, f.largest, f.grade_system,
                                   f.grade_value, f.grade_num) for fs in findings.values() for f in fs],
        [imaging_trends.MeasureRow(x.exam_id, x.code, x.side, x.value) for xs in meas.values() for x in xs], defs)
    return render(request, "imaging_site.html", session, user, trend_member=m, site=site, site_name=names[site],
                  exams=rows, charts=charts, im_findings=findings, im_measures=meas, measure_defs=defs,
                  site_names=names)
