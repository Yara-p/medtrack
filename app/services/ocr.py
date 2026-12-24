"""OCR：文档方向判断 + PaddleOCR 文字识别。

- 方向由我们自己判断并旋转、保存处理后的图，再关掉 PaddleOCR 内部的转向做识别，
  这样 bbox 一定对应保存和显示的那张图。
- PaddleOCR 很重（加载几秒、占 1–2 GB 内存），第一次用到时才加载，之后复用。
  只在后台任务里调用（pipeline 的全局锁保证同时只跑一份）。
- 行合并（分栏、按倾斜串行）在 ocr_layout.py，纯函数。
"""
from __future__ import annotations

import logging
import os
import threading
from dataclasses import dataclass
from typing import Any, Iterable, Optional

import cv2
import numpy as np

from app.config import settings

log = logging.getLogger(__name__)

# PaddleX 的方向标签：图片需要逆时针旋转这么多度才是正的
_ROTATE_CODES = {90: cv2.ROTATE_90_COUNTERCLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_CLOCKWISE}


@dataclass(frozen=True)
class Orientation:
    angle: int    # 0 / 90 / 180 / 270
    score: float


@dataclass(frozen=True)
class OcrLine:
    text: str
    bbox: tuple[int, int, int, int]  # x1, y1, x2, y2（处理后的图上的像素坐标）
    confidence: float
    bold: bool = False  # 只有 PDF 文字层有（字重），OCR 没有


# —— 纯函数 ——
def rotation_code(o: Orientation, min_score: float) -> Optional[int]:
    """需要旋转时返回 cv2.rotate 的参数，否则 None。置信度不够时不转：误转比不转更糟。"""
    if o.angle == 0 or o.score < min_score:
        return None
    return _ROTATE_CODES.get(o.angle)


def parse_result(res: Any) -> list[OcrLine]:
    """把 PaddleOCR 的一页结果转成 OcrLine，去掉空文本。"""
    lines = []
    for text, score, box in zip(res["rec_texts"], res["rec_scores"], res["rec_boxes"]):
        text = str(text).strip()
        if not text:
            continue
        x1, y1, x2, y2 = (int(v) for v in box)
        lines.append(OcrLine(text, (x1, y1, x2, y2), round(float(score), 4)))
    return lines


def to_ocr_json(lines: Iterable[OcrLine], first_id: int) -> list[dict[str, Any]]:
    """line_id 在整份报告内连续编号（第 2 页接着第 1 页），LLM 引用时不会混淆页码。"""
    return [{"line_id": first_id + i, "text": ln.text, "bbox": list(ln.bbox), "confidence": ln.confidence,
             **({"bold": True} if ln.bold else {})} for i, ln in enumerate(lines)]


def renumber_pages(pages_ocr: list[Optional[list[dict[str, Any]]]]) -> list[Optional[list[dict[str, Any]]]]:
    """按页序重新连续编号（某页重新识别后调用）。返回新列表，不修改输入。"""
    out, next_id = [], 1
    for lines in pages_ocr:
        if lines is None:
            out.append(None)
            continue
        out.append([{**ln, "line_id": next_id + i} for i, ln in enumerate(lines)])
        next_id += len(lines)
    return out


# —— PaddleOCR ——
_engine_lock = threading.Lock()
_engine: Optional[tuple[Any, Any]] = None


def _get_engine() -> tuple[Any, Any]:
    global _engine
    with _engine_lock:
        if _engine is None:
            # 跳过每次启动时对模型下载站的联网检查（模型已缓存在本地）
            os.environ.setdefault("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", "True")
            from paddleocr import DocImgOrientationClassification, PaddleOCR

            log.info("加载 OCR 模型：%s / %s", settings.ocr_det_model, settings.ocr_rec_model)
            ori = DocImgOrientationClassification(model_name="PP-LCNet_x1_0_doc_ori")
            ocr = PaddleOCR(
                lang="ch",
                text_detection_model_name=settings.ocr_det_model,
                text_recognition_model_name=settings.ocr_rec_model,
                use_doc_orientation_classify=False,  # 方向我们自己处理
                use_doc_unwarping=False,  # 第 4 步已做透视矫正，再去畸变会让坐标对不上
                # 关掉：整页方向已转正，逐行方向分类反而会把部分正的行翻转 180°（实测 mmol/L → 1/iomm）
                use_textline_orientation=False,
            )
            _engine = (ori, ocr)
        return _engine


_orient_lock = threading.Lock()  # 上传请求和后台识别可能同时判断方向，模型不保证线程安全


def detect_orientation(bgr: np.ndarray) -> Orientation:
    ori, _ = _get_engine()
    with _orient_lock:
        r = list(ori.predict(bgr))[0]
    return Orientation(int(r["label_names"][0]), float(r["scores"][0]))


def correct_orientation(bgr: np.ndarray) -> tuple[np.ndarray, Orientation, bool]:
    """返回 (图, 判断结果, 是否旋转了)。"""
    o = detect_orientation(bgr)
    code = rotation_code(o, settings.ocr_orientation_min_score)
    if code is None:
        return bgr, o, False
    return cv2.rotate(bgr, code), o, True


def recognize(bgr: np.ndarray) -> list[OcrLine]:
    _, ocr = _get_engine()
    return parse_result(list(ocr.predict(bgr))[0])
