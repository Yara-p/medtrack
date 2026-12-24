"""测试用：用 pypdfium2 现场生成 PDF（不依赖私人样例）。中文要用系统字体，找不到时测试跳过。"""
import ctypes
import io
import math
from pathlib import Path
from typing import Optional

import pypdfium2 as pdfium
import pypdfium2.raw as raw
from PIL import Image

CJK_FONTS = [Path(r"C:\Windows\Fonts\simhei.ttf"), Path(r"C:\Windows\Fonts\simsun.ttc"),
             Path("/usr/share/fonts/truetype/wqy/wqy-microhei.ttc")]


def cjk_font() -> Optional[Path]:
    return next((p for p in CJK_FONTS if p.exists() and p.suffix == ".ttf"), None)


class PdfBuilder:
    def __init__(self):
        self.doc = pdfium.PdfDocument.new()
        self._keep = []  # 字体数据要活到保存为止
        self.font = None
        path = cjk_font()
        if path is not None:
            data = path.read_bytes()
            buf = (ctypes.c_uint8 * len(data)).from_buffer_copy(data)
            self._keep.append(buf)
            self.font = raw.FPDFText_LoadFont(self.doc.raw, buf, len(data), raw.FPDF_FONT_TRUETYPE, True)

    def page(self, width=595, height=842, rotation=0):
        p = self.doc.new_page(width, height)
        if rotation:
            raw.FPDFPage_SetRotation(p.raw, rotation // 90)
        return p

    def text(self, page, text, x, y, size=12, angle=0, invisible=False):
        """angle：字逆时针转多少度（页面 /Rotate 90 时要画成 90 才是正的）。"""
        if self.font is not None:
            obj = raw.FPDFPageObj_CreateTextObj(self.doc.raw, self.font, size)
        else:
            obj = raw.FPDFPageObj_NewTextObj(self.doc.raw, b"Helvetica", size)
        b = (text + "\0").encode("utf-16-le")
        sbuf = ctypes.create_string_buffer(b, len(b))
        raw.FPDFText_SetText(obj, ctypes.cast(sbuf, raw.FPDF_WIDESTRING))
        if invisible:
            raw.FPDFTextObj_SetTextRenderMode(obj, raw.FPDF_TEXTRENDERMODE_INVISIBLE)
        a = math.radians(angle)
        raw.FPDFPageObj_Transform(obj, math.cos(a), math.sin(a), -math.sin(a), math.cos(a), x, y)
        raw.FPDFPage_InsertObject(page.raw, obj)

    def finish(self, page):
        raw.FPDFPage_GenerateContent(page.raw)

    def to_bytes(self) -> bytes:
        buf = io.BytesIO()
        self.doc.save(buf)
        return buf.getvalue()


def image_pdf(size=(1240, 1754)) -> bytes:
    """没有文字层的“扫描件” PDF。"""
    buf = io.BytesIO()
    Image.new("RGB", size, "white").save(buf, "PDF", resolution=150)
    return buf.getvalue()
