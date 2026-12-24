"""健康总结：改善 / 待改善 / 持续异常 / 界限附近 / 保持正常 的判断规则。"""
from datetime import date, datetime

from app.services import summary as sm
from app.services.guidance import Step
from app.services.trends import ItemMeta, Row

TODAY = date(2026, 11, 22)
YEAR = sm.resolve_period("year", None, None, TODAY)[0]
_id = iter(range(1, 10_000))


def row(day, value=None, *, low=None, high=None, ref="x", flag="none", abnormal=False, unit="mmol/L",
        raw=None, rtype="numeric", comparator=None, text=None, value_num=None):
    rid = next(_id)
    return Row(result_id=rid, report_id=rid, sampled_at=datetime.fromisoformat(day), hospital="A",
               result_type=rtype, raw_value=raw if raw is not None else (text or str(value)),
               value_num=value if value_num is None else value_num, value_std=value, unit_std=unit, unit_raw=unit,
               comparator=comparator, value_text=text, ref_low=low, ref_high=high, ref_text=ref,
               flag=flag, is_abnormal=abnormal)


META = ItemMeta("X", "某指标", 1, "mmol/L")


def change(rows, period=YEAR, hin=False):
    return sm.item_change(rows, META, period, hin)


# —— 时间段 ——
def test_periods():
    assert YEAR.start == date(2025, 11, 23) and YEAR.end == TODAY
    half, err = sm.resolve_period("half", None, None, TODAY)
    assert half.start == date(2026, 5, 23) and err is None
    y, _ = sm.resolve_period("y2025", None, None, TODAY)
    assert (y.start, y.end, y.label) == (date(2025, 1, 1), date(2025, 12, 31), "2025 年")
    c, err = sm.resolve_period("custom", "2024-01-01", "2024-06-30", TODAY)
    assert c.key == "custom" and err is None
    bad, err = sm.resolve_period("custom", "2024-06-30", "2024-01-01", TODAY)
    assert bad.key == "year" and err
    assert sm.resolve_period("whatever", None, None, TODAY)[0].key == "year"
    assert sm.months_back(date(2026, 3, 31), 1) == date(2026, 2, 28)


# —— 判断 ——
def test_abnormal_to_normal_with_real_drop_is_better():
    c = change([row("2026-01-01", 6.5, high=5.6, flag="high", abnormal=True), row("2026-10-01", 5.0, high=5.6)])
    assert (c.kind, c.label, c.move) == ("better", "改善", -1)


def test_flip_without_real_change_is_border():
    # 真实数据：MCV 96.4（Emory 上限 94.8，偏高）→ 97（LabCorp 上限 97，正常）
    c = change([row("2026-02-11", 96.4, low=79.4, high=94.8, flag="high", abnormal=True, unit="fL"),
                row("2026-10-27", 97.0, low=79, high=97, unit="fL")])
    assert (c.kind, c.label) == ("border", "界限附近") and c.direction == "high"


def test_normal_to_high_with_rise_is_worse():
    c = change([row("2026-01-01", 5.0, high=5.6), row("2026-10-01", 6.4, high=5.6, flag="high", abnormal=True)])
    assert (c.kind, c.label) == ("worse", "待改善") and c.direction == "high"


def test_both_high_rising_more_is_worse_and_falling_is_easing():
    up = change([row("2026-01-01", 6.0, high=5.6, flag="high", abnormal=True),
                 row("2026-10-01", 7.5, high=5.6, flag="high", abnormal=True)])
    assert (up.kind, up.label) == ("worse", "偏离加大")
    down = change([row("2026-01-01", 7.5, high=5.6, flag="high", abnormal=True),
                   row("2026-10-01", 6.0, high=5.6, flag="high", abnormal=True)])
    assert (down.kind, down.label) == ("persist", "有所减轻")
    same = change([row("2026-01-01", 6.27, low=3.9, high=5.8, flag="high", abnormal=True),
                   row("2026-10-01", 6.49, low=3.9, high=5.5, flag="high", abnormal=True)])
    assert (same.kind, same.label) == ("persist", "持续偏高")


def test_low_to_high_needs_attention():
    c = change([row("2026-01-01", 3.0, low=3.5, flag="low", abnormal=True),
                row("2026-10-01", 6.0, high=5.5, flag="high", abnormal=True)])
    assert (c.kind, c.label) == ("worse", "方向改变")


def test_stable_notes_abnormal_in_between():
    c = change([row("2026-01-01", 5.0, high=5.6), row("2026-05-01", 5.9, high=5.6, flag="high", abnormal=True),
                row("2026-10-01", 5.1, high=5.6)])
    assert c.kind == "stable" and "3 次中有 1 次异常" in c.note


def test_single_in_period_compares_with_result_before():
    c = change([row("2025-06-01", 5.0, high=5.6), row("2026-10-01", 6.4, high=5.6, flag="high", abnormal=True)])
    assert c.kind == "worse" and c.prev_before and c.prev.day == date(2025, 6, 1)


def test_only_one_result_at_all():
    c = change([row("2026-10-01", 6.4, high=5.6, flag="high", abnormal=True)])
    assert (c.kind, c.label, c.direction) == ("single", "偏高", "high")
    assert change([row("2024-10-01", 6.4)]) is None   # 时间段里没有结果


def test_no_reference_is_not_normal():
    c = change([row("2026-01-01", 5.0, ref=None), row("2026-10-01", 9.0, ref=None)])
    assert c.kind == "nocompare"
    ne = change([row("2026-01-01", 5.0, ref="NotEstab."), row("2026-10-01", 9.0, ref="NotEstab.")])
    assert ne.kind == "nocompare"
    assert sm.has_ref(row("2026-01-01", None, ref="阴性", rtype="qualitative", text="阴性"))


