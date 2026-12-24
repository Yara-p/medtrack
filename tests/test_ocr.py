"""ocr.py 的纯函数测试。真实 OCR 的集成测试默认跳过（加载模型要几秒），见文件末尾。"""
import os
from pathlib import Path

import cv2
import numpy as np
import pytest

from app.services.ocr import OcrLine, Orientation, parse_result, renumber_pages, rotation_code, to_ocr_json


# —— 方向 ——
def test_rotation_needs_confidence():
    assert rotation_code(Orientation(90, 0.93), 0.9) == cv2.ROTATE_90_COUNTERCLOCKWISE
    assert rotation_code(Orientation(180, 0.95), 0.9) == cv2.ROTATE_180
    assert rotation_code(Orientation(270, 0.95), 0.9) == cv2.ROTATE_90_CLOCKWISE
    # 实测：一张本来是正的屏幕照片被判成 180°（0.76），不能转
    assert rotation_code(Orientation(180, 0.76), 0.9) is None
    assert rotation_code(Orientation(0, 0.99), 0.9) is None


def test_rotation_direction_matches_paddlex():
    # PaddleX 标签 90 = 需要逆时针转 90°：把一张正图顺时针转 90° 后，应能转回原样
    img = np.arange(2 * 3 * 3, dtype=np.uint8).reshape(2, 3, 3)
    tilted = cv2.rotate(img, cv2.ROTATE_90_CLOCKWISE)
    assert np.array_equal(cv2.rotate(tilted, rotation_code(Orientation(90, 1.0), 0.9)), img)


# —— 结果转换 ——
def test_parse_result_drops_empty_and_rounds():
    res = {"rec_texts": ["ALT", "  ", "36.09"],
           "rec_scores": [0.99123456, 0.5, 0.97],
           "rec_boxes": [np.array([1, 2, 3, 4]), np.array([0, 0, 1, 1]), np.array([5.7, 6, 7, 8])]}
    assert parse_result(res) == [OcrLine("ALT", (1, 2, 3, 4), 0.9912), OcrLine("36.09", (5, 6, 7, 8), 0.97)]


def test_to_ocr_json_continues_ids():
    lines = [OcrLine("a", (0, 0, 1, 1), 0.9), OcrLine("b", (1, 1, 2, 2), 0.8)]
    out = to_ocr_json(lines, first_id=11)
    assert out == [{"line_id": 11, "text": "a", "bbox": [0, 0, 1, 1], "confidence": 0.9},
                   {"line_id": 12, "text": "b", "bbox": [1, 1, 2, 2], "confidence": 0.8}]


def test_renumber_pages():
    p1 = [{"line_id": 1, "text": "a"}, {"line_id": 2, "text": "b"}]
    p2 = [{"line_id": 1, "text": "c"}]  # 重新识别后从 1 开始
    out = renumber_pages([p1, None, p2])
    assert [ln["line_id"] for ln in out[0]] == [1, 2]
    assert out[1] is None
    assert out[2] == [{"line_id": 3, "text": "c"}]
    assert p2[0]["line_id"] == 1  # 不修改输入


# —— 真实 OCR（可选）——
# 把照片放进 tests/fixtures/private/（已加入 .gitignore，不提交），然后：
#   $env:MEDTRACK_OCR_TEST="1"; .venv\Scripts\python.exe -m pytest tests/test_ocr.py -s
PRIVATE = Path(__file__).parent / "fixtures" / "private"
SAMPLES = sorted(p for p in PRIVATE.glob("*") if p.suffix.lower() in {".jpg", ".jpeg", ".png"}) if PRIVATE.exists() else []


@pytest.mark.skipif(os.environ.get("MEDTRACK_OCR_TEST") != "1" or not SAMPLES,
                    reason="真实 OCR 测试：设置 MEDTRACK_OCR_TEST=1 并在 tests/fixtures/private/ 放照片")
@pytest.mark.parametrize("path", SAMPLES, ids=lambda p: p.name)
def test_real_ocr(path):
    from app.services import images as imgsvc
    from app.services import ocr
    from app.services.ocr_layout import group_rows

    bgr = imgsvc.preprocess(imgsvc.pil_to_bgr(imgsvc.load_image(path.read_bytes()).image)).image
    bgr, orientation, _ = ocr.correct_orientation(bgr)
    lines = ocr.to_ocr_json(ocr.recognize(bgr), 1)
    rows = group_rows(lines)
    print(f"\n{path.name}: 方向 {orientation.angle}°({orientation.score:.2f})，{len(lines)} 段，{len(rows)} 行")
    for r in rows:
        print(f"  [{r.block}] {r.text}")
    assert lines, "没有识别出任何文字"
    assert all(0 <= ln["confidence"] <= 1 for ln in lines)
