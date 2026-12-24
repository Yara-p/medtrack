"""被截断（看不全）的表格行：不录入（2026-11-17，用户要求）。纯函数，不依赖数据库。

实例（测试环境检查单 #1，拍电脑屏幕）：表格第一行“间接胆红素”的上半截被网页的标签栏挡住，
实际是 7.80，OCR 读成了 1.80，而且置信度 0.97——看起来可信，所以最危险。

判断（同一栏里、检验结果行 ≥ 4 行时才判断，两条都要满足）：
1. 这一行的字比同一栏其他检验结果行矮：文字框高度中位数 < TRUNC_HEIGHT_RATIO × 同栏中位数；
2. 它贴着遮挡物或图片边缘：上方（或下方）紧挨着一行不是检验结果的文字（界面、标签栏），
   两者的间距 ≤ max(2 px, TRUNC_GAP_RATIO × 同栏检验结果行之间的典型间距)；或者文字框贴着图片上 / 下边缘。
只有表格首尾和遮挡物交界处会被判断，表格中间的行（上下都是检验结果）不会。
"""
from __future__ import annotations

import statistics
from typing import Optional

from app.services.ocr_layout import Row

TRUNC_HEIGHT_RATIO = 0.9
TRUNC_GAP_RATIO = 0.3
TRUNC_MIN_LAB_ROWS = 4
EDGE_PX = 3


def _geom(row: Row, lines: dict[int, dict]) -> Optional[tuple[float, float, float]]:
    boxes = [lines[i]["bbox"] for i in row.line_ids if i in lines]
    if not boxes:
        return None
    return min(b[1] for b in boxes), max(b[3] for b in boxes), statistics.median(b[3] - b[1] for b in boxes)


def truncated_rows(rows: list[Row], lines: dict[int, dict], page_height: Optional[int]) -> dict[int, str]:
    """{行号（rows 的下标）: 原因}。lines：line_id → OCR 段（含 bbox）。"""
    from app.services.pdfs import is_lab_row

    out: dict[int, str] = {}
    blocks: dict[int, list[int]] = {}
    for i, r in enumerate(rows):
        blocks.setdefault(r.block, []).append(i)
    for idx in blocks.values():
        geo = {i: _geom(rows[i], lines) for i in idx}
        lab = [i for i in idx if geo[i] and is_lab_row(list(rows[i].cells))]
        if len(lab) < TRUNC_MIN_LAB_ROWS:
            continue
        med_h = statistics.median(geo[i][2] for i in lab)
        lab_set = set(lab)
        gaps = [geo[b][0] - geo[a][1] for a, b in zip(idx, idx[1:])
                if a in lab_set and b in lab_set and geo[b][0] - geo[a][1] > 0]
        if not gaps:
            continue
        tight = max(2.0, TRUNC_GAP_RATIO * statistics.median(gaps))
        for k, i in enumerate(idx):
            if i not in lab_set or geo[i][2] >= TRUNC_HEIGHT_RATIO * med_h:
                continue
            top, bottom, _ = geo[i]
            above = idx[k - 1] if k > 0 else None
            below = idx[k + 1] if k + 1 < len(idx) else None
            if top <= EDGE_PX:
                out[i] = "贴着图片上边缘"
            elif page_height and bottom >= page_height - EDGE_PX:
                out[i] = "贴着图片下边缘"
            elif above is not None and above not in lab_set and geo[above] and top - geo[above][1] <= tight:
                out[i] = "上半截被挡住"
            elif below is not None and below not in lab_set and geo[below] and geo[below][0] - bottom <= tight:
                out[i] = "下半截被挡住"
    return out
