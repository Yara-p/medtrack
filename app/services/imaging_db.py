"""影像检查的数据库部分：确认提交时写入 ImagingExam、撤销 / 删除时删掉、成员的影像报告时间线。纯逻辑在 imaging.py。"""
from __future__ import annotations

from datetime import datetime
from functools import lru_cache
from typing import Optional

from sqlmodel import Session, select

from app.config import BASE_DIR
from app.models import ImagingExam, ImagingFinding, ImagingMeasure, Report
from app.services import imaging
from app.services import imaging_lesions as lesions_svc
from app.services import imaging_measures as measures_svc

DATA_DIR = BASE_DIR / "data"


def sites() -> list[imaging.Site]:
    """部位关键词表（按文件修改时间缓存，Excel 里改了不用重启）。"""
    return _sites((DATA_DIR / imaging.SITES_FILE).stat().st_mtime_ns)


@lru_cache(maxsize=2)
def _sites(_mtime: int) -> list[imaging.Site]:
    return imaging.load_sites(DATA_DIR)


def terms() -> lesions_svc.Terms:
    """病灶词表（同样按修改时间缓存）。"""
    return _terms((DATA_DIR / lesions_svc.TERMS_FILE).stat().st_mtime_ns)


@lru_cache(maxsize=2)
def _terms(_mtime: int) -> lesions_svc.Terms:
    return lesions_svc.load_terms(DATA_DIR)


def measures() -> list[measures_svc.Measure]:
    return _measures((DATA_DIR / measures_svc.MEASURES_FILE).stat().st_mtime_ns)


@lru_cache(maxsize=2)
def _measures(_mtime: int) -> list[measures_svc.Measure]:
    return measures_svc.load_measures(DATA_DIR)


def site_names() -> dict[str, str]:
    return {s.code: s.name for s in sites()}


def review_ctx(report: Report) -> dict:
    """核对页“影像检查”这一块的变量（review.html 首次渲染、HTMX 局部刷新都用）。"""
    all_exams = list((report.draft_json or {}).get("imaging") or [])
    exams = imaging.visible(all_exams)
    by_line = {ln["line_id"]: (p.id, ln["bbox"]) for p in report.images for ln in (p.ocr_json or [])}
    boxes = {e["id"]: [by_line[i][1] for i in e.get("line_ids") or []  # 框只画在检查的第一页上
                       if i in by_line and by_line[i][0] == e.get("image_id")] for e in exams}
    return dict(exams=exams, im_boxes=boxes, im_removed=len(all_exams) - len(exams), site_names=site_names(),
                lesion_kinds=[k for k, _ in terms().lesions] + [lesions_svc.OTHER], all_sites=sites(),
                measure_defs=measures_svc.by_code(measures()))


def write(session: Session, report: Report, exams: list[dict], sampled_at: datetime,
          hospital: Optional[str]) -> dict:
    """写入核对过的影像检查（不提交）。同一位成员同一天已有同样的检查（名称 + 结论相同）就不重复保存。
    返回 {"inserted": n, "skipped_same": [检查名称…]}。"""
    existing = {imaging.same_key(e.exam_date.date().isoformat(), e.title, e.findings, e.conclusion)
                for e in session.exec(select(ImagingExam).where(ImagingExam.member_id == report.member_id,
                                                                ImagingExam.report_id != report.id)).all()}
    inserted, skipped = 0, []
    for e in imaging.visible(exams):
        day = datetime.fromisoformat(e["exam_date"]) if e.get("exam_date") else sampled_at
        key = imaging.same_key(day.date().isoformat(), e.get("title", ""), e.get("findings", ""),
                               e.get("conclusion", ""))
        if key in existing:
            skipped.append(e.get("title") or "影像检查")
            continue
        existing.add(key)
        row = ImagingExam(user_id=report.user_id, report_id=report.id, member_id=report.member_id,
                          exam_date=day, hospital_name=hospital or None, modality=e.get("modality") or "其他",
                          sites=list(e.get("sites") or []), title=(e.get("title") or "")[:128],
                          findings=e.get("findings") or "", conclusion=e.get("conclusion") or "",
                          image_id=e.get("image_id"), line_ids=list(e.get("line_ids") or []),
                          was_edited=bool(e.get("edited") or e.get("added")))
        session.add(row)
        session.flush()
        for les in e.get("lesions") or []:
            session.add(_finding(row, les))
        for x in e.get("measures") or []:
            session.add(ImagingMeasure(exam_id=row.id, member_id=row.member_id, exam_date=row.exam_date,
                                       code=x["code"], side=x.get("side") or "", value=float(x["value"]),
                                       value_raw=(x.get("value_raw") or "")[:200], quote=x.get("quote") or "",
                                       source=x.get("source") or "", was_edited=bool(x.get("edited"))))
        inserted += 1
    return {"inserted": inserted, "skipped_same": skipped}


