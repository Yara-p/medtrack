"""后台处理流水线。

1. 逐页：预处理（EXIF 转正、透视矫正、限制尺寸）→ 按文字判断方向并转正 → OCR，结果存 ReportImage.ocr_json。
   PDF 有文字层的页直接用 PDF 里的文字和坐标，不做 OCR（见 _page_text）。
   PDF 的页先判断是不是检验页（page_kind），不是的不送 LLM，判断结果记在 draft_json["pages"]。
2. 报告信息（医院、患者、采样时间）用正则从全部页的文字里找。
3. 逐页：LLM 抽取检验项目 → Report.draft_json，每页抽取后对整份草稿运行第 7a 步核对（verify.py：
   匹配字典、逐行复核、单位校正）。全部完成后进入“待确认”。

FastAPI BackgroundTasks 在当前进程里运行：服务重启（包括 --reload 时保存代码）会中断正在处理的任务，
所以启动时把中断的报告标记为失败，页面上可以“重新处理”。
"""
import logging
import threading
import time
from typing import TYPE_CHECKING, Optional

from sqlalchemy import or_
from sqlalchemy.orm.attributes import flag_modified
from sqlmodel import Session, select

from app.config import BASE_DIR, settings
from app.db import engine
from app.enums import ReportStatus
from app.models import ItemAlias, Report, ReportImage, TestItemMaster, UnitConversion
from app.services import extraction as ext
from app.services import imaging
from app.services import imaging_lesions as lesions_svc
from app.services import imaging_measures as measures_svc
from app.services import images as imgsvc
from app.services import llm, mychart, name_match, ocr
from app.services import pdfs as pdfsvc
from app.services import duplicates as dup
from app.services import verify as vfy
from app.services.store import is_user_choice
from app.services.typical import load_typical_ranges
from app.services.units import Conversion
from app.services.ocr_layout import Row, group_rows
from app.services.truncated import truncated_rows
from app.services.uploads import has_pdf_text as uploads_has_pdf_text
from app.services.uploads import (is_prepared, load_pdf_meta, original_path, prepared_path, processed_path,
                                  remove_derived_files,
                                  sorted_pages)

if TYPE_CHECKING:
    import numpy as np

log = logging.getLogger(__name__)

# 一次只处理一份报告：OCR 很占 CPU 和内存，同时跑多份会拖慢电脑
_lock = threading.Lock()
# 整份识别的计时（进度条估算还要多久用；只在内存里，服务重启时处理本来就会中断）：
# {report_id: {"started": time.monotonic(), "ocr_ended": None | 秒}}
timing: dict[int, dict] = {}
DATA_DIR = BASE_DIR / "data"

PDF_TEXT_CONFIDENCE = 1.0  # PDF 文字层是原文，不是识别结果
IMAGING_REASON = "影像检查报告：已读取所见和结论的文字（不是检验表格）"
INTERRUPTED = "处理被中断（服务重启了），请重新处理"
# 待确认的也可以重新处理（例如换了模型），确认页上的修改会丢失，页面上会先确认
CAN_START = {ReportStatus.uploaded, ReportStatus.failed, ReportStatus.pending_review}


def mark_started(session: Session, report: Report) -> None:
    """在请求里调用：清掉旧的处理结果，标记为处理中。之后由调用方把 process_report 加入后台任务。"""
    for img in report.images:
        remove_derived_files(img)
        img.ocr_json = None
        session.add(img)
    report.draft_json = None
    report.status = ReportStatus.processing
    report.error_message = None
    session.add(report)
    session.commit()


