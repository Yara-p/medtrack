"""检查单：上传、上传后检查（模糊/重复）、处理状态、页面图片、删除。"""
import logging
import time
from dataclasses import dataclass
from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, RedirectResponse, Response
from sqlmodel import Session, select

from app.config import settings
from app.db import get_session
from app.deps import render, require_user
from app.enums import ReportStatus
from app.models import FamilyMember, Report, ReportImage, TestItemMaster, TestResult, User
from app.services import images as imgsvc
from app.services import pdfs as pdfsvc
from app.services import favorites_db, imaging_db, meds_db, pipeline
from app.services import custom_items_db as cdb
from app.services import store_db
from app.services import progress as progress_svc
from app.services import report_sort
from app.services import report_kind
from app.services.extraction import DRAFT_VERSION
from app.services.manual import is_manual
from app.services.ocr_layout import group_rows
from app.services.verify import VERIFY_VERSION, verify_draft
from app.services.uploads import (display_path, ensure_thumbnail, has_pdf_text, is_inside_upload_dir,
                                  load_pdf_meta, original_path, pdf_source_path, precheck, processed_path,
                                  remove_dir, remove_image_files, renumber, report_dir, save_original,
                                  save_pdf_meta, save_pdf_source, set_pdf_extract, sorted_pages)

log = logging.getLogger(__name__)
router = APIRouter(tags=["检查单"])

STATUS_LABELS = {
    ReportStatus.uploaded: "未开始处理",
    ReportStatus.processing: "处理中",
    ReportStatus.pending_review: "待确认",
    ReportStatus.confirmed: "已确认",
    ReportStatus.failed: "处理失败",
}
MESSAGES = {
    "deleted": "已删除检查单",
    "busy": "正在处理中，请稍后再操作",
    "locked_edit": "已入库的检查单不能再修改；要修改请先“撤销入库”",
    "stored": "核对成功！检查单已上传",
    "pdf_text": "这一页的文字直接取自 PDF，方向已经是正的，不需要旋转",
}


# —— 工具函数 ——
class UploadError(Exception):
    pass


@dataclass
class PdfSource:
    data: bytes
    saved_as: str = ""  # 保存后的文件名（同一个 PDF 的各页共用）


@dataclass
class ParsedPage:
    data: bytes
    ext: str
    phash: str
    pdf: Optional[PdfSource] = None
    pdf_index: int = 0
    pdf_lines: Optional[list[dict]] = None  # PDF 文字层；None = 没有，要 OCR


def _real_files(files: Optional[list[UploadFile]]) -> list[UploadFile]:
    """空的文件框也会提交一个没有文件名的项，过滤掉。"""
    return [f for f in (files or []) if getattr(f, "filename", "")]


def _read(f: UploadFile, label: str) -> bytes:
    limit = settings.max_upload_mb * 1024 * 1024
    data = f.file.read(limit + 1)
    if len(data) > limit:
        raise UploadError(f"{label}超过 {settings.max_upload_mb} MB")
    return data


def _parse(f: UploadFile, label: str) -> ParsedPage:
    return _parse_image(_read(f, label), label)


def _parse_image(data: bytes, label: str) -> ParsedPage:
    try:
        loaded = imgsvc.load_image(data)
    except imgsvc.InvalidImage as e:
        raise UploadError(f"{label}：{e}") from e
    try:
        # 只保留字节和哈希，解码后的大图立即释放（10 页原图同时解码会占几百 MB 内存）
        return ParsedPage(data, loaded.ext, imgsvc.phash_hex(loaded.image))
    finally:
        loaded.image.close()


def _parse_pdf(data: bytes, name: str, room: int) -> list[ParsedPage]:
    """PDF 按页渲染，有文字层的页带上文字和坐标。room：还能放几页。"""
    label = f"PDF“{name}”" if name else "PDF 文件"
    try:
        doc = pdfsvc.open_pdf(data)
    except pdfsvc.InvalidPdf as e:
        raise UploadError(f"{label}：{e}") from e
    try:
        n = len(doc)
        if n > room:
            raise UploadError(f"一份检查单最多 {settings.max_pdf_pages} 页（{label}有 {n} 页）")
        src, out = PdfSource(data), []
        for i in range(n):
            page = pdfsvc.extract_page(doc, i)
            try:
                out.append(ParsedPage(pdfsvc.to_png(page.image), "png", imgsvc.phash_hex(page.image),
                                      src, i, page.lines))
            finally:
                page.image.close()
            if page.problem:
                log.info("%s 第 %s 页不用文字层：%s", label, i + 1, page.problem)
        return out
    finally:
        doc.close()


