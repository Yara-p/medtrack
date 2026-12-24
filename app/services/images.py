"""图片处理：读取校验、EXIF 转正、模糊检测、感知哈希、透视矫正。纯函数，不依赖数据库。

注意：OpenCV 的 imread / imwrite 在 Windows 上不支持含中文的路径，
所以这里统一用 imdecode / imencode 读写字节。
"""
from __future__ import annotations

import io
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional, TypeVar

import cv2
import imagehash
import numpy as np
from PIL import Image, ImageOps, UnidentifiedImageError

# Pillow 识别出的格式 → 保存原图用的扩展名。MPO 是部分安卓手机拍出的多帧 JPEG
FORMAT_EXT = {"JPEG": "jpg", "MPO": "jpg", "PNG": "png", "WEBP": "webp", "BMP": "bmp", "TIFF": "tif"}

MIN_SIDE = 400               # 短边小于这个像素数，文字基本无法识别
BLUR_LONG_SIDE = 1600        # 模糊检测前统一缩放到这个长边，否则不同分辨率的分数不可比
DETECT_LONG_SIDE = 1000      # 找纸张边缘时用的缩略图尺寸
MAX_OUTPUT_LONG_SIDE = 3000  # 预处理后图片的最大长边，对 OCR 足够，也节省空间
THUMB_SIZE = 480


class InvalidImage(ValueError):
    """上传的文件不是可用的图片。message 直接显示给用户。"""


@dataclass
class LoadedImage:
    image: Image.Image  # RGB，已按 EXIF 方向转正
    ext: str


def _looks_like_heic(data: bytes) -> bool:
    return data[4:8] == b"ftyp" and data[8:12] in {b"heic", b"heix", b"heif", b"mif1", b"msf1", b"hevc"}


def load_image(data: bytes) -> LoadedImage:
    if not data:
        raise InvalidImage("文件是空的")
    try:
        img = Image.open(io.BytesIO(data))
        fmt = img.format or ""
        img.load()
    except Image.DecompressionBombError as e:
        raise InvalidImage("图片尺寸过大") from e
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError) as e:
        if _looks_like_heic(data):
            raise InvalidImage("暂不支持 HEIC 格式。请在 iPhone“设置 → 相机 → 格式”中选择“兼容性最佳”，"
                               "或在相册中导出为 JPEG") from e
        raise InvalidImage("无法识别的图片文件") from e
    ext = FORMAT_EXT.get(fmt)
    if ext is None:
        raise InvalidImage(f"不支持的图片格式：{fmt}")
    # 按手机拍照时记录的方向转正（只靠重力感应，平放拍摄时可能不准，第 5 步再按文字方向判断）
    img = ImageOps.exif_transpose(img).convert("RGB")
    if min(img.size) < MIN_SIDE:
        raise InvalidImage("图片分辨率太低，请靠近一些拍，或上传原图")
    return LoadedImage(img, ext)


# —— 格式转换与读写 ——
def pil_to_bgr(img: Image.Image) -> np.ndarray:
    return cv2.cvtColor(np.asarray(img.convert("RGB")), cv2.COLOR_RGB2BGR)


def read_bgr(path: Path) -> np.ndarray:
    arr = cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
    if arr is None:
        raise InvalidImage(f"无法读取 {path.name}")
    return arr