def process_report(report_id: int) -> None:
    with _lock, Session(engine) as s:
        report = s.get(Report, report_id)
        if report is None or report.status != ReportStatus.processing:
            return
        page_no = 0
        timing[report_id] = {"started": time.monotonic(), "ocr_ended": None}
        try:
            next_id = 1
            for img in sorted_pages(report):
                page_no = img.page_no
                bgr, lines = _page_text(img, report_id)
                imgsvc.write_jpeg(bgr, processed_path(img))
                img.height, img.width = bgr.shape[:2]
                img.ocr_json = ocr.to_ocr_json(lines, next_id)
                next_id += len(lines)
                s.add(img)
                s.commit()  # 每页提交一次，处理进度按已识别的页数显示
            pages = sorted_pages(report)
            timing[report_id]["ocr_ended"] = time.monotonic()
            _extract(s, report, pages, ext.new_draft(settings.llm_model))
            report.status = ReportStatus.pending_review
        except llm.LlmError as e:
            log.warning("报告 %s 提取失败：%s", report_id, e)
            timing.pop(report_id, None)
            _fail(s, report_id, f"文字识别已完成，但数据提取失败：{e}")
            return
        except Exception as e:  # noqa: BLE001  任何错误都要落到“失败”，不能卡在“处理中”
            log.exception("报告 %s 处理失败", report_id)
            timing.pop(report_id, None)
            _fail(s, report_id, f"第 {page_no} 页处理失败：{e}")
            return
        timing.pop(report_id, None)
        s.add(report)
        s.commit()


def _upright(img: ReportImage, label: str) -> "np.ndarray | None":
    """照片：预处理 → 判断方向并转正；PDF 扫描页：只转正；PDF 文字页：None（原样使用，不转）。"""
    pdf = load_pdf_meta(img)
    if pdf is not None and pdf.get("lines") is not None:
        return None
    loaded = imgsvc.load_image(original_path(img).read_bytes())
    bgr = imgsvc.pil_to_bgr(loaded.image)
    if pdf is None:
        bgr = imgsvc.preprocess(bgr).image
    bgr, orientation, rotated = ocr.correct_orientation(bgr)
    if rotated:
        log.info("%s 第 %s 页按文字方向旋转 %s°（置信度 %.2f）", label, img.page_no, orientation.angle, orientation.score)
    return bgr


def prepare_pages(images: list[ReportImage]) -> None:
    """上传后立刻调用（在请求里）：每页预处理并转正方向，保存下来，用户马上看到的就是正的图；
    之后识别直接用它。失败只记日志，识别时会再做一次。"""
    for img in images:
        if is_prepared(img):
            continue
        try:
            bgr = _upright(img, f"上传 {img.report_id}")
            if bgr is not None:
                imgsvc.write_jpeg(bgr, prepared_path(img))
        except Exception:  # noqa: BLE001
            log.exception("报告 %s 第 %s 页上传时预处理失败", img.report_id, img.page_no)


def _page_text(img: ReportImage, report_id: int) -> tuple["np.ndarray", list[ocr.OcrLine]]:
    """一页的处理后图片和文字段。

    - PDF 有文字层：渲染图原样使用（不预处理、不转方向，坐标要和文字层对得上），文字直接取自 PDF，不做 OCR；
    - PDF 没有文字层（扫描件）：不做透视矫正（本来就是平的），判断方向后 OCR；
    - 照片：预处理 → 判断方向 → OCR。
    """
    pdf = load_pdf_meta(img)
    if pdf is not None and pdf.get("lines") is not None:
        bgr = imgsvc.pil_to_bgr(imgsvc.load_image(original_path(img).read_bytes()).image)
        return bgr, [ocr.OcrLine(ln["text"], tuple(ln["bbox"]), PDF_TEXT_CONFIDENCE, bool(ln.get("bold")))
                     for ln in pdf["lines"]]
    if is_prepared(img):  # 上传时已经预处理并转正
        bgr = imgsvc.read_bgr(prepared_path(img))
    else:
        bgr = _upright(img, f"报告 {report_id}")
    return bgr, ocr.recognize(bgr)