def _parse_files(files: list[UploadFile], first_page_no: int, photos_before: int = 0) -> list[ParsedPage]:
    """照片和 PDF 可以混在一起，PDF 按它在列表中的位置展开成多页。
    照片最多 max_pages 张；含 PDF 时合计最多 max_pdf_pages 页。photos_before：报告里已有几张照片。"""
    out: list[ParsedPage] = []
    photos = photos_before
    for f in files:
        no = first_page_no + len(out)
        data = _read(f, f"第 {no} 个文件")
        if pdfsvc.is_pdf(data):
            out += _parse_pdf(data, f.filename or "", settings.max_pdf_pages - (first_page_no - 1) - len(out))
        else:
            photos += 1
            if photos > settings.max_pages or no > settings.max_pdf_pages:
                raise UploadError(f"一份检查单最多 {settings.max_pages} 张照片")
            out.append(_parse_image(data, f"第 {no} 页"))
    return out


def _add_pages(session: Session, report: Report, pages: list[ParsedPage], first_page_no: int) -> None:
    for n, p in enumerate(pages, first_page_no):
        img = ReportImage(report_id=report.id, page_no=n, file_path="", image_hash=p.phash)
        session.add(img)
        session.flush()  # 拿到 id 作为文件名
        save_original(report, img, p.data, p.ext)
        if p.pdf is not None:
            if not p.pdf.saved_as:
                p.pdf.saved_as = save_pdf_source(report, img.id, p.pdf.data)
            save_pdf_meta(img, p.pdf.saved_as, p.pdf_index, p.pdf_lines)
        session.add(img)


def _owned_report(session: Session, user: User, report_id: int) -> Report:
    r = session.get(Report, report_id)
    if r is None or r.user_id != user.id:
        raise HTTPException(status_code=404, detail="没有这份检查单")
    return r


def _owned_page(session: Session, user: User, report_id: int, image_id: int) -> tuple[Report, ReportImage]:
    r = _owned_report(session, user, report_id)
    img = session.get(ReportImage, image_id)
    if img is None or img.report_id != r.id:
        raise HTTPException(status_code=404, detail="没有这一页")
    return r, img


def img_url(img: ReportImage, kind: str = "display") -> str:
    """带版本号的图片地址：文件改变（旋转、重拍）后浏览器不会显示旧缓存。"""
    p = original_path(img) if kind == "orig" else display_path(img)
    v = p.stat().st_mtime_ns if p.exists() else 0
    return f"/reports/{img.report_id}/pages/{img.id}/image?kind={kind}&v={v}"


