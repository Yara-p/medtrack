"""第 10 步趋势图 / 指标总览的纯函数。"""
from datetime import date, datetime

import pytest

from app.services import trends as t


def row(i=1, day="2026-01-10", value=5.2, **kw):
    base = dict(result_id=i, report_id=100 + i, sampled_at=datetime.fromisoformat(day), hospital="甲医院",
                result_type="numeric", raw_value=str(value), value_num=value, value_std=value, unit_std="mmol/L",
                unit_raw="mmol/L", ref_low=3.9, ref_high=6.1, ref_text="3.9-6.1")
    return t.Row(**{**base, **kw})


DAY = t.DAY_MS


def test_segments_midpoints_and_ends():
    days = [date(2026, 1, 1), date(2026, 1, 11), date(2026, 1, 31)]
    x = [t._ms(d) for d in days]
    assert t.segments(days) == [(x[0] - 5 * DAY, x[0] + 5 * DAY), (x[0] + 5 * DAY, x[1] + 10 * DAY),
                                (x[1] + 10 * DAY, x[2] + 10 * DAY)]


def test_segments_single_day_and_same_day_split():
    d = date(2026, 1, 1)
    x = t._ms(d)
    assert t.segments([d]) == [(x - 15 * DAY, x + 15 * DAY)]
    halves = t.segments([d, d])
    assert halves == [(x - 15 * DAY, x), (x, x + 15 * DAY)]
    assert t.segments([]) == []


def test_band_zones_both_bounds_and_one_sided():
    assert t.band_zones(3.9, 6.1, 0, 10) == [("low", 0, 3.9), ("normal", 3.9, 6.1), ("high", 6.1, 10)]
    assert t.band_zones(None, 5.2, 0, 10) == [("normal", 0, 5.2), ("high", 5.2, 10)]
    assert t.band_zones(1.04, None, 0, 3) == [("low", 0, 1.04), ("normal", 1.04, 3)]
    assert t.band_zones(None, None, 0, 10) == []
    # 截在纵轴范围内
    assert t.band_zones(3.9, 6.1, 4.0, 5.0) == [("normal", 4.0, 5.0)]


def test_y_extent_includes_reference_and_stays_non_negative():
    lo, hi = t.y_extent([row(value=7.0), row(2, value=5.0)])
    assert lo == 0 or lo < 3.9
    assert lo >= 0 and hi > 7.0
    neg = t.y_extent([row(value=-2.0, ref_low=None, ref_high=None)])
    assert neg[0] < -2.0 < neg[1]
    assert t.y_extent([]) == (0.0, 1.0)


def test_value_label_keeps_printed_decimals_or_three_significant():
    assert t.value_label(row(raw_value="5.20", value=5.2)) == "5.20"
    conv = row(raw_value="99", value_num=99.0, value_std=5.4945)
    assert t.value_label(conv) == "5.49"
    assert t.value_label(row(result_type="range", raw_value="<0.5", value=0.5, comparator="<")) == "<0.5"
    assert t.value_label(row(result_type="qualitative", value_std=None, value_text="阴性", raw_value="阴性")) == "阴性"


def test_split_rows_by_type_and_unit():
    rows = [row(1, value=5.0), row(2, "2026-02-01", unit_std=None, unit_raw="mg/dL", value=90.0),
            row(3, "2026-03-01", result_type="qualitative", value_std=None, value_text="阴性"),
            row(4, "2026-04-01", result_type="text", value_std=None, value_text="见附注")]
    s = t.split_rows(rows, "mmol/L")
    assert s.unit == "mmol/L" and [r.result_id for r in s.numeric] == [1]
    assert [r.result_id for r in s.qualitative] == [3]
    assert [(r.result_id, why.startswith("单位 mg/dL")) for r, why in s.other] == [(2, True), (4, False)]


def test_chart_unit_without_std_unit_takes_most_common():
    rows = [row(1, unit_std=None, unit_raw="S/CO"), row(2, unit_std=None, unit_raw="COI"),
            row(3, unit_std=None, unit_raw="COI")]
    assert t.chart_unit(rows, None) == "COI"
    assert t.chart_unit([row(result_type="qualitative", value_std=None)], None) is None
    ratio = [row(1, unit_std=None, unit_raw=None)]
    assert t.split_rows(ratio, None).unit == "" and len(t.split_rows(ratio, None).numeric) == 1