def _extract(s: Session, report: Report, pages: list[ReportImage], draft: dict) -> None:
    """重新计算报告信息，然后逐页调用 LLM 抽取 pages 里的页（其他页的结果保留），每页提交一次。"""
    all_pages = sorted_pages(report)
    order = {p.id: p.page_no for p in all_pages}
    rows_by_page = {p.id: group_rows(p.ocr_json or []) for p in all_pages}
    all_lines = [ln for p in all_pages for ln in (p.ocr_json or [])]
    is_mychart = mychart.is_mychart([ln["text"] for ln in all_lines])  # 美国 MyChart 英文报告：按版式读，不用 LLM
    if is_mychart:
        draft["meta"] = mychart.build_meta(all_lines)
        draft["parser"] = "mychart"
        specimen = mychart.specimen_of([ln["text"].strip() for ln in all_lines])
        age, sex = _member_age_sex(s, report, draft["meta"].get("sampled_at"))
    else:
        draft["meta"] = ext.build_meta([r for p in all_pages for r in rows_by_page[p.id]])
        draft.pop("parser", None)
    draft["extracted"] = [i for i in draft.get("extracted", []) if i not in {p.id for p in pages}]
    # 影像检查报告（B 超、CT…）：按分段标题切出每个检查，保存所见和结论原文（imaging.py，不用模型）；
    # 只重做部分页时，其他页上用户改过 / 删过的检查保留
    exams = imaging.build_exams([(p.id, p.ocr_json or [], p.height) for p in all_pages], imaging.load_sites(DATA_DIR))
    draft["imaging"] = imaging.merge(draft.get("imaging") or [], exams, {p.id for p in pages})
    imaging_pages = {i for e in exams for i in e["image_ids"]}
    ctx = load_verify_context(s, report.user_id)
    confidence = {ln["line_id"]: ln["confidence"] for p in all_pages for ln in (p.ocr_json or [])}
    kinds = draft.setdefault("pages", {})
    for img in pages:
        rows = rows_by_page[img.id]
        kind = None if is_mychart else page_kind(img, rows)
        if img.id in imaging_pages and not is_mychart and not (kind or {}).get("by_user")                 and not pdfsvc.classify_page(rows).extract:  # 影像报告页（照片也是）：不送 LLM 抽检验表格
            kind = {"extract": False, "by_user": False, "imaging": True, "reason": IMAGING_REASON}
        if is_mychart:
            kinds[str(img.id)], new_items = _mychart_page(img, specimen, age, sex)
        elif kind is None:
            kinds.pop(str(img.id), None)
        else:
            kinds[str(img.id)] = kind
        if is_mychart:
            pass  # 上面已经读出
        elif kind is None or kind["extract"]:
            page = llm.extract_page(ext.render_rows(rows)) if rows else llm.LlmPage(items=[])
            new_items = ext.build_items(page.items, rows, img.ocr_json or [], img.id, img.page_no, page.sections,
                                        draft["meta"].get("patient_age"), draft["meta"].get("patient_sex"))
            new_items = _drop_truncated(draft, img, rows, new_items)
        else:  # 不是检验页（体检报告的小结、影像图片等）：不送 LLM；文字仍参与上面的报告信息查找
            new_items = []
        draft["items"] = ext.carry_sections(ext.merge_page_items(draft["items"], img.id, new_items, order), order)
        draft = vfy.verify_draft(draft, rows_by_page, ctx, confidence)
        with_body = ext.add_body_items(draft["items"], rows_by_page, {p.id: p.ocr_json for p in all_pages}, order)
        if with_body is not draft["items"]:  # 一般项目（身高、体重、BMI）按正则从所有页里找
            draft = vfy.verify_draft({**draft, "items": with_body}, rows_by_page, ctx, confidence)
        if _reocr_refs(draft, img):  # 参考范围 A ≥ B：放大那一格重新识别，再整份核对一次
            draft = vfy.verify_draft(draft, rows_by_page, ctx, confidence)
        draft["extracted"].append(img.id)  # 处理进度
        report.draft_json = draft
        flag_modified(report, "draft_json")  # JSON 列原地修改不会被自动发现
        s.add(report)
        s.commit()
    if _extract_lesions(draft):  # 影像检查：请本地模型摘出病灶（结节、斑块…），代码对照原文核对
        report.draft_json = draft
        flag_modified(report, "draft_json")
        s.add(report)
        s.commit()
    matched = _match_names(s, report, draft)  # 指标库里查不到的名称：请本地模型按含义对应，再整份核对一次
    if matched:
        draft = vfy.verify_draft(draft, rows_by_page, ctx, confidence)
    split = split_duplicates(draft)  # 模型对应的行和别的行成了同一个指标：再问一次，不同的检验给更具体的名称
    if split:
        draft = vfy.verify_draft(draft, rows_by_page, ctx, confidence)
    if matched or split:
        report.draft_json = draft
        flag_modified(report, "draft_json")
        s.add(report)
        s.commit()


