"""图片预处理测试。全部用合成图片，不需要真实检查单。"""
import io

import cv2
import numpy as np
import pytest
from PIL import Image

from app.services import images as im


def make_doc(w=900, h=1200, seed=0, text_seed=None) -> np.ndarray:
    """白纸黑字的合成检查单。"""
    rng = np.random.default_rng(seed if text_seed is None else text_seed)
    img = np.full((h, w, 3), 250, np.uint8)
    for i, y in enumerate(range(80, h - 40, 34)):
        line = f"ITEM{i:02d}  {rng.integers(1, 500)}.{rng.integers(0, 9)}  mmol/L  3.5-5.5"
        cv2.putText(img, line, (40, y), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (20, 20, 20), 2, cv2.LINE_AA)
    return img


def encode(bgr, fmt="JPEG", orientation=None) -> bytes:
    pil = Image.fromarray(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
    buf = io.BytesIO()
    if orientation:
        exif = Image.Exif()
        exif[0x0112] = orientation
        pil.save(buf, fmt, exif=exif)
    else:
        pil.save(buf, fmt)
    return buf.getvalue()


# —— 读取与校验 ——
def test_rejects_garbage_and_empty():
    with pytest.raises(im.InvalidImage):
        im.load_image(b"not an image")
    with pytest.raises(im.InvalidImage):
        im.load_image(b"")


def test_heic_gets_specific_message():
    fake = b"\x00\x00\x00\x18ftypheic" + b"\x00" * 64
    with pytest.raises(im.InvalidImage, match="HEIC"):
        im.load_image(fake)


def test_rejects_tiny_image():
    with pytest.raises(im.InvalidImage, match="分辨率"):
        im.load_image(encode(np.full((200, 300, 3), 255, np.uint8), "PNG"))


def test_format_extension():
    doc = make_doc()
    assert im.load_image(encode(doc, "JPEG")).ext == "jpg"
    assert im.load_image(encode(doc, "PNG")).ext == "png"


def test_exif_orientation_applied():
    # 横着存的像素 + EXIF 标记“顺时针转 90° 显示” → 读出来应是竖的
    wide = make_doc(1200, 900)
    loaded = im.load_image(encode(wide, orientation=6))
    assert loaded.image.size == (900, 1200)


# —— 模糊检测 ——
def test_blur_score_separates_sharp_and_blurred():
    sharp = make_doc()
    blurred = cv2.GaussianBlur(sharp, (0, 0), 4)
    s, b = im.blur_score(sharp), im.blur_score(blurred)
    assert s > 5 * b
    assert b < 100 < s  # 100 是 config.blur_threshold 的默认值


def test_blur_score_comparable_across_resolutions():
    doc = make_doc()
    big = cv2.resize(doc, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
    ratio = im.blur_score(big) / im.blur_score(doc)
    assert 0.5 < ratio < 2


# —— 感知哈希 ——
def test_same_photo_reencoded_is_duplicate():
    doc = make_doc()
    a = im.load_image(encode(doc)).image
    # 同一张图压缩质量更低、稍微变亮
    brighter = cv2.convertScaleAbs(doc, alpha=1.0, beta=10)
    buf = io.BytesIO()
    Image.fromarray(cv2.cvtColor(brighter, cv2.COLOR_BGR2RGB)).save(buf, "JPEG", quality=50)
    b = im.load_image(buf.getvalue()).image
    assert im.hash_distance(im.phash_hex(a), im.phash_hex(b)) <= 5


def test_different_image_not_duplicate():
    doc = make_doc()
    other = np.zeros((1200, 900, 3), np.uint8)
    cv2.circle(other, (450, 600), 300, (255, 255, 255), -1)
    ha = im.phash_hex(Image.fromarray(doc))
    hb = im.phash_hex(Image.fromarray(other))
    assert im.hash_distance(ha, hb) > 5


def test_find_similar_sorted_and_filtered():
    h = im.phash_hex(Image.fromarray(make_doc()))
    hits = im.find_similar(h, [("same", h), ("bad", "zz"), ("none", "0" * 16)], max_distance=5)
    assert hits[0] == ("same", 0)
    assert all(k != "bad" for k, _ in hits)


def test_invalid_hash_distance():
    assert im.hash_distance("", "abcd") == 64


# —— 透视矫正 ——
def order_check(q):
    tl, tr, br, bl = q
    return tl.sum() < br.sum() and tr[0] > tl[0] and bl[1] > tl[1]


def test_order_corners():
    pts = np.array([[880, 1080], [180, 120], [120, 1000], [820, 200]], np.float32)
    q = im.order_corners(pts)
    assert q.tolist() == [[180, 120], [820, 200], [880, 1080], [120, 1000]]


def test_order_corners_45_degrees():
    diamond = np.array([[500, 100], [900, 500], [500, 900], [100, 500]], np.float32)
    q = im.order_corners(diamond)
    assert len({tuple(p) for p in q.tolist()}) == 4  # 没有重复点


def photo_of_paper(quad):
    """把一张纸“拍”到深色桌面上，纸的四角落在 quad。"""
    paper = make_doc(600, 800)
    canvas = np.full((1200, 1000, 3), (60, 70, 80), np.uint8)
    src = np.array([[0, 0], [599, 0], [599, 799], [0, 799]], np.float32)
    m = cv2.getPerspectiveTransform(src, np.array(quad, np.float32))
    warped = cv2.warpPerspective(paper, m, (1000, 1200))
    mask = cv2.warpPerspective(np.full((800, 600), 255, np.uint8), m, (1000, 1200))
    canvas[mask > 0] = warped[mask > 0]
    return canvas


def test_finds_and_flattens_tilted_paper():
    quad = [(180, 120), (820, 200), (880, 1080), (120, 1000)]
    found = im.find_document_quad(photo_of_paper(quad))
    assert found is not None
    assert np.abs(found - np.array(quad, np.float32)).max() < 15

    out = im.preprocess(photo_of_paper(quad))
    assert out.perspective_corrected
    # 矫正后缩放回纸张尺寸，应与原纸基本一致（背景被裁掉，文字横平竖直）
    restored = cv2.resize(out.image, (600, 800), interpolation=cv2.INTER_AREA)
    diff = cv2.absdiff(restored, make_doc(600, 800)).mean()
    assert diff < 25  # 不矫正时约 106


def test_paper_filling_frame_left_unchanged():
    doc = make_doc()
    out = im.preprocess(doc)
    assert not out.perspective_corrected
    assert out.image.shape == doc.shape


def test_cap_long_side():
    big = np.zeros((4000, 3000, 3), np.uint8)
    assert max(im.cap_long_side(big).shape[:2]) == im.MAX_OUTPUT_LONG_SIDE
    small = np.zeros((1000, 800, 3), np.uint8)
    assert im.cap_long_side(small) is small


def test_rotate_clockwise():
    assert im.rotate_clockwise(np.zeros((100, 60, 3), np.uint8)).shape == (60, 100, 3)


# —— 读写（含中文路径，Windows 上 cv2.imwrite 会失败）——
def test_jpeg_roundtrip_with_chinese_path(tmp_path):
    p = tmp_path / "中文目录" / "第1页.jpg"
    im.write_jpeg(make_doc(), p)
    assert im.read_bgr(p).shape == (1200, 900, 3)
    assert not p.with_name(p.name + ".tmp").exists()


def test_thumbnail(tmp_path):
    src = tmp_path / "a.jpg"
    im.write_jpeg(make_doc(), src)
    dst = tmp_path / "a_thumb.jpg"
    im.make_thumbnail(src, dst)
    with Image.open(dst) as t:
        assert max(t.size) == im.THUMB_SIZE
