"""PDF：坐标换算、文字层判断、逐字拼段；用现场生成的 PDF 验证文字层和渲染图对得上。"""
import io

import numpy as np
import pytest
from fastapi import UploadFile

from app.services import pdfs
from app.services.pdfs import PdfChar, group_chars, text_layer_problem, to_pixel_box
from tests.pdf_factory import PdfBuilder, cjk_font, image_pdf

needs_font = pytest.mark.skipif(cjk_font() is None, reason="没有可用的中文字体")


def ch(c, x, y=100, w=12, h=12):
    return PdfChar(c, (x, y, x + w, y + h))


def word(text, x, y=100, w=12, h=12):
    return [ch(c, x + i * w, y, w, h) for i, c in enumerate(text)]


# —— 纯函数 ——
def test_is_pdf():
    assert pdfs.is_pdf(b"%PDF-1.7\n...")
    assert pdfs.is_pdf(b"\xef\xbb\xbf  \n%PDF-1.4")
    assert not pdfs.is_pdf(b"\xff\xd8\xff\xe0JFIF")


@pytest.mark.parametrize("rotation, expected", [
    (0, (10, 20, 30, 40)),      # x: 10..30；y: 100-80=20 .. 100-60=40
    (90, (60, 10, 80, 30)),     # 顺时针 90°：新 x = h0 - y，新 y = x
    (180, (170, 60, 190, 80)),
    (270, (20, 170, 40, 190)),
])
def test_to_pixel_box(rotation, expected):
    # 页面 200 × 100 pt，比例 1；字框 PDF 坐标 left=10 bottom=60 right=30 top=80
    assert to_pixel_box((10, 60, 30, 80), (0, 0, 200, 100), 1.0, rotation) == pytest.approx(expected)


def test_to_pixel_box_scale_and_cropbox_offset():
    assert to_pixel_box((60, 60, 70, 70), (50, 50, 150, 150), 2.0, 0) == pytest.approx((20, 160, 40, 180))


def test_text_layer_problem():
    good = word("丙氨酸氨基转移酶", 0) + word("36.09U/L7-40abc", 200)
    assert text_layer_problem(good) is None
    assert "没有文字层" in text_layer_problem(word("abc", 0))
    assert "隐藏" in text_layer_problem(good[:3], invisible=40)
    assert "方向" in text_layer_problem(good, rotated=10)
    assert "乱码" in text_layer_problem(good + [ch("�", 500)] * 3)
    assert "没有中文" in text_layer_problem(word("ALT 36.09 U/L 7-40 AST 20", 0))


def test_group_chars_splits_columns_and_keeps_order():
    chars = word("36.09", 300) + word("丙氨酸", 50) + word("U/L", 400) + word("血常规", 50, y=60)
    segs = group_chars(chars)
    assert [s["text"] for s in segs] == ["血常规", "丙氨酸", "36.09", "U/L"]
    assert segs[1]["bbox"] == [50, 100, 86, 112]


def test_group_chars_small_gap_is_space_large_gap_splits():
    chars = word("Hb", 0) + word("A1c", 28)  # 间隔 4 = 1/3 字高 → 空格
    assert [s["text"] for s in group_chars(chars)] == ["Hb A1c"]
    chars = word("Hb", 0) + word("A1c", 40)  # 间隔 16 > 1 字高 → 两段
    assert [s["text"] for s in group_chars(chars)] == ["Hb", "A1c"]


def test_group_chars_tolerates_jitter_and_drops_whitespace():
    chars = [ch("1", 0, 100), ch(" ", 12, 100), ch("2", 12, 103), ch("3", 24, 98)]
    assert [s["text"] for s in group_chars(chars)] == ["123"]


def test_group_chars_drops_double_drawn_bold():
    chars = word("肌酐", 0) + [ch("肌", 0.5, 100.3), ch("酐", 12.5, 100.3)]
    assert [s["text"] for s in group_chars(chars)] == ["肌酐"]


def test_group_chars_marks_superscript():
    chars = word("10", 0) + [PdfChar("9", (24, 98, 30, 105))] + word("/L", 31)
    assert [s["text"] for s in group_chars(chars)] == ["10^9/L"]


def test_render_scale_caps_long_side_and_dpi():
    assert pdfs.render_scale(595, 842) == pytest.approx(3000 / 842)
    assert pdfs.render_scale(200, 300) == pytest.approx(300 / 72)