def write_jpeg(bgr: np.ndarray, path: Path, quality: int = 92) -> None:
    """先写临时文件再改名，处理进度按文件是否存在来统计，不会读到写了一半的图。"""
    ok, buf = cv2.imencode(".jpg", bgr, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        raise OSError("JPEG 编码失败")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(buf.tobytes())
    tmp.replace(path)


def make_thumbnail(src: Path, dst: Path, size: int = THUMB_SIZE) -> None:
    with Image.open(src) as im:
        thumb = ImageOps.exif_transpose(im).convert("RGB")
        thumb.thumbnail((size, size))
        tmp = dst.with_name(dst.name + ".tmp")
        thumb.save(tmp, "JPEG", quality=80)
    tmp.replace(dst)


def resize_long_side(bgr: np.ndarray, long_side: int) -> np.ndarray:
    h, w = bgr.shape[:2]
    scale = long_side / max(h, w)
    if abs(scale - 1) < 1e-3:
        return bgr
    interp = cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR
    return cv2.resize(bgr, (max(1, round(w * scale)), max(1, round(h * scale))), interpolation=interp)


def cap_long_side(bgr: np.ndarray, max_side: int = MAX_OUTPUT_LONG_SIDE) -> np.ndarray:
    return bgr if max(bgr.shape[:2]) <= max_side else resize_long_side(bgr, max_side)


def rotate_clockwise(bgr: np.ndarray) -> np.ndarray:
    return cv2.rotate(bgr, cv2.ROTATE_90_CLOCKWISE)


# —— 模糊检测 ——
def blur_score(bgr: np.ndarray) -> float:
    """拉普拉斯方差：越大越清晰。先缩放到统一尺寸再算。"""
    gray = cv2.cvtColor(resize_long_side(bgr, BLUR_LONG_SIDE), cv2.COLOR_BGR2GRAY)
    return float(cv2.Laplacian(gray, cv2.CV_64F).var())


# —— 感知哈希（重复图片）——
def phash_hex(img: Image.Image) -> str:
    return str(imagehash.phash(img))


def hash_distance(a: str, b: str) -> int:
    """两个哈希的汉明距离（0–64）。哈希无效时返回 64，视为完全不同。"""
    try:
        return int(imagehash.hex_to_hash(a) - imagehash.hex_to_hash(b))
    except (ValueError, TypeError, AttributeError):
        return 64


K = TypeVar("K")


def find_similar(target: str, candidates: Iterable[tuple[K, str]], max_distance: int) -> list[tuple[K, int]]:
    """返回 [(key, 距离)]，按距离从近到远。"""
    hits = [(key, d) for key, h in candidates if (d := hash_distance(target, h)) <= max_distance]
    return sorted(hits, key=lambda x: x[1])


# —— 透视矫正 ——
def order_corners(pts: np.ndarray) -> np.ndarray:
    """把四个点排成 左上、右上、右下、左下。按绕中心的角度排序，纸张倾斜 45° 也不会出错。"""
    pts = np.asarray(pts, dtype=np.float32).reshape(4, 2)
    c = pts.mean(axis=0)
    pts = pts[np.argsort(np.arctan2(pts[:, 1] - c[1], pts[:, 0] - c[0]))]  # 图像坐标 y 向下：顺时针
    start = int(np.argmin(pts.sum(axis=1)))
    return np.roll(pts, -start, axis=0)


def _angles_ok(quad: np.ndarray, lo: float = 45, hi: float = 135) -> bool:
    """四个内角都在合理范围内，排除细长、扭曲的误检。"""
    for i in range(4):
        p, a, b = quad[i], quad[i - 1], quad[(i + 1) % 4]
        v1, v2 = a - p, b - p
        cos = float(np.dot(v1, v2) / (np.linalg.norm(v1) * np.linalg.norm(v2) + 1e-9))
        if not lo <= math.degrees(math.acos(max(-1.0, min(1.0, cos)))) <= hi:
            return False
    return True


def find_document_quad(bgr: np.ndarray, min_area_ratio: float = 0.2,
                       max_area_ratio: float = 0.95) -> Optional[np.ndarray]:
    """找照片中纸张的四个角（原图坐标）。找不到可靠的四边形时返回 None。

    纸张占满整个画面（> max_area_ratio）时也返回 None：这时没有需要矫正的背景。
    """
    small = resize_long_side(bgr, DETECT_LONG_SIDE)
    scale = max(bgr.shape[:2]) / max(small.shape[:2])
    gray = cv2.GaussianBlur(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY), (5, 5), 0)
    edges = cv2.dilate(cv2.Canny(gray, 50, 150), np.ones((3, 3), np.uint8), iterations=2)
    contours, _ = cv2.findContours(edges, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    img_area = small.shape[0] * small.shape[1]

    for c in sorted(contours, key=cv2.contourArea, reverse=True)[:5]:
        area = cv2.contourArea(c)
        if area < min_area_ratio * img_area:
            break
        approx = cv2.approxPolyDP(c, 0.02 * cv2.arcLength(c, True), True)
        if len(approx) != 4 or not cv2.isContourConvex(approx):
            continue
        if area > max_area_ratio * img_area:
            return None
        quad = order_corners(approx.reshape(4, 2).astype(np.float32))
        if _angles_ok(quad):
            return quad * scale
    return None


def warp_to_rect(bgr: np.ndarray, quad: np.ndarray) -> np.ndarray:
    tl, tr, br, bl = quad
    w = int(round(max(np.linalg.norm(br - bl), np.linalg.norm(tr - tl))))
    h = int(round(max(np.linalg.norm(tr - br), np.linalg.norm(tl - bl))))
    dst = np.array([[0, 0], [w - 1, 0], [w - 1, h - 1], [0, h - 1]], dtype=np.float32)
    m = cv2.getPerspectiveTransform(quad.astype(np.float32), dst)
    return cv2.warpPerspective(bgr, m, (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)


@dataclass
class Preprocessed:
    image: np.ndarray
    perspective_corrected: bool


def preprocess(bgr: np.ndarray) -> Preprocessed:
    """透视矫正（找得到纸张边缘时）+ 限制尺寸。不做二值化、锐化：PaddleOCR 在自然图像上效果更好。"""
    quad = find_document_quad(bgr)
    out = warp_to_rect(bgr, quad) if quad is not None else bgr
    return Preprocessed(cap_long_side(out), quad is not None)
