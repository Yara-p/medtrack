"""PDF 检查单：每页渲染成图片（显示、确认页用）；有文字层的页直接取 PDF 里的文字和坐标，不做 OCR。

文字层是医院系统直接写进 PDF 的，一个字都不会认错，比 OCR 准确。取出的逐字坐标拼成和 OCR 一样的
“文字段”（同一行里间隔较大的地方断开），坐标换算到渲染图的像素上，之后的分行、LLM 抽取、核对全都照旧。

没有可用文字层的页（扫描件、文字层乱码、扫描软件附带的隐藏文字）只能交给 OCR，由调用方决定。
库用 pypdfium2（Apache-2.0 / BSD-3，有 Windows cp313 轮子）；PyMuPDF 是 AGPL，不用。
"""
from __future__ import annotations

import io
import math
import statistics
import unicodedata
from dataclasses import dataclass
from typing import Optional

from PIL import Image

MAX_RENDER_LONG_SIDE = 3000  # 与照片预处理的上限一致（A4 约 250 DPI）
MAX_RENDER_SCALE = 300 / 72  # 小页面（小票）最多按 300 DPI 渲染
MIN_TEXT_CHARS = 20          # 少于这么多字视为没有文字层
MIN_CJK_CHARS = 4            # 中文检查单一定有汉字；字体没有编码表时取出来是乱码拉丁字母
# 没有汉字但确实是英文检查单（美国 Epic MyChart 导出的 PDF，2026-11-20）：有这些字样就信任文字层。
# 比对时去掉空白（PDF 里没有空格字符，空格是 PDFium 按间距补的）
ENGLISH_MARKERS = ("Normalrange:", "Normalvalue:", "Collectedon", "Collectiondate:", "MyChart")
# 其他英文检查单（Quest、LabCorp 等，2026-11-21）：出现至少 MIN_ENGLISH_WORDS 个不同的常见化验单英文词
# 就信任文字层。乱码的拉丁字母几乎不会碰巧拼出这些词。比对时去掉空白、不分大小写。
ENGLISH_WORDS = ("reference", "range", "result", "units", "flag", "specimen", "collected",
                 "reported", "patient", "test", "normal", "interval", "glucose", "cholesterol",
                 "hemoglobin", "creatinine", "protein", "platelet", "bilirubin", "sodium", "potassium")
MIN_ENGLISH_WORDS = 3
MAX_BAD_RATIO = 0.02         # 替代字符、私用区字符、控制字符的比例上限
MAX_INVISIBLE_RATIO = 0.5    # 隐藏文字（扫描软件 OCR 后附带的文字层）不可信
MAX_ROTATED_RATIO = 0.2      # 方向不对的字（表格整个横着画）太多就不用文字层

SPLIT_GAP = 1.0     # 同一行里间隔 > 1 个字高 → 断成两段（表格的不同列）
SPACE_GAP = 0.25    # 间隔 > 1/4 字高 → 段内补一个空格
DUP_SHIFT = 0.3     # 同一个字画了两遍（假粗体），位置相差 < 0.3 字高且 < 半个字宽 → 只留一个
#                     （只看字高会把英文里相邻的两个 l 当成重复：Collected → Colected）
SUP_SIZE = 0.8      # 字高 < 行高的 0.8 且明显偏上 → 上标（10⁹/L 的 9）
BOLD_WEIGHT = 550   # PDFium 字重；MyChart 样例：正文 415 / 445，名称和结果 580


class InvalidPdf(ValueError):
    """上传的文件不是可用的 PDF。message 直接显示给用户。"""


@dataclass(frozen=True)
class PdfChar:
    ch: str
    box: tuple[float, float, float, float]  # x1, y1, x2, y2：渲染图上的像素坐标，原点在左上角
    space_before: bool = False  # PDFium 认为这个字前面是单词间隔（英文 PDF 里通常没有空格字符）
    bold: bool = False          # 字重 ≥ BOLD_WEIGHT（MyChart 报告的指标名称是粗体，mychart.py 用）