def _extract_lesions(draft: dict) -> bool:
    """还没摘过病灶 / 测量值的影像检查（新识别的；保留下来的用户修改不动）：有病灶词的每个检查问一次模型（imaging_lesions.py），
    “未见明显异常”的不问。模型出错只记日志、在这个检查上标黄，不让整份失败。返回有没有改动。"""
    todo = [e for e in draft.get("imaging") or []
            if ("lesions" not in e or "measures" not in e) and not e.get("removed")]
    if not todo:
        return False
    terms = lesions_svc.load_terms(DATA_DIR)
    sites = imaging.load_sites(DATA_DIR)
    ms = measures_svc.load_measures(DATA_DIR)
    out = []
    for e in draft["imaging"]:
        if e in todo and "lesions" in e:  # 摘过病灶（可能用户改过），只缺测量值：只按正则补，不再问模型
            e = imaging.refresh(dict(e, measures=measures_svc.combine(measures_svc.regex_measures(e, ms), [])), sites)
        elif e in todo:
            e = dict(e, lesions=[])
            e.pop("lesion_error", None)
            model_measures: list[dict] = []
            if lesions_svc.wants_model(e, terms) or measures_svc.wants_model(e, ms):
                try:
                    data = llm.chat_json(lesions_svc.SYSTEM_PROMPT, lesions_svc.build_prompt(e), lesions_svc.SCHEMA,
                                         temperature=0)
                    e["lesions"] = lesions_svc.from_model(data, e, terms, sites)
                    model_measures, dropped = measures_svc.from_model(data, e, ms)
                    log.info("影像检查“%s”：摘出 %d 个病灶、%d 个测量值%s", e.get("title"), len(e["lesions"]),
                             len(model_measures), f"（丢掉：{'；'.join(dropped)}）" if dropped else "")
                except llm.LlmError as err:
                    log.warning("影像检查“%s”摘病灶失败：%s", e.get("title"), err)
                    e["lesion_error"] = True
            # 测量值：骨密度 T 值、脂肪肝程度按正则，其余来自模型（核对过）
            e["measures"] = measures_svc.combine(measures_svc.regex_measures(e, ms), model_measures)
            e = imaging.refresh(e, sites)
        out.append(e)
    draft["imaging"] = out
    return True


def ask_names(queries: list, cands: list, unit_ok=None, report_items: Optional[list[str]] = None) -> dict:
    """两问：① 从指标清单里选（或都不是）；② 都不是的翻译成中文名。第二问失败只记日志（照旧没有中文名）。"""
    codes = [c.code for c in cands]
    data = llm.chat_json(name_match.SYSTEM_PROMPT, name_match.build_prompt(queries, cands),
                         name_match.schema(codes, len(queries)), temperature=0)
    answers = name_match.parse_answer(data, queries, set(codes))
    by_code = {c.code: [c.name, c.abbr, c.english] for c in cands}
    for q in queries:  # 游离 / 总对不上（Free Estradiol → 雌二醇）：当“都不是”，下面去翻译成更具体的新名称
        a = answers.get(q.index)
        if a and a.code and name_match.qualifier_conflict(q.name, by_code.get(a.code, [])):
            answers[q.index] = name_match.Answer(None, None)
    if unit_ok is not None:  # 选中的指标单位对不上（unit_ok(编码, 单位) 为假）：当“都不是”，下面去翻译成新名称
        for q in queries:
            a = answers.get(q.index)
            if a and a.code and not unit_ok(a.code, q.unit):
                answers[q.index] = name_match.Answer(None, None)
    # “都不是”的一律再问翻译（第一问顺带给的中文名常太笼统：几种有核红细胞都叫“有核红细胞”）
    rest = [q for q in queries if q.index in answers and answers[q.index].code is None]
    if rest:
        try:
            data = llm.chat_json(name_match.TRANSLATE_PROMPT,
                                 name_match.translate_prompt(rest, [c.name for c in cands], report_items),
                                 name_match.counted(name_match.TRANSLATE_SCHEMA, len(rest)), temperature=0)
            answers = name_match.merge(answers, name_match.parse_translation(data, rest))
        except llm.LlmError as e:
            log.warning("翻译新指标名称失败：%s", e)
    return answers