def _redirect(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


def _check_url(report: Report, error: str = "") -> str:
    return f"/reports/{report.id}/check" + (f"?error={quote(error)}" if error else "")


def _start(session: Session, report: Report, background: BackgroundTasks) -> RedirectResponse:
    pipeline.mark_started(session, report)
    background.add_task(pipeline.process_report, report.id)
    return _redirect(f"/reports/{report.id}")


def _delete_report(session: Session, report: Report) -> None:
    folder = report_dir(report)
    for img in list(report.images):
        session.delete(img)
    session.delete(report)
    session.commit()
    remove_dir(folder)


def _page(request, name, session, user, status_code=200, **ctx):
    return render(request, name, session, user, status_code=status_code,
                  status_labels=STATUS_LABELS, img_url=img_url, max_pages=settings.max_pages,
                  max_pdf_pages=settings.max_pdf_pages,
                  max_mb=settings.max_upload_mb, **ctx)


# —— 上传 ——
@router.get("/upload")
def upload_page(request: Request, user: User = Depends(require_user), session: Session = Depends(get_session)):
    return _page(request, "upload.html", session, user, error="", member_id="")


@router.post("/upload")
def upload(request: Request, background: BackgroundTasks,
           pages: Optional[list[UploadFile]] = File(None), member_id: str = Form(""),
           user: User = Depends(require_user), session: Session = Depends(get_session)):
    def fail(msg: str):
        return _page(request, "upload.html", session, user, status_code=400, error=msg, member_id=member_id)

    # 上传前先选患者（必须是本账号的家庭成员）
    member = session.get(FamilyMember, int(member_id)) if member_id.isdigit() else None
    if member is None or member.user_id != user.id:
        return fail("请选择患者")
    files = _real_files(pages)
    if not files:
        return fail("请先拍照、选择照片或 PDF")
    if len(files) > settings.max_pdf_pages:
        return fail(f"一份检查单最多 {settings.max_pdf_pages} 页")
    try:
        parsed = _parse_files(files, 1)
    except UploadError as e:
        return fail(str(e))

    report = Report(user_id=user.id, member_id=member.id, status=ReportStatus.uploaded)
    session.add(report)
    session.flush()
    folder = report_dir(report)
    try:
        _add_pages(session, report, parsed, 1)
        session.commit()
    except Exception:
        session.rollback()
        remove_dir(folder)
        raise

    session.refresh(report)
    pipeline.prepare_pages(sorted_pages(report))  # 立刻转正方向，之后看到的都是正的图
    if any(c.has_warning for c in precheck(session, report)):
        return _redirect(_check_url(report))
    return _start(session, report, background)


# —— 上传后检查：重拍、删除、添加页 ——
@router.get("/reports/{report_id}/check")
def check_page(report_id: int, request: Request, error: str = "",
               user: User = Depends(require_user), session: Session = Depends(get_session)):
    report = _owned_report(session, user, report_id)
    if report.status not in pipeline.CAN_START or not report.images:  # 手动录入的没有图片
        return _redirect(f"/reports/{report.id}")
    checks = precheck(session, report)
    return _page(request, "upload_check.html", session, user, report=report, checks=checks,
                 any_warning=any(c.has_warning for c in checks), error=error,
                 blur_threshold=settings.blur_threshold)


@router.post("/reports/{report_id}/pages/{image_id}/replace")
def replace_page(report_id: int, image_id: int, file: Optional[list[UploadFile]] = File(None),
                 user: User = Depends(require_user), session: Session = Depends(get_session)):
    report, img = _owned_page(session, user, report_id, image_id)
    if report.status not in pipeline.CAN_START:
        return _redirect(f"/reports/{report.id}")
    files = _real_files(file)
    if not files:
        return _redirect(_check_url(report, "请先拍照或选择照片"))
    try:
        p = _parse(files[0], f"第 {img.page_no} 页")
    except UploadError as e:
        return _redirect(_check_url(report, str(e)))
    remove_image_files(img)
    save_original(report, img, p.data, p.ext)
    img.image_hash, img.width, img.height = p.phash, None, None
    session.add(img)
    session.commit()
    pipeline.prepare_pages([img])
    return _redirect(_check_url(report) + f"#page-{img.id}")


@router.post("/reports/{report_id}/pages/add")
def add_pages(report_id: int, file: Optional[list[UploadFile]] = File(None),
              user: User = Depends(require_user), session: Session = Depends(get_session)):
    report = _owned_report(session, user, report_id)
    if report.status not in pipeline.CAN_START:
        return _redirect(f"/reports/{report.id}")
    files = _real_files(file)
    n = len(report.images)
    if not files:
        return _redirect(_check_url(report, "请先拍照、选择照片或 PDF"))
    if n + len(files) > settings.max_pdf_pages:
        return _redirect(_check_url(report, f"一份检查单最多 {settings.max_pdf_pages} 页"))
    try:
        parsed = _parse_files(files, n + 1, sum(load_pdf_meta(i) is None for i in report.images))
    except UploadError as e:
        return _redirect(_check_url(report, str(e)))
    _add_pages(session, report, parsed, n + 1)
    session.commit()
    session.refresh(report)
    pipeline.prepare_pages(sorted_pages(report))
    return _redirect(_check_url(report))


@router.post("/reports/{report_id}/pages/{image_id}/delete")
def delete_page(report_id: int, image_id: int,
                user: User = Depends(require_user), session: Session = Depends(get_session)):
    report, img = _owned_page(session, user, report_id, image_id)
    if report.status not in pipeline.CAN_START:
        return _redirect(f"/reports/{report.id}")
    if len(report.images) <= 1:
        _delete_report(session, report)
        return _redirect("/upload")
    remove_image_files(img)
    session.delete(img)
    session.commit()
    session.refresh(report)
    renumber(report)
    session.commit()
    return _redirect(_check_url(report))


@router.post("/reports/{report_id}/start")
def start(report_id: int, background: BackgroundTasks,
          user: User = Depends(require_user), session: Session = Depends(get_session)):
    report = _owned_report(session, user, report_id)
    if report.status not in pipeline.CAN_START or not report.images:
        return _redirect(f"/reports/{report.id}")
    return _start(session, report, background)


# —— 列表、详情、处理状态 ——
@router.get("/reports")
def report_list(request: Request, msg: str = "", sort: str = "", kind: str = "", user: User = Depends(require_user),
                session: Session = Depends(get_session)):
    sort = report_sort.clean_sort(sort)
    kind = report_kind.clean_filter(kind)  # 全部 / 化验 / 影像（体检报告两种都有，两边都列出）
    reports = report_sort.sort_reports(session.exec(select(Report).where(Report.user_id == user.id)).all(), sort)
    kinds = {r.id: report_kind.kind_of(r.draft_json) for r in reports}
    has_imaging = any(k in (report_kind.IMAGING, report_kind.BOTH) for k in kinds.values())
    reports = [r for r in reports if report_kind.matches(kinds[r.id], kind)]
    rows = [(r, sorted_pages(r), report_sort.sampled_date(r)) for r in reports]
    # 删除确认框里说明：这份检查单新建的、别处没用到的指标也会一起删除
    unused = {r.id: len(cdb.unused_items(session, user.id, r)) for r in reports}
    return _page(request, "reports.html", session, user, rows=rows, unused=unused, sort=sort, kind=kind,
                 kinds=kinds, kind_labels=report_kind.LABELS, kind_filters=report_kind.FILTERS,
                 has_imaging=has_imaging, imaging_titles={r.id: report_kind.imaging_title(r.draft_json)
                                                          for r in reports if kinds[r.id] == report_kind.IMAGING},
                 message=MESSAGES.get(msg, ""))


@router.get("/reports/{report_id}")
def report_detail(report_id: int, request: Request, msg: str = "",
                  user: User = Depends(require_user), session: Session = Depends(get_session)):
    report = _owned_report(session, user, report_id)
    if report.status == ReportStatus.uploaded:
        return _redirect(_check_url(report))
    if msg == "stored":
        meds_db.start_prompt(session, report)
    pages = sorted_pages(report)
    processed = {p.id for p in pages if processed_path(p).exists()}
    ocr_rows = {p.id: group_rows(p.ocr_json) for p in pages if p.ocr_json}
    ocr_conf = {ln["line_id"]: ln["confidence"] for p in pages for ln in (p.ocr_json or [])}
    draft = report.draft_json if (report.draft_json or {}).get("version") == DRAFT_VERSION else None
    if draft and draft.get("verified") != VERIFY_VERSION and report.status == ReportStatus.pending_review:
        # 第 7a 步之前提取的草稿：显示时临时核对一次（不保存；重新识别后会正式保存）
        draft = verify_draft(draft, ocr_rows, pipeline.load_verify_context(session, report.user_id), ocr_conf)
    stored_rows = session.exec(select(TestResult, TestItemMaster).join(TestItemMaster)
                               .where(TestResult.report_id == report.id).order_by(TestResult.id)).all()         if report.status == ReportStatus.confirmed else []
    # 注意：不要用 items / keys / values 作为模板变量名（会和 dict 方法冲突）
    return _page(request, "report_detail.html", session, user, report=report, pages=pages,
                 processed=processed, total=len(pages), **_progress(report, pages),
                 pdf_pages={p.id: m for p in pages if (m := load_pdf_meta(p)) is not None},
                 manual=is_manual(report.draft_json),
                 **_page_kinds(report),
                 draft_meta=draft["meta"] if draft else None, draft_rows=draft["items"] if draft else [],
                 needs_count=sum(1 for it in (draft or {}).get("items", []) if it.get("status") in ("red", "yellow")
                                 and not it.get("checked")),
                 stored_rows=stored_rows, stored=(report.draft_json or {}).get("stored"),
                 base_names=_base_names(session, [it for _, it in stored_rows]),
                 fav_codes=favorites_db.codes(session, report.member_id) if stored_rows else set(),
                 med_prompt=meds_db.prompt_ctx(session, report),
                 imaging_rows=imaging_db.for_report(session, report.id) if report.status == ReportStatus.confirmed else [],
                 im_findings=imaging_db.findings_by_exam(session, [x.id for x in imaging_db.for_report(session, report.id)]),
                 im_measures=imaging_db.measures_by_exam(session, [x.id for x in imaging_db.for_report(session, report.id)]),
                 measure_defs=imaging_db.measures_svc.by_code(imaging_db.measures()),
                 imaging_count=sum(not e.get("removed") for e in (draft or {}).get("imaging") or []),
                 site_names=imaging_db.site_names(),
                 just_stored=msg == "stored" and report.status == ReportStatus.confirmed,
                 message=MESSAGES.get(msg, ""))


def _page_kinds(report: Report) -> dict:
    """PDF 各页“提取/不提取”的判断（draft_json["pages"]），以及不提取的页 ID。"""
    kinds = {int(k): v for k, v in ((report.draft_json or {}).get("pages") or {}).items()}
    return {"page_kinds": kinds, "skipped_ids": {k for k, v in kinds.items() if not v.get("extract", True)}}


def _base_names(session: Session, items: list[TestItemMaster]) -> dict[int, str]:
    """自己新增的单位（自建项目）→ 原来字典项目的名称：页面上显示字典项目名，单位列显示新单位。"""
    ids = {it.base_item_id for it in items if it.base_item_id}
    bases = {b.id: b.name_cn for b in session.exec(select(TestItemMaster).where(TestItemMaster.id.in_(ids))).all()} if ids else {}
    return {it.id: bases[it.base_item_id] for it in items if it.base_item_id in bases}


def _progress(report: Report, pages: list[ReportImage]) -> dict:
    """处理进度：已识别（OCR）几页、已提取（LLM）几页，加上进度条（百分比、还要多久）。"""
    extracted = len((report.draft_json or {}).get("extracted", []))
    done = sum(p.ocr_json is not None for p in pages)
    t = pipeline.timing.get(report.id) or {}
    prog = progress_svc.estimate(len(pages), done, extracted, started=t.get("started"),
                                 ocr_ended=t.get("ocr_ended"), now=time.monotonic())
    # 没有计时、一页都没做、而且识别锁被占着 → 前面还有别的检查单在识别
    queued = not t and not done and not extracted and pipeline._lock.locked()
    return {"done": done, "extracted": extracted, "prog": prog, "queued": queued}


@router.get("/reports/{report_id}/status")
def report_status(report_id: int, request: Request,
                  user: User = Depends(require_user), session: Session = Depends(get_session)):
    """HTMX 每 2 秒请求一次。提取完成直接进入核对页；其他结果（失败等）让页面整体刷新。"""
    report = _owned_report(session, user, report_id)
    if report.status == ReportStatus.pending_review:
        return Response(status_code=200, headers={"HX-Redirect": f"/reports/{report.id}/review"})
    if report.status != ReportStatus.processing:
        return Response(status_code=200, headers={"HX-Refresh": "true"})
    pages = sorted_pages(report)
    return _page(request, "_report_status.html", session, user, report=report, total=len(pages),
                 **_progress(report, pages))


# —— 图片 ——
@router.get("/reports/{report_id}/pages/{image_id}/image")
def page_image(report_id: int, image_id: int, kind: str = "display",
               user: User = Depends(require_user), session: Session = Depends(get_session)):
    """检查单是隐私数据，图片不放在 /static 下，必须登录且属于本账户才能查看。"""
    _, img = _owned_page(session, user, report_id, image_id)
    if not img.file_path:
        raise HTTPException(status_code=404)
    if kind == "orig":
        path = original_path(img)
    elif kind == "thumb":
        try:
            path = ensure_thumbnail(img)
        except (OSError, ValueError):
            path = display_path(img)
    else:
        path = display_path(img)
    if not path.exists() or not is_inside_upload_dir(path):
        raise HTTPException(status_code=404)
    return FileResponse(path, headers={"Cache-Control": "private, max-age=31536000"})


@router.get("/reports/{report_id}/pages/{image_id}/pdf")
def page_pdf(report_id: int, image_id: int,
             user: User = Depends(require_user), session: Session = Depends(get_session)):
    """这一页所属的 PDF 原件（同样要登录且属于本账户）。"""
    _, img = _owned_page(session, user, report_id, image_id)
    path = pdf_source_path(img)
    if path is None or not path.exists() or not is_inside_upload_dir(path):
        raise HTTPException(status_code=404)
    return FileResponse(path, media_type="application/pdf",
                        headers={"Cache-Control": "private, max-age=3600",
                                 "Content-Disposition": "inline"})


@router.post("/reports/{report_id}/pages/{image_id}/extract")
def set_page_extract(report_id: int, image_id: int, background: BackgroundTasks, extract: str = Form(""),
                     user: User = Depends(require_user), session: Session = Depends(get_session)):
    """用户纠正 PDF 某一页要不要提取（体检报告的小结、影像页默认不提取），然后只重新提取这一页。"""
    report, img = _owned_page(session, user, report_id, image_id)
    if report.status == ReportStatus.confirmed:
        return _redirect(f"/reports/{report.id}?msg=locked_edit")
    if report.status != ReportStatus.pending_review or img.ocr_json is None:
        return _redirect(f"/reports/{report.id}?msg=busy")
    if load_pdf_meta(img) is None or extract not in ("0", "1"):
        raise HTTPException(status_code=400)
    set_pdf_extract(img, extract == "1")
    pipeline.mark_reextract(session, report)
    background.add_task(pipeline.reextract_page, report.id, img.id)
    return _redirect(f"/reports/{report.id}")


@router.post("/reports/{report_id}/pages/{image_id}/rotate")
def rotate_page(report_id: int, image_id: int, background: BackgroundTasks,
                user: User = Depends(require_user), session: Session = Depends(get_session)):
    """手动顺时针旋转 90°（只改预处理后的图，原图不动）。已识别过的页要重新识别，否则文字框位置不对。"""
    report, img = _owned_page(session, user, report_id, image_id)
    p = processed_path(img)
    if report.status == ReportStatus.confirmed:
        return _redirect(f"/reports/{report.id}?msg=locked_edit")
    if report.status == ReportStatus.processing or not p.exists():
        return _redirect(f"/reports/{report.id}?msg=busy")
    if has_pdf_text(img):  # 旋转后文字层的坐标就对不上了
        return _redirect(f"/reports/{report.id}?msg=pdf_text")
    rotated = imgsvc.rotate_clockwise(imgsvc.read_bgr(p))
    imgsvc.write_jpeg(rotated, p)
    img.height, img.width = rotated.shape[:2]
    session.add(img)
    session.commit()
    if img.ocr_json is not None:
        pipeline.mark_reocr(session, report, img)
        background.add_task(pipeline.reocr_page, report.id, img.id)
        return _redirect(f"/reports/{report.id}")
    return _redirect(f"/reports/{report.id}#page-{img.id}")


@router.post("/reports/{report_id}/delete")
def delete_report(report_id: int, sort: str = Form(""), kind: str = Form(""), user: User = Depends(require_user),
                  session: Session = Depends(get_session)):
    report = _owned_report(session, user, report_id)
    if report.status == ReportStatus.processing:
        return _redirect(f"/reports/{report.id}?msg=busy")
    unused = cdb.unused_items(session, user.id, report)  # 这份检查单新建、别处没用到的指标：一起删
    if report.status == ReportStatus.confirmed:  # 同时删除入库的结果（它替换掉的旧结果恢复回去）
        store_db.remove_results(session, report)
    for it in unused:
        cdb.delete(session, user.id, it)
    _delete_report(session, report)
    sort = report_sort.clean_sort(sort)  # 列表上删除后回到同样的排序和筛选
    kind = report_kind.clean_filter(kind)
    return _redirect("/reports?msg=deleted" + ("" if sort == report_sort.DEFAULT_SORT else f"&sort={sort}")
                     + (f"&kind={kind}" if kind else ""))