@dataclass
class PdfPage:
    index: int                        # PDF 里的页序，从 0 开始
    image: Image.Image                # RGB 渲染图
    lines: Optional[list[dict]]       # 文字层：[{"text", "bbox"}]；None = 不可用，要 OCR
    problem: Optional[str] = None     # 文字层不可用的原因（记日志、页面提示）


# —— 纯函数 ——
def is_pdf(data: bytes) -> bool:
    return b"%PDF-" in data[:1024]


def to_pixel_box(box: tuple[float, float, float, float], cropbox: tuple[float, float, float, float],
                 scale: float, rotation: int) -> tuple[float, float, float, float]:
    """PDF 坐标（单位 pt，原点在左下角，未旋转）→ 渲染图像素坐标（原点左上角）。

    rotation 是页面的 /Rotate（顺时针 0/90/180/270），渲染时 PDFium 已经按它转好了图。
    """
    left, bottom, right, top = box
    cl, cb, cr, ct = cropbox
    w0, h0 = (cr - cl) * scale, (ct - cb) * scale
    x1, x2 = (left - cl) * scale, (right - cl) * scale
    y1, y2 = (ct - top) * scale, (ct - bottom) * scale
    if rotation == 90:
        return h0 - y2, x1, h0 - y1, x2
    if rotation == 180:
        return w0 - x2, h0 - y2, w0 - x1, h0 - y1
    if rotation == 270:
        return y1, w0 - x2, y2, w0 - x1
    return x1, y1, x2, y2


def _is_cjk(ch: str) -> bool:
    return "一" <= ch <= "鿿" or "㐀" <= ch <= "䶿"


def _is_bad(ch: str) -> bool:
    return ch == "�" or unicodedata.category(ch) in {"Co", "Cc", "Cs", "Cn"}


def text_layer_problem(chars: list[PdfChar], invisible: int = 0, rotated: int = 0) -> Optional[str]:
    """文字层能不能用。chars：可见的非空白字符；invisible / rotated：隐藏的、方向不对的字数。"""
    total = len(chars) + invisible
    if total < MIN_TEXT_CHARS:
        return "没有文字层（可能是扫描件）"
    if invisible > total * MAX_INVISIBLE_RATIO:
        return "文字层是隐藏文字（扫描件附带的识别结果）"
    if rotated > len(chars) * MAX_ROTATED_RATIO:
        return "文字方向与页面不一致"
    if sum(_is_bad(c.ch) for c in chars) > len(chars) * MAX_BAD_RATIO:
        return "文字层有乱码"
    if sum(_is_cjk(c.ch) for c in chars) < MIN_CJK_CHARS:
        text = "".join(c.ch for c in chars)
        lower = text.lower()
        if not any(m in text for m in ENGLISH_MARKERS) and                 sum(w in lower for w in ENGLISH_WORDS) < MIN_ENGLISH_WORDS:
            return "文字层没有中文（可能是乱码）"
    return None


def _height(c: PdfChar) -> float:
    return c.box[3] - c.box[1]


def _overlap(a1: float, a2: float, b1: float, b2: float) -> float:
    return min(a2, b2) - max(a1, b1)


def _latin(ch: str) -> bool:
    return ch.isascii() and not ch.isspace()


def _group_lines(chars: list[PdfChar]) -> list[list[PdfChar]]:
    """按竖直方向重叠分行。PDF 文字没有倾斜，按纵向中心排序后逐个归入重叠最多的行。"""
    lines: list[tuple[float, float, list[PdfChar]]] = []  # (y1, y2, chars)；y 取首字（行内主体）
    for c in sorted(chars, key=lambda c: (c.box[1] + c.box[3]) / 2):
        best, best_ov = None, 0.0
        for i in range(len(lines) - 1, max(len(lines) - 4, -1), -1):  # 已排序，只看最近几行
            y1, y2, _ = lines[i]
            ov = _overlap(y1, y2, c.box[1], c.box[3])
            if ov >= 0.5 * min(y2 - y1, _height(c)) and ov > best_ov:
                best, best_ov = i, ov
        if best is None:
            lines.append((c.box[1], c.box[3], [c]))
        else:
            lines[best][2].append(c)
    return [ln for _, _, ln in lines]