def split_duplicates(draft: dict) -> bool:
    """name_match 第三问：重复组里有模型对应的行时，把这几行一起给模型判断（每组一次调用，只在出现重复时）。
    写进 llm_match（split）；失败只记日志（照旧标黄“重复项”）。"""
    items = draft.get("items") or []
    changed = False
    for group in name_match.split_groups(items):
        target = next((dup.shown_name(items[i]) for i in group if dup.shown_name(items[i])), "")
        try:
            data = llm.chat_json(name_match.SPLIT_PROMPT, name_match.split_prompt(items, group, target),
                                 name_match.counted(name_match.SPLIT_SCHEMA,
                                                    sum(name_match.askable(items[i]) for i in group)),
                                 temperature=0)
        except llm.LlmError as e:
            log.warning("重复项再问模型失败：%s", e)
            continue
        answers = name_match.parse_split(data, items, group, target)
        for i in group:
            log.info("重复项「%s」：“%s” → %s", target, items[i].get("raw_name"),
                     answers[i] if i in answers else "没有回答" if name_match.askable(items[i]) else "已确定")
        if answers:
            items = name_match.apply_split(items, answers)
            changed = True
    if changed:
        draft["items"] = items
    return changed


def _match_names(s: Session, report: Report, draft: dict) -> bool:
    """name_match.py：没匹配上的名称一次问模型；写进 draft 项目的 llm_match。失败只记日志（照旧让用户选或新建）。"""
    queries = name_match.pending(draft.get("items") or [])
    if not queries:
        return False
    items = [it for it in visible_items(s, report.user_id) if it.base_item_id is None]
    aliases: dict[int, list[str]] = {}
    for a in sorted(visible_aliases(s, report.user_id), key=lambda a: (a.user_id is not None, a.id or 0)):
        aliases.setdefault(a.item_id, []).append(a.alias)
    cands = [name_match.Candidate(it.code, it.name_cn, it.abbr or "", name_match.english_name(aliases.get(it.id, [])),
                                  it.context or "")
             for it in sorted(items, key=lambda it: (it.sort_order, it.code))]
    try:
        ctx = load_verify_context(s, report.user_id)
        others = name_match.report_items(draft["items"], {q.index for q in queries})
        answers = ask_names(queries, cands, lambda code, unit: vfy.unit_fits(code, unit, ctx), others)
    except llm.LlmError as e:
        log.warning("报告 %s：按含义对应指标失败：%s", report.id, e)
        return False
    for q in queries:
        log.info("报告 %s：“%s” → %s", report.id, q.name, answers.get(q.index, "没有回答"))
    if not answers:
        return False
    draft["items"] = name_match.apply(draft["items"], queries, answers)
    return True


def _member_age_sex(s: Session, report: Report, sampled_at: Optional[str]) -> tuple[Optional[int], Optional[str]]:
    """上传时选的家庭成员的年龄（采样当天）和性别：英文报告不印性别，分男女的参考范围按它选默认一段。"""
    from datetime import datetime

    from app.models import FamilyMember

    m = s.get(FamilyMember, report.member_id) if report.member_id else None
    if m is None or m.user_id != report.user_id:
        return None, None
    day = datetime.fromisoformat(sampled_at).date() if sampled_at else None
    return (m.age_at(day) if day else None), m.gender.value