def test_stable_with_clear_change_gets_note():
    c = change([row("2026-03-04", 82.0, low=20, high=100), row("2026-10-27", 38.2, low=20, high=100)])
    assert c.kind == "stable" and c.note == "数值明显下降，仍在参考范围内"


def test_noise_threshold():
    a = row("2026-01-01", 5.4, low=4.0, high=6.0, raw="5.4", unit="%")
    b = row("2026-10-01", 5.5, low=4.0, high=6.0, raw="5.5", unit="%")
    assert sm.movement(a, b) == 0            # 5.4 → 5.5：小于 5%（0.27），不算变化
    na1 = row("2026-01-01", 139, low=137, high=145, raw="139")
    na2 = row("2026-10-01", 142, low=137, high=145, raw="142")
    assert sm.movement(na1, na2) == 1        # 范围窄：门槛 = 8 × 25% = 2
    na3 = row("2026-10-01", 141, low=137, high=145, raw="141")
    assert sm.movement(na1, na3) == 0


def test_units_differ_or_range_value_not_compared():
    a = row("2026-01-01", 5.0, high=5.6)
    b = row("2026-10-01", 6.4, high=5.6, unit="mg/dL", flag="high", abnormal=True)
    assert sm.movement(a, b) is None
    c = change([a, b])
    assert c.kind == "worse" and "参考范围" in c.note
    r = row("2026-10-01", 0.5, high=1, rtype="range", comparator="<", raw="<0.5")
    assert sm.movement(a, r) is None


def test_qualitative():
    neg = row("2026-01-01", None, rtype="qualitative", text="阴性", ref="阴性", unit=None)
    pos = row("2026-10-01", None, rtype="qualitative", text="阳性", ref="阴性", unit=None,
              flag="abnormal", abnormal=True)
    assert change([neg, pos]).kind == "worse"
    pos0 = row("2026-01-01", None, rtype="qualitative", text="阳性", ref="阴性", unit=None,
               flag="abnormal", abnormal=True)
    neg1 = row("2026-10-01", None, rtype="qualitative", text="阴性", ref="阴性", unit=None)
    assert change([pos0, neg1]).kind == "better"
    p1 = row("2026-01-01", None, rtype="qualitative", text="+", ref="阴性", unit=None, flag="abnormal", abnormal=True)
    p2 = row("2026-10-01", None, rtype="qualitative", text="++", ref="阴性", unit=None, flag="abnormal", abnormal=True)
    assert change([p1, p2]).label == "偏离加大"
    p3 = row("2026-11-01", None, rtype="qualitative", text="+", ref="阴性", unit=None, flag="abnormal", abnormal=True)
    assert change([p2, p3]).label == "有所减轻"


def test_high_is_normal_uses_stored_judgement():
    # 乙肝表面抗体：入库时高的不算异常，低的才异常 → 偏低 → 正常 = 改善
    a = row("2026-01-01", 5.0, low=10, flag="low", abnormal=True, unit="mIU/mL")
    b = row("2026-10-01", 120.0, low=10, unit="mIU/mL")
    assert change([a, b], hin=True).kind == "better"


def test_build_summary_groups_and_sorting():
    metas = {"A": ItemMeta("A", "甲", 2, None, ((1, "肝功能"),)), "B": ItemMeta("B", "乙", 1, None, ((1, "肝功能"),))}
    rows = {"A": [row("2026-10-01", 5.0, high=6)], "B": [row("2026-10-01", 5.0, high=6)], "C": [row("2026-10-01", 1)]}
    s = sm.build_summary(rows, metas, YEAR)
    assert [c.code for c in s.groups["single"]] == ["B", "A"] and s.total == 2


def test_pick_steps():
    steps = [Step("饮食", "diet", "多吃蔬菜"), Step("生活", "life", "偏低时：晒太阳"),
             Step("就医", "doctor", "偏高时：看医生"), Step("运动", "exercise", "快走"), Step("复查", "recheck", "复查")]
    assert [s.text for s in sm.pick_steps(steps, "high")] == ["偏高时：看医生", "多吃蔬菜", "快走"]
    assert [s.text for s in sm.pick_steps(steps, "low")][0] == "偏低时：晒太阳"
    assert sm.pick_steps(steps, "none") == []


def test_ai_context_and_number_check():
    s = sm.build_summary({"X": [row("2026-01-01", 5.0, high=5.6, raw="5.0"),
                                row("2026-10-01", 6.4, high=5.6, flag="high", abnormal=True, raw="6.4")]},
                         {"X": META}, YEAR)
    ctx = sm.ai_context(s, "女，30 岁", {"X": ("偏高可能…", ["少吃糖，每周运动150分钟"])})
    assert "某指标：2026-01-01 5.0 mmol/L" in ctx and "6.4 mmol/L↑" in ctx and "【待改善】" in ctx
    assert "指标说明：偏高可能…" in ctx
    assert sm.unknown_numbers("某指标从 5.0 升到 6.4，每周 150 分钟，1. 2. 120", ctx) == []
    assert sm.unknown_numbers("正常应低于 5.2，升到 6.40", ctx) == ["5.2"]


def test_ai_context_leaves_out_single_and_nocompare():
    s = sm.build_summary({"X": [row("2026-10-01", 6.4, high=5.6, flag="high", abnormal=True)],
                          "Y": [row("2026-10-01", 3.0, ref=None)]},
                         {"X": META, "Y": ItemMeta("Y", "乙", 2, None)}, YEAR)
    assert s.count("single") == 1 and s.count("nocompare") == 1
    ctx = sm.ai_context(s, "", {})
    assert "某指标" not in ctx and "乙" not in ctx and "只有一次" not in ctx