def group_chars(chars: list[PdfChar]) -> list[dict]:
    """逐字 → 文字段 [{"text", "bbox": [x1, y1, x2, y2]}]，从上到下、从左到右。

    同一行里间隔大于一个字高的地方断开（表格的列），小间隔补空格；重复画的字只留一个；
    上标数字前加 ^（10⁹/L → 10^9/L，单位规范化认识这种写法）。
    """
    chars = [c for c in chars if c.ch.strip() and _height(c) > 0]
    out = []
    for line in _group_lines(chars):
        line.sort(key=lambda c: (c.box[0], c.box[1]))
        h = statistics.median(_height(c) for c in line)
        mid = statistics.median((c.box[1] + c.box[3]) / 2 for c in line)
        segs: list[list[tuple[PdfChar, str]]] = []
        prev: Optional[PdfChar] = None
        prev_sup = False
        for c in line:
            if prev is not None and c.ch == prev.ch and \
                    abs(c.box[0] - prev.box[0]) < min(DUP_SHIFT * h, 0.5 * (prev.box[2] - prev.box[0])) \
                    and abs(c.box[1] - prev.box[1]) < DUP_SHIFT * h:
                continue
            sup = _height(c) < SUP_SIZE * h and (c.box[1] + c.box[3]) / 2 < mid - 0.15 * h and c.ch.isdigit()
            gap = c.box[0] - prev.box[2] if prev is not None else 0.0
            if prev is None or gap > SPLIT_GAP * h:
                segs.append([])
                prefix = ""
            else:
                word_gap = c.space_before and _latin(prev.ch) and _latin(c.ch)  # 英文单词间距比 1/4 字高小
                prefix = " " if gap > SPACE_GAP * h or word_gap else ""
            if sup and not prev_sup:
                prefix += "^"
            segs[-1].append((c, prefix + c.ch))
            prev, prev_sup = c, sup
        for seg in segs:
            boxes = [c.box for c, _ in seg]
            line = {"text": "".join(t for _, t in seg).strip(),
                    "bbox": [math.floor(min(b[0] for b in boxes)), math.floor(min(b[1] for b in boxes)),
                             math.ceil(max(b[2] for b in boxes)), math.ceil(max(b[3] for b in boxes))]}
            if sum(c.bold for c, _ in seg) * 2 > len(seg):
                line["bold"] = True
            out.append(line)
    return out


def render_scale(width_pt: float, height_pt: float) -> float:
    return min(MAX_RENDER_LONG_SIDE / max(width_pt, height_pt, 1.0), MAX_RENDER_SCALE)


# —— PDFium ——
def open_pdf(data: bytes):
    """返回 pypdfium2.PdfDocument。调用方用 len(doc) 检查页数，再逐页 extract_page。"""
    import pypdfium2 as pdfium

    try:
        doc = pdfium.PdfDocument(data)
    except pdfium.PdfiumError as e:
        if "password" in str(e).lower():
            raise InvalidPdf("PDF 有密码保护，请先去掉密码再上传") from e
        raise InvalidPdf("无法打开这个 PDF 文件") from e
    if len(doc) == 0:
        raise InvalidPdf("PDF 里没有页面")
    return doc


