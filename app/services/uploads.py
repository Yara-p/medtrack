"""检查单图片的存放位置，以及上传后的检查（模糊、重复）。

目录结构：uploads/<用户ID>/<报告ID>/
    img<图片ID>_orig.<扩展名>  原图，原样保存，不做任何修改
    img<图片ID>.jpg            预处理后的图（OCR 和确认页都用这张）
    img<图片ID>_thumb.jpg      缩略图，按需生成
    img<图片ID>_pdf.json       来自 PDF 的页：{"source": PDF 文件名, "page_index", "lines": 文字层或 null,
                               "extract": 用户纠正的“提取/不提取”（没纠正过就没有这个键）}
    src<图片ID>.pdf            上传的 PDF 原件（以它第一页的图片 ID 命名）
文件名用图片 ID 而不是页码，删页、调整顺序时不用改名。
来自 PDF 的页，“原图”是 PDF 这一页的渲染图（PNG）。
"""
import json
import shutil
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional

from sqlmodel import Session, select

from app.config import settings
from app.models import Report, ReportImage
from app.services import images as imgsvc


# —— 路径 ——
def report_dir(report: Report) -> Path:
    return settings.upload_dir / str(report.user_id) / str(report.id)


def original_path(img: ReportImage) -> Path:
    return settings.upload_dir / img.file_path


def processed_path(img: ReportImage) -> Path:
    return original_path(img).with_name(f"img{img.id}.jpg")


def prepared_path(img: ReportImage) -> Path:
    """上传时就做好的预处理 + 转正方向的图（重新处理时保留，换页/删页时删除）。"""
    return original_path(img).with_name(f"img{img.id}_prep.jpg")


def is_prepared(img: ReportImage) -> bool:
    """已在上传时预处理并转正，而且原图之后没有换过。"""
    if not img.file_path:
        return False
    p, o = prepared_path(img), original_path(img)
    return p.exists() and o.exists() and p.stat().st_mtime_ns >= o.stat().st_mtime_ns


def thumb_path(img: ReportImage) -> Path:
    return original_path(img).with_name(f"img{img.id}_thumb.jpg")


def pdf_meta_path(img: ReportImage) -> Path:
    return original_path(img).with_name(f"img{img.id}_pdf.json")


def display_path(img: ReportImage) -> Path:
    """有处理结果就显示处理后的图，其次是上传时转正的图，否则显示原图。"""
    for p in (processed_path(img), prepared_path(img)):
        if p.exists():
            return p
    return original_path(img)


def is_inside_upload_dir(path: Path) -> bool:
    return path.resolve().is_relative_to(settings.upload_dir.resolve())


# —— 文件操作 ——
def save_original(report: Report, img: ReportImage, data: bytes, ext: str) -> None:
    """img 需要已有 id（先 flush）。"""
    d = report_dir(report)
    d.mkdir(parents=True, exist_ok=True)
    name = f"img{img.id}_orig.{ext}"
    (d / name).write_bytes(data)
    img.file_path = f"{report.user_id}/{report.id}/{name}"


def save_pdf_source(report: Report, first_image_id: int, data: bytes) -> str:
    d = report_dir(report)
    d.mkdir(parents=True, exist_ok=True)
    name = f"src{first_image_id}.pdf"
    (d / name).write_bytes(data)
    return name


def save_pdf_meta(img: ReportImage, source: str, page_index: int, lines: Optional[list[dict]]) -> None:
    """img 的原图已保存。lines：PDF 文字层（None = 没有可用文字层，要 OCR）。"""
    meta = {"source": source, "page_index": page_index, "lines": lines}
    pdf_meta_path(img).write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")


def load_pdf_meta(img: ReportImage) -> Optional[dict]:
    """不是来自 PDF 的页返回 None。"""
    if not img.file_path:
        return None
    p = pdf_meta_path(img)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def set_pdf_extract(img: ReportImage, extract: bool) -> None:
    """用户纠正“这一页要不要提取”，记在附带文件里（重新处理时保留）。"""
    meta = load_pdf_meta(img)
    if meta is None:
        raise ValueError("不是 PDF 的页")
    meta["extract"] = extract
    pdf_meta_path(img).write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")