def test_numeric_chart_points_and_bands():
    rows = [row(2, "2026-02-01", value=7.0, is_abnormal=True, flag="high", hospital="乙", ref_low=None, ref_high=5.2,
                ref_text="<5.2"),
            row(1, "2026-01-01", value=0.5, raw_value="<0.5", result_type="range", comparator="<",
                ref_low=None, ref_high=None, ref_text="")]
    c = t.numeric_chart(rows, "mmol/L")
    p1, p2 = c["points"]
    assert (p1["label"], p1["hollow"], p1["dir"], p1["hospital"], p1["report_id"]) == ("<0.5", True, "none", "甲医院", 101)
    assert (p2["label"], p2["hollow"], p2["dir"], p2["hospital"]) == ("7.0", False, "high", "乙")
    # 第一个点没有参考范围 → 没有色带；第二个点只有上限 → 正常 + 偏高两块
    assert [b[4] for b in c["bands"]] == ["normal", "high"]
    assert all(b[0] == c["points"][0]["x"] + 31 * DAY // 2 for b in c["bands"])
    assert c["xmin"] < p1["x"] and c["xmax"] > p2["x"]


def test_direction_abnormal_without_direction():
    c = t.numeric_chart([row(is_abnormal=True, flag="abnormal")], "mmol/L")
    assert c["points"][0]["dir"] == "abnormal"
    assert t.numeric_chart([row(is_abnormal=False, flag="high")], "mmol/L")["points"][0]["dir"] == "none"


def test_qualitative_blocks_follow_stored_judgement():
    rows = [row(1, result_type="qualitative", value_std=None, value_text="阳性", raw_value="阳性", is_abnormal=False),
            row(2, "2026-03-01", result_type="qualitative", value_std=None, value_text="+", raw_value="+",
                is_abnormal=True, flag="abnormal")]
    b = t.qualitative_blocks(rows)
    assert [(x["label"], x["cls"], x["dir"]) for x in b] == [("阳性", "positive", "none"), ("+", "positive", "abnormal")]


META = {
    "GLU": t.ItemMeta("GLU", "葡萄糖", 10, "mmol/L", ((3, "血糖"), (5, "生化"))),
    "ALT": t.ItemMeta("ALT", "丙氨酸氨基转移酶", 1, "U/L", ((2, "肝功能"),)),
    "AST": t.ItemMeta("AST", "天冬氨酸氨基转移酶", 2, "U/L", ((2, "肝功能"),)),
    "CUSTOM_1": t.ItemMeta("CUSTOM_1", "自建项目", 10000, None, ()),
}


def test_overview_groups_by_first_category_and_sorts():
    data = {
        "GLU": [row(1, value=5.0), row(2, "2026-05-01", value=7.5, is_abnormal=True, flag="high")],
        "AST": [row(3, value=20, unit_std="U/L", raw_value="20")],
        "ALT": [row(4, value=30, unit_std="U/L", raw_value="30")],
        "CUSTOM_1": [row(5, result_type="qualitative", value_std=None, value_text="阴性", raw_value="阴性")],
        "GONE": [row(6)],
    }
    g = t.overview(data, META)
    # 有异常的分类在前（血糖 1 项异常过），其余按字典顺序
    assert [name for name, _ in g] == ["血糖", "肝功能", t.OTHER_CATEGORY]
    assert [s.code for s in g[1][1]] == ["ALT", "AST"]
    glu = g[0][1][0]
    assert (glu.count, glu.abnormal_count, glu.latest_label, glu.latest_unit, glu.latest_dir, glu.latest_report_id) == \
        (2, 1, "7.5", "mmol/L", "high", 102)
    assert glu.latest_date == date(2026, 5, 1)
    assert g[2][1][0].latest_label == "阴性" and g[2][1][0].latest_unit == ""


def test_overview_sorts_items_by_abnormal_count():
    ab = dict(is_abnormal=True, flag="high", unit_std="U/L")
    data = {"ALT": [row(1, unit_std="U/L"), row(2, "2026-05-01", **ab)],
            "AST": [row(3, **ab), row(4, "2026-05-01", **ab)],
            "GLU": [row(5, **{**ab, "unit_std": "mmol/L"})]}
    g = t.overview(data, META)
    assert [(name, [s.code for s in items]) for name, items in g] == [("肝功能", ["AST", "ALT"]), ("血糖", ["GLU"])]


def test_overview_only_abnormal_keeps_items_abnormal_once():
    data = {"GLU": [row(1, is_abnormal=True, flag="high"), row(2, "2026-05-01")], "ALT": [row(3)]}
    g = t.overview(data, META, only_abnormal=True)
    assert [(name, [s.code for s in items]) for name, items in g] == [("血糖", ["GLU"])]
    assert g[0][1][0].latest_dir == "none"


@pytest.mark.parametrize("v,raw,conv,out", [(5.0, "5", False, "5"), (0.123456, "", True, "0.123"),
                                             (1234.5, "", True, "1234"), (5.0, "", True, "5"),
                                             (5.0, "5.00", False, "5.00")])
def test_format_number(v, raw, conv, out):
    assert t.format_number(v, raw, conv) == out


def test_overview_only_codes_keeps_favorites():
    ab = dict(is_abnormal=True, flag="high")
    data = {"GLU": [row(1, **ab)], "ALT": [row(2, unit_std="U/L")], "AST": [row(3, unit_std="U/L")]}
    g = t.overview(data, META, only_codes={"ALT", "GLU"})
    assert [(name, [s.code for s in items]) for name, items in g] == [("血糖", ["GLU"]), ("肝功能", ["ALT"])]
    assert t.overview(data, META, only_abnormal=True, only_codes={"ALT"}) == []
    assert t.overview(data, META, only_codes=set()) == []


def test_reference_shown_in_the_same_unit_as_the_value():
    """肌酐报告印 mg/dL：数值换算成 μmol/L，参考范围也要用换算后的（不能“62.8 μmol/L”配“0.57-1.00”）。"""
    r = row(value=62.764, raw_value="0.71", value_num=0.71, unit_raw="mg/dL", unit_std="μmol/L",
            ref_low=50.388, ref_high=88.4, ref_text="0.57-1.00")
    assert t.value_label(r) == "62.8" and t.ref_label(r) == "50.4-88.4"
    assert t.numeric_chart([r], "μmol/L")["points"][0]["ref"] == "50.4-88.4"
    assert t.ref_label(row(value=3.0, raw_value="116", value_num=116, ref_low=None, ref_high=5.18,
                           ref_text="<=200")) == "≤5.18"
    assert t.ref_label(row(value=1.3, raw_value="50", value_num=50, ref_low=1.04, ref_high=None,
                           ref_text=">40")) == ">1.04"
    # 没换算：照报告原文；换算了但原文没有可用的上下限：也照原文
    assert t.ref_label(row(value=5.2, raw_value="5.2", value_num=5.2, ref_low=3.9, ref_high=6.1,
                           ref_text="3.9~6.1")) == "3.9~6.1"
    assert t.ref_label(row(value=3164.7, raw_value="35.8", value_num=35.8, ref_low=None, ref_high=None,
                           ref_text="NotEstab.")) == "NotEstab."


# —— 分享 PDF ——
def test_item_trend_data_chart_qual_table():
    rows = [row(2, "2026-03-01", 6.5, is_abnormal=True, flag="high"), row(1, "2026-01-10", 5.2),
            row(3, "2026-02-01", None, result_type="qualitative", raw_value="阴性", value_text="阴性", value_num=None,
                value_std=None)]
    d = t.item_trend_data(rows, "mmol/L")
    assert [p["date"] for p in d["chart"]["points"]] == ["2026-01-10", "2026-03-01"]
    assert [b["label"] for b in d["qual"]] == ["阴性"]
    assert [r.result_id for r, *_ in d["table"]] == [1, 3, 2]   # 按日期排
    assert d["table"][0][1:4] == ("5.2", "mmol/L", "甲医院") and d["count"] == 3


def test_item_trend_data_no_numbers_no_chart():
    d = t.item_trend_data([row(1, result_type="text", raw_value="见描述", value_num=None, value_std=None)], "mmol/L")
    assert d["chart"] is None and d["table"][0][4] == "文字结果"


def test_share_filter_label_and_filename():
    assert t.share_filter_label(False, False) == "全部指标"
    assert t.share_filter_label(True, False) == "异常过的指标"
    assert t.share_filter_label(False, True) == "收藏的指标"
    assert t.share_filter_label(True, True) == "收藏的指标中异常过的"
    assert t.share_filename(date(2026, 11, 22)) == "指标记录_2026-11-22.pdf"


def test_first_day_only_listed_codes():
    by = {"GLU": [row(1, "2026-03-01"), row(2, "2025-12-01")], "ALT": [row(3, "2024-01-01")]}
    assert t.first_day(by, ["GLU"]) == date(2025, 12, 1)
    assert t.first_day(by, []) is None


def test_other_units_get_their_own_chart():
    """换算不到图中单位的数值（自己新增的单位并到基础项目下）：按单位单独一张图，表里不再写“未画入图中”。"""
    rows = [row(1, value=5.0), row(2, "2026-02-01", unit_std="%", unit_raw="%", value=3.0),
            row(3, "2026-03-01", unit_std="%", unit_raw="%", value=4.0)]
    d = t.item_trend_data(rows, "mmol/L")
    assert [p["y"] for p in d["chart"]["points"]] == [5.0]
    assert [(x["unit"], [p["y"] for p in x["points"]]) for x in d["extra"]] == [("%", [3.0, 4.0])]
    assert all(why is None for _, _, _, _, why, _ in d["table"])
    assert t.item_trend_data([row(1)], "mmol/L")["extra"] == []