# —— 生成的 PDF ——
def _place(rotation, x, y, w=595, h=842):
    """最终看到的页面上的位置 → 未旋转的 PDF 坐标。"""
    return {0: (x, y), 90: (w - y, x), 180: (w - x, h - y), 270: (y, h - x)}[rotation]


def _report_pdf(rotation=0, invisible=False) -> bytes:
    b = PdfBuilder()
    p = b.page(rotation=rotation)
    cells = [("某某市人民医院检验报告单", 150, 780), ("丙氨酸氨基转移酶", 50, 600), ("36.09", 250, 600),
             ("U/L", 320, 600), ("7-40", 400, 600), ("葡萄糖", 50, 580), ("5.2", 250, 580),
             ("mmol/L", 320, 580), ("3.9-6.1", 400, 580)]
    for text, x, y in cells:
        b.text(p, text, *_place(rotation, x, y), angle=rotation, invisible=invisible)
    b.finish(p)
    return b.to_bytes()


@needs_font
@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_text_layer_matches_rendered_image(rotation):
    doc = pdfs.open_pdf(_report_pdf(rotation))
    page = pdfs.extract_page(doc, 0)
    assert page.problem is None
    assert [ln["text"] for ln in page.lines] == ["某某市人民医院检验报告单", "丙氨酸氨基转移酶", "36.09", "U/L", "7-40",
                                                 "葡萄糖", "5.2", "mmol/L", "3.9-6.1"]
    w, h = page.image.size
    assert (w > h) == (rotation in (90, 270))
    dark = np.asarray(page.image.convert("L")) < 128
    inside = sum(dark[y1:y2, x1:x2].sum() for x1, y1, x2, y2 in (ln["bbox"] for ln in page.lines))
    assert inside == dark.sum() > 0  # 渲染出来的每个文字像素都落在文字框里


@needs_font
def test_invisible_text_layer_is_not_used():
    page = pdfs.extract_page(pdfs.open_pdf(_report_pdf(invisible=True)), 0)
    assert page.lines is None and "隐藏" in page.problem


def test_scanned_pdf_has_no_text_layer():
    page = pdfs.extract_page(pdfs.open_pdf(image_pdf()), 0)
    assert page.lines is None and "没有文字层" in page.problem
    assert max(page.image.size) <= pdfs.MAX_RENDER_LONG_SIDE


def test_open_pdf_rejects_garbage():
    with pytest.raises(pdfs.InvalidPdf):
        pdfs.open_pdf(b"%PDF-1.4 not really")


# —— 上传时展开 PDF ——
def _upload(data: bytes, name: str) -> UploadFile:
    return UploadFile(file=io.BytesIO(data), filename=name)


def _multi_page_pdf(n: int) -> bytes:
    b = PdfBuilder()
    for _ in range(n):
        b.finish(b.page())
    return b.to_bytes()


def test_parse_files_expands_pdf_and_counts_pages(monkeypatch):
    from app.routers import reports

    monkeypatch.setattr(reports.settings, "max_pdf_pages", 3)
    parsed = reports._parse_files([_upload(image_pdf(), "a.pdf"), _upload(_multi_page_pdf(2), "b.pdf")], 1)
    assert [(p.ext, p.pdf_index, p.pdf_lines) for p in parsed] == [("png", 0, None), ("png", 0, None), ("png", 1, None)]
    assert parsed[1].pdf is parsed[2].pdf  # 同一个 PDF 只保存一次
    with pytest.raises(reports.UploadError, match="最多 3 页（PDF“c.pdf”有 3 页）"):
        reports._parse_files([_upload(image_pdf(), "a.pdf"), _upload(_multi_page_pdf(3), "c.pdf")], 1)
    with pytest.raises(reports.UploadError, match="最多 3 页"):  # 检查页“添加页”：已有 3 页
        reports._parse_files([_upload(image_pdf(), "a.pdf")], 4)


def test_parse_files_limits_photos_separately(monkeypatch):
    from app.routers import reports

    monkeypatch.setattr(reports.settings, "max_pages", 1)
    monkeypatch.setattr(reports.settings, "max_pdf_pages", 5)
    photo = io.BytesIO()
    from PIL import Image
    Image.new("RGB", (800, 1000), "white").save(photo, "JPEG")
    jpg = photo.getvalue()
    parsed = reports._parse_files([_upload(_multi_page_pdf(3), "a.pdf"), _upload(jpg, "p.jpg")], 1)
    assert len(parsed) == 4  # 照片 1 张 + PDF 3 页，合计不超过 5
    with pytest.raises(reports.UploadError, match="最多 1 张照片"):
        reports._parse_files([_upload(jpg, "p.jpg"), _upload(jpg, "q.jpg")], 1)
    with pytest.raises(reports.UploadError, match="最多 1 张照片"):  # 报告里已有 1 张照片
        reports._parse_files([_upload(jpg, "p.jpg")], 4, photos_before=1)