def _mychart_page(img: ReportImage, specimen: Optional[str], age: Optional[int],
                  sex: Optional[str]) -> tuple[dict, list[dict]]:
    """MyChart 报告的一页：按卡片读出指标（mychart.py），转成和 LLM 抽取一样的草稿项目。
    返回（页面判断, 项目）。用户在详情页选过“不提取这一页”的照样尊重。"""
    meta = load_pdf_meta(img) or {}
    if meta.get("extract") is False:
        return {"extract": False, "by_user": True, "reason": "你选择了不提取这一页"}, []
    lines = img.ocr_json or []
    text = {ln["line_id"]: ln["text"] for ln in lines}
    cards = mychart.page_items(lines, img.width or 0, img.height or 0, specimen)
    for c in cards:
        if c.note:
            log.info("报告 %s 第 %s 页：“%s” 没有录入（%s）", img.report_id, img.page_no, c.name, c.note)
    good = [c for c in cards if not c.note]
    rows = [Row(1, tuple(c.line_ids), tuple(text[i] for i in c.line_ids)) for c in good]
    page_items = [llm.LlmItem(name=c.name, result=c.result, unit=c.unit, reference=c.reference, flag=c.flag,
                              sample_type=c.sample_type, row=i) for i, c in enumerate(good, 1)]
    items = ext.build_items(page_items, rows, lines, img.id, img.page_no, (), age, sex)
    by_id = {ln["line_id"]: ln for ln in lines}
    for it in items:
        ids = list(good[it["row"] - 1].line_ids)
        it.update(line_ids=ids, bbox=ext.bbox_of(ids, by_id), parser="mychart")
    if meta.get("extract") is True:
        kind = {"extract": True, "by_user": True, "reason": "你选择了提取这一页"}
    elif items:
        kind = {"extract": True, "by_user": False, "reason": f"读出 {len(items)} 项检验结果"}
    else:
        kind = {"extract": False, "by_user": False, "reason": "没有检验结果（病理、影像报告或医生留言等）"}
    return kind, items


def _drop_truncated(draft: dict, img: ReportImage, rows, items: list[dict]) -> list[dict]:
    """图上被截断、看不全的行（truncated.py）：不录入，记在 draft["truncated"][页] 里，核对页提示用户。
    PDF 文字层的页是原文，不会被挡住，不判断。"""
    cut = {} if uploads_has_pdf_text(img) else truncated_rows(
        rows, {ln["line_id"]: ln for ln in img.ocr_json or []}, img.height)
    pages = draft.setdefault("truncated", {})
    pages.pop(str(img.id), None)
    if not cut:
        return items
    pages[str(img.id)] = [{"row": i + 1, "text": " ".join(rows[i].cells), "reason": why} for i, why in sorted(cut.items())]
    kept = [it for it in items if (it.get("row") or 0) - 1 not in cut]
    if len(kept) != len(items):
        log.info("报告 %s 第 %s 页：%d 行被截断，没有录入", img.report_id, img.page_no, len(items) - len(kept))
    return kept


REOCR_ZOOMS = (3, 2)  # 放大倍数，先 3 倍；实测样例 17~8.3 → 1.7~8.3、10~3.36 → 0~3.36


def _reocr_refs(draft: dict, img: ReportImage) -> bool:
    """这一页里参考范围 “A~B” 且 A ≥ B 的项目：把那一格（四周留边）裁下来放大，单独再 OCR 一次，
    结果记在 item["ref_reocr"] = {from, to, line_id}（to 为 None = 没认出更合理的，不再重试），
    由 verify._fix_ref 采用（标黄）。PDF 文字层的页没经过 OCR，不处理。返回有没有试过。"""
    if not img.ocr_json or uploads_has_pdf_text(img):
        return False
    lines = {ln["line_id"]: ln for ln in img.ocr_json}
    todo = [(it, ln) for it in draft["items"] if it.get("image_id") == img.id
            and (ln := vfy.reocr_line(it, lines)) is not None]
    if not todo:
        return False
    bgr = imgsvc.read_bgr(processed_path(img))
    import cv2
    for it, ln in todo:
        x1, y1, x2, y2 = ln["bbox"]
        hgt = max(1.0, y2 - y1)
        X1, Y1 = max(0, int(x1 - hgt)), max(0, int(y1 - hgt * 0.5))
        X2, Y2 = min(bgr.shape[1], int(x2 + hgt)), min(bgr.shape[0], int(y2 + hgt * 0.5))
        new = None
        for z in REOCR_ZOOMS:
            crop = cv2.resize(bgr[Y1:Y2, X1:X2], None, fx=z, fy=z, interpolation=cv2.INTER_CUBIC)
            res = [(r.text, r.confidence, list(r.bbox)) for r in ocr.recognize(crop)]
            new = vfy.pick_reocr(it["ref_text"], res, ((y1 - Y1) * z, (y2 - Y1) * z))
            if new:
                break
        log.info("报告 %s 第 %s 页：参考范围“%s”重新识别 → %s", img.report_id, img.page_no, it["ref_text"], new or "（没有更合理的结果）")
        it["ref_reocr"] = {"from": it["ref_text"], "to": new, "line_id": ln["line_id"]}
    return True