def _page_chars(page, scale: float) -> tuple[list[PdfChar], int, int]:
    """返回（可见字、隐藏字数、方向不对的字数）。用宽松字框（按字号，不按字形），行高才一致。"""
    import pypdfium2.raw as raw

    rotation = page.get_rotation()
    cropbox = page.get_cropbox()
    # 页面顺时针转了多少，字就应该逆时针转多少，渲染后才是正的。PDFium 的字角度按顺时针计
    expected = -math.radians(rotation)
    tp = page.get_textpage()
    try:
        chars, invisible, rotated = [], 0, 0
        space = False  # 前面有空格（PDF 自带的或 PDFium 按间距补的）
        for i in range(tp.count_chars()):
            code = raw.FPDFText_GetUnicode(tp.raw, i)
            ch = chr(code) if 0 < code < 0x110000 else "�"
            if raw.FPDFText_IsGenerated(tp.raw, i) or not ch.strip():  # 空格、换行（含 PDFium 自己补的）
                space = ch == " " or (space and ch not in "\r\n")
                continue
            obj = raw.FPDFText_GetTextObject(tp.raw, i)
            if obj and raw.FPDFTextObj_GetTextRenderMode(obj) == raw.FPDF_TEXTRENDERMODE_INVISIBLE:
                invisible += 1
                continue
            angle = raw.FPDFText_GetCharAngle(tp.raw, i)
            if angle >= 0 and abs(math.remainder(angle - expected, 2 * math.pi)) > 0.1:
                rotated += 1
                continue
            box = to_pixel_box(tp.get_charbox(i, loose=True), cropbox, scale, rotation)
            chars.append(PdfChar(ch, box, space, raw.FPDFText_GetFontWeight(tp.raw, i) >= BOLD_WEIGHT))
            space = False
        return chars, invisible, rotated
    finally:
        tp.close()


def extract_page(doc, index: int) -> PdfPage:
    page = doc[index]
    try:
        w, h = page.get_size()
        scale = render_scale(w, h)
        image = page.render(scale=scale).to_pil().convert("RGB")
        # 用实际像素尺寸反算比例（渲染时尺寸取整）
        scale = image.width / w
        chars, invisible, rotated = _page_chars(page, scale)
        problem = text_layer_problem(chars, invisible, rotated)
        return PdfPage(index, image, None if problem else group_chars(chars), problem)
    finally:
        page.close()


def to_png(image: Image.Image) -> bytes:
    """渲染图无损保存为“原图”（文字边缘清楚）。"""
    buf = io.BytesIO()
    image.save(buf, "PNG", optimize=False, compress_level=6)
    return buf.getvalue()


# —— 哪些页要送去提取 ——
# 体检报告 PDF 常有几十页，检验表格只占几页，其余是小结、五官科描述、嵌入的影像报告图片、历次对比。
# 只有 PDF 的页做这个判断（照片是用户特意拍的，一律提取）；判断错了用户可以在详情页纠正。
MIN_LAB_ROWS = 2
LAB_HEADERS = ("参考范围", "参考值", "参考区间", "检验项目", "检验结果")
FEW_ROWS = 4  # 只有页眉页脚（内容是图片）
HEADER_MAX_LEN = 8


@dataclass(frozen=True)
class PageKind:
    extract: bool
    reason: str


def is_lab_row(cells: list[str]) -> bool:
    """一行里有结果（数字或阴性/阳性），后面跟着参考范围。"""
    from app.enums import ResultType
    from app.services.abnormal import classify_qualitative
    from app.services.extraction import parse_result
    from app.services.verify import cell_kind

    kinds = [cell_kind(c) for c in cells]
    for i in range(1, len(cells)):
        before = cells[:i]
        # 结果可以带箭头（6.8↑）或是 <0.5
        if kinds[i] == "range" and any(parse_result(c).result_type in (ResultType.numeric, ResultType.range)
                                       for c in before[1:]):
            return True
        if classify_qualitative(cells[i]) != "unknown" and \
                any(classify_qualitative(c) != "unknown" for c in before[1:]):
            return True  # 尿蛋白 | 阴性 | 阴性
    return False


def classify_page(rows: list) -> PageKind:
    """rows：ocr_layout.group_rows 的结果。"""
    lab = sum(is_lab_row(r.cells) for r in rows)
    if lab >= MIN_LAB_ROWS:
        return PageKind(True, f"有 {lab} 行检验结果")
    # 表头是单独的短格子；小结正文里的“正常参考值为 4.0-6.0%”不算
    if any(len(c.strip()) <= HEADER_MAX_LEN and h in c for r in rows for c in r.cells for h in LAB_HEADERS):
        return PageKind(True, "有检验结果表头")
    if len(rows) <= FEW_ROWS:
        return PageKind(False, "只有页眉页脚，内容是图片（影像报告等）")
    return PageKind(False, "没有检验结果表格（小结、文字描述等）")