# —— 哪些页送去提取 ——
def _rows(*rows):
    from app.services.ocr_layout import Row
    out, lid = [], 1
    for cells in rows:
        out.append(Row(0, tuple(range(lid, lid + len(cells))), tuple(cells)))
        lid += len(cells)
    return out


HEADER = ("某某医院", "姓名：某某", "性别：男", "年龄：60岁")
FOOTER = ("某某医院", "第13-25页", "体检号：123")


def test_lab_rows():
    assert pdfs.is_lab_row(["白细胞计数", "9.17", "3.5-9.5", "*10^9/L"])
    assert pdfs.is_lab_row(["空腹葡萄糖", "6.8↑", "3.90-6.11", "mmol/L"])  # 箭头粘在结果上
    assert pdfs.is_lab_row(["C反应蛋白", "0.5", "<10", "mg/L"])
    assert pdfs.is_lab_row(["尿蛋白", "阴性", "阴性"])
    assert not pdfs.is_lab_row(["血压", "145/87 mmHg", "身高", "164.5 CM"])
    assert not pdfs.is_lab_row(["鼻部", "未见明显异常", "外鼻", "未见异常"])
    assert not pdfs.is_lab_row(["审核时间：2026-01-19", "检验师：某某"])


def test_classify_page():
    lab = _rows(HEADER, ("红细胞计数", "4.61", "4.3-5.8", "*10^12/L"), ("血红蛋白", "146", "130-175", "g/L"), FOOTER)
    assert pdfs.classify_page(lab) == pdfs.PageKind(True, "有 2 行检验结果")
    header_only = _rows(HEADER, ("检验项目名称", "检验结果", "参考范围", "单位"), ("同型半胱氨酸", "10.21", "≥60岁", "5.00-20.00"))
    assert pdfs.classify_page(header_only).extract
    image_page = _rows(HEADER, FOOTER)
    assert pdfs.classify_page(image_page) == pdfs.PageKind(False, "只有页眉页脚，内容是图片（影像报告等）")
    summary = _rows(HEADER, ("总检结论",), ("1. 血压升高",), ("2. 糖化血红蛋白增高，正常参考值为4.0-6.0%，建议复查",),
                    ("3. 脂肪肝",), ("建议：低盐饮食",), FOOTER)
    assert pdfs.classify_page(summary) == pdfs.PageKind(False, "没有检验结果表格（小结、文字描述等）")


def test_english_word_spaces_double_letters_and_bold():
    """英文 PDF：没有空格字符（PDFium 标出单词间隔），相邻两个 l 不是假粗体，粗体段带 bold。"""
    from app.services.pdfs import PdfChar, group_chars, text_layer_problem

    def chars(word_starts, text, x0=0.0, w=6.0, bold=False):
        out, x = [], x0
        for i, ch in enumerate(text):
            narrow = 2.7 if ch == "l" else w
            out.append(PdfChar(ch, (x, 0.0, x + narrow, 13.3), i in word_starts, bold))
            x += narrow + (1.0 if i + 1 in word_starts else 0.0)
        return out

    line = group_chars(chars({10}, "Collected on"))
    assert line[0]["text"] == "Collected on" and "bold" not in line[0]
    assert group_chars(chars(set(), "WBC", bold=True))[0]["bold"] is True
    fake_bold = [PdfChar("4", (0, 0, 5, 13)), PdfChar("4", (0.2, 0, 5.2, 13))]   # 同一个字画两遍
    assert group_chars(fake_bold)[0]["text"] == "4"
    english = chars({7, 14}, "Normal range: 4.00 - 10.00 K/uL Collected on Jan 08, 2025".replace(" ", ""))
    assert text_layer_problem(english) is None
    assert text_layer_problem(chars(set(), "Qwzxk" * 10)) == "文字层没有中文（可能是乱码）"
    # 不是 MyChart 的英文表格报告：有常见化验单英文词就信任文字层
    quest = chars(set(), "Test Result Flag Reference Range Glucose 92 65-99 mg/dL".replace(" ", ""))
    assert text_layer_problem(quest) is None
    assert text_layer_problem(chars(set(), "Test 92 65-99 mg/dL Qwzxk Qwzxk".replace(" ", "")))         == "文字层没有中文（可能是乱码）"   # 只有一个常见词不够
