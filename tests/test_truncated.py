"""truncated.py：图上被截断的表格行（按测试环境检查单 #1 的真实坐标）。"""
from app.services.ocr_layout import Row
from app.services.truncated import truncated_rows


def _row(block, lid, cells, top, bottom, heights=None):
    lines = {}
    for k, c in enumerate(cells):
        h = (heights or {}).get(k)
        lines[lid + k] = {"line_id": lid + k, "text": c, "bbox": [k * 100, top if h is None else bottom - h, k * 100 + 80, bottom]}
    return Row(block, tuple(lines), tuple(cells)), lines


def _page(cut_top_gap):
    rows, lines = [], {}
    spec = [(["七项[2026-11-11]×", "血常规[2026-11-11]X", "肝功能、肾功能"], 534, 561),
            (["11", "间按胆红系", "IBIL", "1.80", "μmol/L", "3.4-17.00"], 561 + cut_top_gap, 579),
            (["12", "总蛋白", "Prot", "65.5", "g/L", "65-85"], 589, 614),
            (["13", "白蛋白", "ALB", "41.5", "g/L", "40-55"], 624, 646),
            (["14", "球蛋白", "GLB", "24.0", "g/L", "20-40"], 657, 680),
            (["15", "葡萄糖", "GLU", "5.2", "mmol/L", "3.9-6.1"], 690, 713)]
    for n, (cells, top, bottom) in enumerate(spec):
        r, ln = _row(0, n * 10 + 1, cells, top, bottom)
        rows.append(r)
        lines.update(ln)
    return rows, lines


def test_row_cut_by_overlay_is_found():
    rows, lines = _page(0)
    assert truncated_rows(rows, lines, 1707) == {1: "上半截被挡住"}


def test_full_height_row_with_normal_gap_is_kept():
    rows, lines = _page(6)       # 和上面的界面有正常间距
    assert truncated_rows(rows, lines, 1707) == {}


def test_short_row_touching_bottom_edge():
    rows, lines = _page(6)
    r, ln = _row(0, 100, ["16", "尿素", "UREA", "5.0", "mmol/L", "2.9-8.2"], 1690, 1706)
    rows.append(r)
    lines.update(ln)
    assert truncated_rows(rows, lines, 1707) == {6: "贴着图片下边缘"}


def test_too_few_lab_rows_not_judged():
    rows, lines = _page(0)
    assert truncated_rows(rows[:4], lines, 1707) == {}
