"""把 OCR 文字行合并成表格行。纯函数，不依赖 PaddleOCR。

不能简单按纵坐标分组：照片会倾斜（实测一行从左到右漂 18 像素，而行高只有约 30 像素），
双栏报告左右两栏的行还会错开半行。所以：
1. 先分栏：找表头（“英文 项目名称 结果 参考值 单位”），同一表头行里词语重复出现处就是新一栏的开始；
   栏的分界线按页面倾斜方向倾斜。表头以上的内容（医院、姓名等）单独成一块。
2. 每栏内从左到右串行：每次接上与前一个框纵向重叠最多的右侧邻居，能跟着倾斜走。
3. 栏内的行按倾斜校正后的纵坐标排序。

行可以随时从 ocr_json 重新算出，不存数据库。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from statistics import median
from typing import Any, Iterable, Optional

# 表头词（去掉空白和冒号后完全相等才算）
HEADER_WORDS = {
    "英文", "英文名", "英文名称", "英文缩写", "缩写", "代号", "项目代号", "代码", "简称",
    "项目", "项目名称", "检验项目", "检验项目名称", "检测项目", "中文名", "中文名称", "名称",
    "结果", "检验结果", "检测结果", "测定结果", "结果值", "检验值",
    "参考", "参考值", "参考范围", "参考值范围", "参考区间", "生物参考区间",
    "单位", "提示", "结果提示", "标志", "序号", "no",
    "方法", "检测方法", "检验方法",
}
_MAX_WORD = max(map(len, HEADER_WORDS))
MIN_OVERLAP = 0.5  # 纵向重叠 / 较矮框的高度，达到才算同一行
_STRIP = re.compile(r"[\s:：.．]")


@dataclass(frozen=True)
class Box:
    line_id: int
    text: str
    x1: float
    y1: float
    x2: float
    y2: float

    @property
    def cx(self) -> float:
        return (self.x1 + self.x2) / 2

    @property
    def cy(self) -> float:
        return (self.y1 + self.y2) / 2

    @property
    def h(self) -> float:
        return max(self.y2 - self.y1, 1.0)


@dataclass(frozen=True)
class Row:
    block: int                 # 0 = 表头以上（或没找到表头时的整页）；之后每栏一块
    line_ids: tuple[int, ...]
    cells: tuple[str, ...]

    @property
    def text(self) -> str:
        return " | ".join(self.cells)


def to_boxes(lines: Iterable[dict[str, Any]]) -> list[Box]:
    return [Box(ln["line_id"], ln["text"], *map(float, ln["bbox"])) for ln in lines]


def header_tokens(text: str) -> Optional[list[str]]:
    """文字恰好由表头词拼成时返回这些词，否则 None。OCR 常把相邻表头词识别成一个框（“英文名项目名称”）。"""
    s = _STRIP.sub("", text).lower()
    if not s:
        return None
    # best[i] = s[:i] 的一种拆法
    best: list[Optional[list[str]]] = [[]] + [None] * len(s)
    for i in range(len(s)):
        if best[i] is None:
            continue
        for j in range(min(len(s), i + _MAX_WORD), i, -1):
            if best[j] is None and s[i:j] in HEADER_WORDS:
                best[j] = best[i] + [s[i:j]]
    return best[-1]


def _overlap(a: Box, b: Box, slope: float = 0.0) -> float:
    """纵向重叠 / 较矮框的高度。b 先按倾斜平移到 a 的位置再比较。"""
    dy = slope * (b.cx - a.cx)
    return (min(a.y2, b.y2 - dy) - max(a.y1, b.y1 - dy)) / min(a.h, b.h)


def _x_overlap(a: Box, b: Box) -> float:
    """水平重叠的像素数。相邻单元格的框常有少许重叠（实测 13 像素）。"""
    return max(0.0, min(a.x2, b.x2) - max(a.x1, b.x1))


def chain_rows(boxes: list[Box], slope: float = 0.0) -> list[list[Box]]:
    """按“左右相邻且纵向重叠”串成行，每行按 x 排序。slope 是页面倾斜（dy/dx），间距大的单元格靠它对齐。"""
    pending = sorted(boxes, key=lambda b: (b.cy, b.x1))
    used: set[int] = set()
    rows = []
    for seed in pending:
        if seed.line_id in used:
            continue
        used.add(seed.line_id)
        row = [seed]
        for direction in (1, -1):
            cur = seed
            while True:
                cands = [b for b in pending if b.line_id not in used and (b.cx - cur.cx) * direction > 0
                         and _x_overlap(cur, b) <= 0.5 * min(cur.x2 - cur.x1, b.x2 - b.x1)
                         and _overlap(cur, b, slope) >= MIN_OVERLAP]
                if not cands:
                    break
                # 最近的邻居；距离相同时取重叠更多的
                nxt = min(cands, key=lambda b: ((b.x1 - cur.x2) if direction == 1 else (cur.x1 - b.x2),
                                                -_overlap(cur, b, slope)))
                used.add(nxt.line_id)
                row.append(nxt)
                cur = nxt
        rows.append(sorted(row, key=lambda b: b.x1))
    return rows


def estimate_slope(rows: list[list[Box]]) -> float:
    """页面倾斜：同一行相邻框中心连线斜率（dy/dx）的中位数。"""
    slopes = []
    for row in rows:
        for a, b in zip(row, row[1:]):
            dx = b.cx - a.cx
            if dx > 0:
                slopes.append((b.cy - a.cy) / dx)
    return median(slopes) if slopes else 0.0


@dataclass(frozen=True)
class _Band:
    """一个表头行：其下方区域按 boundaries 分栏。"""
    x0: float
    y0: float
    boundaries: tuple[tuple[float, float], ...]  # 每条分界线经过的点 (x, y)
    header_ids: frozenset[int]  # 表头词本身一定属于这个表头的区域

    def contains(self, b: Box, slope: float, half_h: float) -> bool:
        return b.line_id in self.header_ids or b.cy >= self.y0 + slope * (b.cx - self.x0) - half_h

    def column_of(self, b: Box, slope: float) -> int:
        # 分界线垂直于行方向：x(y) = xb - slope * (y - yb)
        return sum(1 for xb, yb in self.boundaries if b.cx > xb - slope * (b.cy - yb))


def find_bands(boxes: list[Box], slope: float) -> list[_Band]:
    tokens = {b.line_id: t for b in boxes if (t := header_tokens(b.text))}
    bands = []
    for row in chain_rows([b for b in boxes if b.line_id in tokens], slope):
        # 合并的框按字数拆成几个词，各占一段 x
        words = []  # (词, x1, x2, cy)
        for b in row:
            toks = tokens[b.line_id]
            total, x = sum(map(len, toks)), b.x1
            for t in toks:
                w = (b.x2 - b.x1) * len(t) / total
                words.append((t, x, x + w, b.cy))
                x += w
        if len(words) < 2:
            continue
        boundaries, seen = [], set()
        for i, (word, x1, _, cy) in enumerate(words):
            if word in seen:  # 表头词重复出现 → 新一栏从这里开始
                _, _, px2, pcy = words[i - 1]
                boundaries.append(((px2 + x1) / 2, (pcy + cy) / 2))
                seen = set()
            seen.add(word)
        x0 = sum(b.cx for b in row) / len(row)
        y0 = sum(b.cy for b in row) / len(row)
        bands.append(_Band(x0, y0, tuple(boundaries), frozenset(b.line_id for b in row)))
    return sorted(bands, key=lambda bd: bd.y0)


def group_rows(lines: Iterable[dict[str, Any]]) -> list[Row]:
    boxes = to_boxes(lines)
    if not boxes:
        return []
    slope = estimate_slope(chain_rows(boxes))
    half_h = median(b.h for b in boxes) / 2
    bands = find_bands(boxes, slope)

    # 分块：0 = 表头以上；第 i 个表头下第 k 栏 = base[i] + k
    bases, n = [], 1
    for bd in bands:
        bases.append(n)
        n += len(bd.boundaries) + 1
    blocks: dict[int, list[Box]] = {}
    for b in boxes:
        block = 0
        for bd, base in zip(bands, bases):
            if bd.contains(b, slope, half_h):
                block = base + bd.column_of(b, slope)
        blocks.setdefault(block, []).append(b)

    out = []
    for block in sorted(blocks):
        rows = chain_rows(blocks[block], slope)
        x_ref = min(b.x1 for b in blocks[block])
        # 按倾斜校正到同一 x 处的纵坐标排序
        rows.sort(key=lambda r: sum(b.cy - slope * (b.cx - x_ref) for b in r) / len(r))
        out.extend(Row(block, tuple(b.line_id for b in r), tuple(b.text for b in r)) for r in rows)
    return out
