"""手动录入 → 草稿。"""
from datetime import date

from app.services import manual as m
from app.services.manual import ManualForm, ManualRow, build_manual_draft, make_rows, parse_sampled_at
from app.services.verify import ItemInfo, VerifyContext, verify_draft

TODAY = date(2026, 11, 14)


def form(rows=None, d="2026-10-09", hospital="某某医院"):
    return ManualForm(hospital, d, "", rows if rows is not None else [ManualRow("葡萄糖", "5.2", "mmol/L", "3.9-6.1")])


def test_make_rows_pairs_by_position_and_cleans():
    rows = make_rows(["  葡萄糖 ", "", "白细胞"], ["5.2", "", "阴性"], ["mmol/L", "", ""], ["3.9 - 6.1", "", "阴性"],
                     ["blood", "blood", "urine"])
    assert rows[0] == ManualRow("葡萄糖", "5.2", "mmol/L", "3.9 - 6.1", "blood")
    assert rows[1].empty
    assert rows[2].sample_type == "urine"
    assert make_rows(["a"], ["1"], [], [], ["bogus"])[0].sample_type == "blood"


def test_parse_sampled_at():
    assert parse_sampled_at("2026-10-09", TODAY)[0].isoformat() == "2026-10-09T00:00:00"  # 只要日期
    assert parse_sampled_at("", TODAY)[1] == "请填写采样日期"
    assert parse_sampled_at("2026-11-15", TODAY)[1] == "采样日期不能晚于今天"
    assert parse_sampled_at("2026-13-01", TODAY)[1] == "采样日期格式不对"


def test_build_draft_structure():
    rows = [ManualRow("葡萄糖", "5.2", "mmol/L", "3.9-6.1"), ManualRow(), ManualRow("乙肝表面抗原", "阴性", "", "阴性"),
            ManualRow("C反应蛋白", "<0.5", "mg/L", "<10"), ManualRow("甘油三酯", "2.1↑", "mmol/L", "0.45-1.7")]
    draft, errors = build_manual_draft(form(rows), TODAY)
    assert errors == {}
    assert draft["source"] == "manual" and draft["version"] == 1 and draft["extracted"] == []
    assert draft["meta"]["sampled_at"] == "2026-10-09T00:00:00"
    assert draft["meta"]["sampled_at_issue"] is None
    assert draft["meta"]["hospital_name"] == "某某医院"
    items = draft["items"]
    assert [it["id"] for it in items] == [1, 2, 3, 4]  # 空行忽略
    glu = items[0]
    assert (glu["result_type"], glu["value_num"], glu["ref_low"], glu["ref_high"]) == ("numeric", 5.2, 3.9, 6.1)
    assert glu["image_id"] is None and glu["line_ids"] == [] and glu["bbox"] is None and glu["issues"] == []
    assert items[1]["result_type"] == "qualitative" and items[1]["unit_raw"] is None
    assert (items[2]["result_type"], items[2]["comparator"], items[2]["ref_high"]) == ("range", "<", 10.0)
    assert (items[3]["value_num"], items[3]["flag_raw"]) == (2.1, "↑")


def test_date_only_is_yellow():
    draft, _ = build_manual_draft(form(), TODAY)
    assert draft["meta"]["sampled_at_issue"] is None  # 不录时间，也不提示


def test_unparsed_value_and_ref_are_yellow():
    draft, _ = build_manual_draft(form([ManualRow("葡萄糖", "五点二", "", "正常")]), TODAY)
    assert [i["code"] for i in draft["items"][0]["issues"]] == ["result_unparsed", "ref_unparsed"]


def test_validation_errors():
    rows = [ManualRow("葡萄糖", ""), ManualRow("", "5.2"), ManualRow("x" * 65, "1")]
    draft, errors = build_manual_draft(form(rows, d=""), TODAY)
    assert draft is None
    assert errors["sampled_at"] == "请填写采样日期"
    assert errors["rows"] == {0: "请填写结果", 1: "请填写项目名称", 2: "内容太长"}
    assert build_manual_draft(form([ManualRow()]), TODAY)[1]["form"] == "请至少录入一个项目"