def _finding(exam: ImagingExam, les: dict) -> ImagingFinding:
    cut = lambda k: (les.get(k) or "")[:200]  # noqa: E731
    dims = [float(d) for d in les.get("size_mm") or []]
    return ImagingFinding(exam_id=exam.id, member_id=exam.member_id, exam_date=exam.exam_date,
                          site=les.get("site") or "", kind=les.get("kind") or "", side=les.get("side") or "",
                          name=cut("name"), location=cut("location"), count=cut("count"), size_raw=cut("size"),
                          size_mm=dims, max_mm=max(dims) if dims else None, largest=bool(les.get("largest")),
                          echo=cut("echo"), margin=cut("margin"), shape=cut("shape"),
                          calcification=cut("calcification"), blood_flow=cut("blood_flow"), grade_raw=cut("grade"),
                          grade_system=les.get("grade_system") or "", grade_value=les.get("grade_value") or "",
                          grade_num=les.get("grade_num"), quote=les.get("quote") or "",
                          was_edited=bool(les.get("edited") or les.get("added")))


def remove(session: Session, report: Report) -> int:
    """删掉这份报告入库的影像检查和它们的病灶（不提交）。"""
    rows = session.exec(select(ImagingExam).where(ImagingExam.report_id == report.id)).all()
    ids = [r.id for r in rows]
    for model in (ImagingFinding, ImagingMeasure) if ids else ():
        for f in session.exec(select(model).where(model.exam_id.in_(ids))).all():
            session.delete(f)
    session.flush()  # 外键：先删病灶
    for r in rows:
        session.delete(r)
    return len(rows)


def measures_by_exam(session: Session, exam_ids: list[int]) -> dict[int, list[ImagingMeasure]]:
    out: dict[int, list[ImagingMeasure]] = {}
    if exam_ids:
        for m in session.exec(select(ImagingMeasure).where(ImagingMeasure.exam_id.in_(exam_ids))
                              .order_by(ImagingMeasure.id)).all():
            out.setdefault(m.exam_id, []).append(m)
    return out


def findings_by_exam(session: Session, exam_ids: list[int]) -> dict[int, list[ImagingFinding]]:
    out: dict[int, list[ImagingFinding]] = {}
    if exam_ids:
        for f in session.exec(select(ImagingFinding).where(ImagingFinding.exam_id.in_(exam_ids))
                               .order_by(ImagingFinding.id)).all():
            out.setdefault(f.exam_id, []).append(f)
    return out


def for_report(session: Session, report_id: int) -> list[ImagingExam]:
    return list(session.exec(select(ImagingExam).where(ImagingExam.report_id == report_id)
                             .order_by(ImagingExam.id)).all())


def for_member(session: Session, member_id: int) -> list[ImagingExam]:
    """时间线：新的在上。"""
    return list(session.exec(select(ImagingExam).where(ImagingExam.member_id == member_id)
                             .order_by(ImagingExam.exam_date.desc(), ImagingExam.id)).all())


def count_for_member(session: Session, member_id: Optional[int]) -> int:
    return len(for_member(session, member_id)) if member_id else 0