def has_pdf_text(img: ReportImage) -> bool:
    meta = load_pdf_meta(img)
    return bool(meta and meta.get("lines") is not None)


def pdf_source_path(img: ReportImage) -> Optional[Path]:
    meta = load_pdf_meta(img)
    if not meta or not meta.get("source"):
        return None
    return original_path(img).with_name(Path(meta["source"]).name)


def remove_derived_files(img: ReportImage) -> None:
    """删除预处理图和缩略图（重新处理前调用）。"""
    if img.file_path:
        processed_path(img).unlink(missing_ok=True)
        thumb_path(img).unlink(missing_ok=True)


def remove_image_files(img: ReportImage) -> None:
    if img.file_path:
        remove_derived_files(img)
        prepared_path(img).unlink(missing_ok=True)
        pdf_meta_path(img).unlink(missing_ok=True)
        original_path(img).unlink(missing_ok=True)


def remove_dir(path: Path) -> None:
    shutil.rmtree(path, ignore_errors=True)


def ensure_thumbnail(img: ReportImage) -> Path:
    src, dst = display_path(img), thumb_path(img)
    if not dst.exists() or dst.stat().st_mtime_ns < src.stat().st_mtime_ns:
        imgsvc.make_thumbnail(src, dst)
    return dst


def sorted_pages(report: Report) -> list[ReportImage]:
    return sorted(report.images, key=lambda i: (i.page_no, i.id))


def renumber(report: Report) -> None:
    for n, img in enumerate(sorted_pages(report), 1):
        img.page_no = n


# —— 上传后检查 ——
@dataclass
class DuplicateHit:
    report_id: int
    page_no: int
    created_at: datetime
    distance: int


@dataclass
class PageCheck:
    image: ReportImage
    blur_score: float | None = None
    blurry: bool = False
    unreadable: bool = False
    duplicates: list[DuplicateHit] = field(default_factory=list)  # 与本账户其他报告相似
    same_as_pages: list[int] = field(default_factory=list)        # 与本报告其他页相似

    @property
    def has_warning(self) -> bool:
        return self.blurry or self.unreadable or bool(self.duplicates) or bool(self.same_as_pages)


def precheck(session: Session, report: Report) -> list[PageCheck]:
    """逐页检查模糊和重复。只和同一账户的图片比较。

    感知哈希主要能拦住“同一张照片传了两次”；同一张纸重新拍一次，角度光线不同，往往拦不住，
    同一家医院不同日期的报告版式相同，也可能被误判为相似。所以这里只提示，不阻止，
    第 9 步入库时还会按 成员+项目+采样时间+结果 做数据去重。
    """
    pages = sorted_pages(report)
    rows = session.exec(
        select(ReportImage, Report)
        .join(Report, ReportImage.report_id == Report.id)
        .where(Report.user_id == report.user_id, Report.id != report.id)
    ).all()
    others = [((r.id, ri.page_no, r.created_at), ri.image_hash) for ri, r in rows]
    limit = settings.dup_hash_distance

    checks = []
    for img in pages:
        c = PageCheck(img)
        try:
            if not has_pdf_text(img):  # PDF 文字层的页不需要清晰度检查
                loaded = imgsvc.load_image(original_path(img).read_bytes())
                c.blur_score = imgsvc.blur_score(imgsvc.pil_to_bgr(loaded.image))
                c.blurry = c.blur_score < settings.blur_threshold
        except (OSError, ValueError):  # InvalidImage、JSON 损坏
            c.unreadable = True
        for (rid, page_no, created), d in imgsvc.find_similar(img.image_hash, others, limit)[:3]:
            c.duplicates.append(DuplicateHit(rid, page_no, created, d))
        c.same_as_pages = [p.page_no for p in pages
                           if p.id != img.id and imgsvc.hash_distance(img.image_hash, p.image_hash) <= limit]
        checks.append(c)
    return checks