def page_kind(img: ReportImage, rows) -> "dict | None":
    """PDF 的页：要不要送去提取。用户纠正过的以用户为准。照片返回 None（一律提取）。"""
    meta = load_pdf_meta(img)
    if meta is None:
        return None
    if meta.get("extract") is not None:
        return {"extract": bool(meta["extract"]), "by_user": True,
                "reason": "你选择了提取这一页" if meta["extract"] else "你选择了不提取这一页"}
    k = pdfsvc.classify_page(rows)
    return {"extract": k.extract, "by_user": False, "reason": k.reason}


def visible_items(s: Session, user_id: Optional[int]) -> list[TestItemMaster]:
    """字典项目 + 该账户自己新建的项目（别的账户新建的看不到）。"""
    return list(s.exec(select(TestItemMaster).where(
        or_(TestItemMaster.is_custom == False, TestItemMaster.created_by_user_id == user_id))).all())  # noqa: E712


def find_item(s: Session, code: str, user_id: Optional[int]) -> Optional[TestItemMaster]:
    """按编码找项目；别的账户新建的项目当作不存在。"""
    it = s.exec(select(TestItemMaster).where(TestItemMaster.code == code)).first()
    if it is None or (it.is_custom and it.created_by_user_id != user_id):
        return None
    return it


def visible_aliases(s: Session, user_id: Optional[int]) -> list[ItemAlias]:
    """字典自带的别名 + 该账户自己保存的别名。"""
    return list(s.exec(select(ItemAlias).where(
        or_(ItemAlias.user_id == None, ItemAlias.user_id == user_id))).all())  # noqa: E711


def load_verify_context(s: Session, user_id: Optional[int]) -> vfy.VerifyContext:
    """从数据库读字典（含该账户添加的别名和项目）和单位换算，供第 7a 步核对用。"""
    items = visible_items(s, user_id)
    by_id = {it.id: it for it in items}
    index: dict[tuple[str, str], str] = {}
    user_keys: set[tuple[str, str]] = set()  # 生效的是用户别名的键（核对页重点核对）
    for a in sorted(visible_aliases(s, user_id), key=lambda a: a.user_id is not None):  # 字典自带的优先
        if a.item_id in by_id and (a.alias_norm, a.context) not in index:
            index[(a.alias_norm, a.context)] = by_id[a.item_id].code
            it = by_id[a.item_id]
            if a.user_id is not None and is_user_choice(a.source, it.is_custom, a.created_at, it.created_at):
                user_keys.add((a.alias_norm, a.context))  # 新建指标时自动存的写法不算“你以前的选择”
    convs = [Conversion(by_id[c.item_id].code if c.item_id else "", c.from_unit, c.to_unit, c.factor, c.offset)
             for c in s.exec(select(UnitConversion)).all() if c.item_id is None or c.item_id in by_id]
    return vfy.VerifyContext(index=index, user_keys=user_keys, conversions=convs, typical=load_typical_ranges(DATA_DIR),
                             items={it.code: vfy.ItemInfo(it.code, it.name_cn, it.std_unit or "", it.high_is_normal) for it in items})


def mark_reocr(session: Session, report: Report, img: ReportImage) -> None:
    """在请求里调用（手动旋转后）：清掉这一页的识别结果，标记为处理中。之后由调用方把 reocr_page 加入后台任务。"""
    img.ocr_json = None
    report.status = ReportStatus.processing
    report.error_message = None
    session.add(img)
    session.add(report)
    session.commit()


