from app.enums import FlagDirection
from app.services.abnormal import classify_qualitative, judge, parse_flag


# —— 报告标记 ——
def test_flags():
    assert parse_flag("↑") is FlagDirection.high
    assert parse_flag("Ｈ") is FlagDirection.high
    assert parse_flag("L") is FlagDirection.low
    assert parse_flag("*") is FlagDirection.abnormal
    assert parse_flag("") is FlagDirection.none
    assert parse_flag("x") is FlagDirection.none  # 未知标记不误报


def test_range_overrides_flag():
    # 数值在范围内但印了 ↑：以数值为准，标记矛盾提示核对
    j = judge("numeric", value_num=5.0, ref_low=3.5, ref_high=5.5, flag_raw="↑")
    assert not j.is_abnormal and j.flag_conflict


def test_flag_opposite_direction_conflict():
    j = judge("numeric", value_num=0.54, ref_low=0.83, ref_high=1.96, flag_raw="↑")
    assert j.direction is FlagDirection.low and j.flag_conflict


def test_flag_agrees_no_conflict():
    j = judge("numeric", value_num=8.28, ref_low=3.88, ref_high=6.11, flag_raw="↑")
    assert j.direction is FlagDirection.high and not j.flag_conflict
    assert not judge("numeric", value_num=8.28, ref_high=6.11, flag_raw="*").flag_conflict


def test_missing_arrow_still_abnormal():
    # OCR 漏掉箭头：按数值仍判异常
    j = judge("numeric", value_num=36.09, ref_low=1, ref_high=36)
    assert j.direction is FlagDirection.high and not j.flag_conflict


def test_flag_used_without_range():
    j = judge("numeric", value_num=5.0, flag_raw="H")
    assert j.direction is FlagDirection.high and j.reason == "报告标记"
    assert not judge("numeric", value_num=5.0).is_abnormal


def test_misread_flag_ignored():
    # OCR 把 ↓ 认成 →：未知标记，不提示矛盾
    j = judge("numeric", value_num=0.54, ref_low=0.83, flag_raw="→")
    assert j.direction is FlagDirection.low and not j.flag_conflict


# —— 数值型 ——
def test_numeric_in_range():
    assert not judge("numeric", value_num=4.2, ref_low=3.5, ref_high=5.5).is_abnormal


def test_numeric_high_low():
    assert judge("numeric", value_num=6.1, ref_low=3.5, ref_high=5.5).direction is FlagDirection.high
    assert judge("numeric", value_num=3.0, ref_low=3.5, ref_high=5.5).direction is FlagDirection.low


def test_numeric_one_sided_range():
    # 参考范围 "<5.2"
    assert judge("numeric", value_num=6.0, ref_high=5.2).is_abnormal
    assert not judge("numeric", value_num=4.0, ref_high=5.2).is_abnormal


def test_boundary_is_normal():
    assert not judge("numeric", value_num=5.5, ref_low=3.5, ref_high=5.5).is_abnormal


# —— 区间型 ——
def test_range_below_detection_limit_is_normal():
    # 肿瘤标志物 "<0.5"，参考 0-5
    assert not judge("range", value_num=0.5, comparator="<", ref_low=0, ref_high=5).is_abnormal


def test_range_above_upper_limit():
    assert judge("range", value_num=1000, comparator=">", ref_high=35).direction is FlagDirection.high


def test_range_uncertain_is_normal():
    # ">10" 但上限是 35，无法确定越界
    assert not judge("range", value_num=10, comparator=">", ref_high=35).is_abnormal


def test_range_uncertain_uses_flag():
    j = judge("range", value_num=10, comparator=">", ref_high=35, flag_raw="↑")
    assert j.direction is FlagDirection.high and not j.flag_conflict


def test_range_inside_flag_conflict():
    # "<0.010"，参考 0-0.10：确定在范围内
    j = judge("range", value_num=0.01, comparator="<", ref_low=0, ref_high=0.1, flag_raw="↑")
    assert not j.is_abnormal and j.flag_conflict


# —— 定性型 ——
def test_qualitative_classes():
    assert classify_qualitative("阴性") == "negative"
    assert classify_qualitative("（-）") == "negative"
    assert classify_qualitative("弱阳性") == "weak_positive"
    assert classify_qualitative("±") == "weak_positive"
    assert classify_qualitative("阳性") == "positive"
    assert classify_qualitative("++") == "positive"
    assert classify_qualitative("2+") == "positive"


def test_qualitative_judgement():
    assert judge("qualitative", value_text="+", ref_text="阴性").is_abnormal
    assert judge("qualitative", value_text="弱阳性", ref_text="阴性").is_abnormal
    assert not judge("qualitative", value_text="阴性", ref_text="阴性").is_abnormal


def test_qualitative_positive_reference():
    # 少数项目参考值就是阳性
    assert not judge("qualitative", value_text="阳性", ref_text="阳性").is_abnormal


def test_qualitative_unknown_uses_flag():
    assert judge("qualitative", value_text="见图", flag_raw="*").is_abnormal
    j = judge("qualitative", value_text="阴性", ref_text="阴性", flag_raw="↑")
    assert not j.is_abnormal and j.flag_conflict


# —— 文本型 ——
def test_text_only_uses_flag():
    assert not judge("text", value_text="红细胞 0-1/HP").is_abnormal
    assert judge("text", value_text="见少量管型", flag_raw="*").is_abnormal


# —— 偏高反而正常的项目（乙肝表面抗体）——
def test_high_is_normal_qualitative():
    assert not judge("qualitative", value_text="阳性", ref_text="阴性", high_is_normal=True).is_abnormal


def test_high_is_normal_numeric_with_flag():
    assert not judge("numeric", value_num=356, ref_high=10, flag_raw="↑", high_is_normal=True).is_abnormal


def test_high_is_normal_still_flags_low():
    j = judge("numeric", value_num=1, ref_low=10, high_is_normal=True)
    assert j.is_abnormal and j.direction is FlagDirection.low