def test_verify_without_rows_matches_dictionary_and_units():
    draft, _ = build_manual_draft(form([ManualRow("葡萄糖", "5.2", "mmo1/L", "3.9-6.1"),
                                        ManualRow("白细胞", "阴性", "", "阴性", "urine"),
                                        ManualRow("某种新指标", "1.0")]), TODAY)
    ctx = VerifyContext(index={("葡萄糖", ""): "GLU", ("白细胞", "urine"): "U_WBC", ("白细胞", ""): "WBC"},
                        items={"GLU": ItemInfo("GLU", "葡萄糖", "mmol/L"), "U_WBC": ItemInfo("U_WBC", "尿白细胞", ""),
                               "WBC": ItemInfo("WBC", "白细胞计数", "10^9/L")},
                        conversions=[])
    out = verify_draft(draft, {}, ctx)
    glu, uwbc, new = out["items"]
    assert (glu["item_code"], glu["unit"]) == ("GLU", "mmol/L")
    assert [i["code"] for i in glu["issues"]] == ["unit_corrected"]  # 不做逐行复核，只核对单位
    assert uwbc["item_code"] == "U_WBC"
    assert new["item_code"] is None and new["status"] == "yellow"


def test_form_from_draft_round_trip():
    original = form([ManualRow("葡萄糖", "5.2", "mmo1/L", "3.9-6.1"), ManualRow("白细胞", "阴性", "", "阴性", "urine")])
    draft, _ = build_manual_draft(original, TODAY)
    draft = verify_draft(draft, {}, VerifyContext(index={}, items={}, conversions=[]))
    back = m.form_from_draft(draft, 7)
    assert back == ManualForm("某某医院", "2026-10-09", "7", original.rows)


def test_is_manual():
    assert m.is_manual({"source": "manual"})
    assert not m.is_manual({"version": 1}) and not m.is_manual(None)


def test_conditional_reference_uses_member_age_and_sex():
    rows = [ManualRow("谷丙转氨酶", "38", "U/L", "男：9-50 女：7-40"), ManualRow("同型半胱氨酸", "10.2", "μmol/L", "<60岁：5-15，≥60岁：5-20"),
            ManualRow("低密度脂蛋白", "2.5", "mmol/L", "冠心病：<1.8，健康人：<3.4")]
    draft, _ = build_manual_draft(form(rows, d="2026-10-09"), TODAY, date(1966, 10, 10), "female")  # 采样日 59 岁
    alt, hcy, ldl = draft["items"]
    assert (alt["ref_low"], alt["ref_high"]) == (7.0, 40.0) and "按性别" in alt["issues"][0]["message"]
    assert (hcy["ref_low"], hcy["ref_high"]) == (5.0, 15.0) and "按年龄 59 岁" in hcy["issues"][0]["message"]
    assert ldl["ref_high"] == 3.4 and [o["default"] for o in ldl["ref_options"]] == [False, True]
    assert alt["ref_text"] == "男：9-50 女：7-40"  # 原文保留，修改时照样显示


def test_conditional_reference_without_member_left_for_review():
    draft, _ = build_manual_draft(form([ManualRow("谷丙转氨酶", "38", "U/L", "男：9-50 女：7-40")]), TODAY)
    alt = draft["items"][0]
    assert (alt["ref_low"], alt["ref_high"]) == (None, None) and "确认时请选择" in alt["issues"][0]["message"]
    assert len(alt["ref_options"]) == 2


def test_age_on():
    assert m.age_on(date(1966, 10, 10), date(2026, 10, 9)) == 59
    assert m.age_on(date(1966, 10, 9), date(2026, 10, 9)) == 60
    assert m.age_on(None, date(2026, 10, 9)) is None