def mark_reextract(session: Session, report: Report) -> None:
    """在请求里调用（用户纠正某一页要不要提取后）：标记为处理中，之后由调用方把 reextract_page 加入后台任务。"""
    report.status = ReportStatus.processing
    report.error_message = None
    session.add(report)
    session.commit()


def reextract_page(report_id: int, image_id: int) -> None:
    """只重新提取一页（文字不变，按新的“提取/不提取”决定重做或清掉这一页的项目）。"""
    with _lock, Session(engine) as s:
        report = s.get(Report, report_id)
        img = s.get(ReportImage, image_id)
        if report is None or img is None or img.report_id != report_id or report.status != ReportStatus.processing:
            return
        try:
            draft = report.draft_json
            if draft and draft.get("version") == ext.DRAFT_VERSION:
                _extract(s, report, [img], {**draft})
            else:
                _extract(s, report, sorted_pages(report), ext.new_draft(settings.llm_model))
            report.status = ReportStatus.pending_review
        except llm.LlmError as e:
            log.warning("报告 %s 提取失败：%s", report_id, e)
            _fail(s, report_id, f"数据提取失败：{e}")
            return
        except Exception as e:  # noqa: BLE001  任何错误都要落到“失败”，不能卡在“处理中”
            log.exception("报告 %s 第 %s 页重新提取失败", report_id, img.page_no)
            _fail(s, report_id, f"第 {img.page_no} 页重新提取失败：{e}")
            return
        s.add(report)
        s.commit()


def reocr_page(report_id: int, image_id: int) -> None:
    """只重新识别一页（图已由用户旋转好，不再判断方向），整份报告重新连续编号 line_id，
    其他页已提取的项目按偏移量平移 line_id，这一页重新做 LLM 抽取。"""
    with _lock, Session(engine) as s:
        report = s.get(Report, report_id)
        img = s.get(ReportImage, image_id)
        if report is None or img is None or img.report_id != report_id or report.status != ReportStatus.processing:
            return
        try:
            img.ocr_json = ocr.to_ocr_json(ocr.recognize(imgsvc.read_bgr(processed_path(img))), 1)
            pages = sorted_pages(report)
            old_first = {p.id: p.ocr_json[0]["line_id"] for p in pages if p.ocr_json and p.id != img.id}
            for p, lines in zip(pages, ocr.renumber_pages([p.ocr_json for p in pages])):
                p.ocr_json = lines
                s.add(p)
            s.commit()
            draft = report.draft_json
            if draft and draft.get("version") == ext.DRAFT_VERSION:
                offsets = {pid: next(p for p in pages if p.id == pid).ocr_json[0]["line_id"] - first
                           for pid, first in old_first.items()}
                draft = {**draft, "items": ext.shift_line_ids(draft["items"], offsets)}
                _extract(s, report, [img], draft)
            else:  # 第 6 步之前处理的报告还没有草稿：整份提取
                _extract(s, report, pages, ext.new_draft(settings.llm_model))
            report.status = ReportStatus.pending_review
        except llm.LlmError as e:
            log.warning("报告 %s 提取失败：%s", report_id, e)
            _fail(s, report_id, f"文字识别已完成，但数据提取失败：{e}")
            return
        except Exception as e:  # noqa: BLE001
            log.exception("报告 %s 第 %s 页重新识别失败", report_id, img.page_no)
            _fail(s, report_id, f"第 {img.page_no} 页重新识别失败：{e}")
            return
        s.add(report)
        s.commit()


def _fail(s: Session, report_id: int, message: str) -> None:
    s.rollback()
    report = s.get(Report, report_id)
    if report is None:
        return
    report.status = ReportStatus.failed
    report.error_message = message
    s.add(report)
    s.commit()


def recover_interrupted() -> int:
    """启动时调用：把卡在“处理中”的报告标记为失败。返回数量。"""
    with Session(engine) as s:
        stuck = s.exec(select(Report).where(Report.status == ReportStatus.processing)).all()
        for r in stuck:
            r.status = ReportStatus.failed
            r.error_message = INTERRUPTED
            s.add(r)
        s.commit()
        return len(stuck)
