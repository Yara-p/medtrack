"""verify（第 7a 步）：字典匹配、逐行复核、放错栏的字段、单位校正。例子大多来自真实样例照片。
字典从 data/*.csv 读取（与数据库导入的是同一份），不依赖数据库。"""
from pathlib import Path

from app.services.dictionary import build_alias_index, load_dictionary
from app.services.ocr_layout import Row
from app.services.units import Conversion
from app.services.verify import (VERIFY_VERSION, ItemInfo, VerifyContext, cell_kind, check_ref_text, check_unit,
                                 pick_reocr, ref_order_bad, reocr_line, strip_ref_arrows, fix_columns, fix_unit_glyphs, fold,
                                 in_row, match_item, name_variants, verify_draft, verify_item)

DATA = Path(__file__).resolve().parent.parent / "data"
D = load_dictionary(DATA)
CTX = VerifyContext(index=build_alias_index(D.items), conversions=D.conversions,
                    items={it.code: ItemInfo(it.code, it.name_cn, it.std_unit) for it in D.items})


def R(*cells, block=1):
    return Row(block, tuple(range(1, len(cells) + 1)), tuple(cells))


def item(name, code, value, unit=None, ref=None, flag=None, sample_type="blood", issues=None, row=1, image_id=1):
    return {"image_id": image_id, "page_no": 1, "row": row, "raw_name": name, "raw_code": code, "raw_value": value,
            "unit_raw": unit, "ref_text": ref, "flag_raw": flag, "sample_type": sample_type,
            "ref_low": None, "ref_high": None, "issues": issues or []}


def codes(it):
    return [i["code"] for i in it["issues"]]


# —— 比较与分类 ——
def test_fold_tolerates_ocr_confusions():
    assert fold("1O.5") == fold("10.5")
    assert fold("umo1/L") == fold("μmol/L")
    assert fold("3.4～17.00") == fold("3.4-17.00")
    assert in_row("μmo1/L", R("IBIL", "1.80", "μmo1/L"))
    assert not in_row("mg/L", R("IBIL", "1.80", "μmo1/L"))


def test_in_row_joins_split_cells():
    assert in_row("丙氨酸氨基转移酶", R("丙氨酸氨基", "转移酶", "36"))


def test_cell_kind():
    assert cell_kind("0.23-1.7") == "range"
    assert cell_kind("(1.2-2.4）:1") == "range"
    assert cell_kind(">1.04") == "range"
    assert cell_kind("mmol/L") == "unit"
    assert cell_kind("mol/L") == "unit"
    assert cell_kind("10^9/L") == "unit"
    assert cell_kind("%") == "unit"
    assert cell_kind("↑") == "arrow" and cell_kind("H") == "arrow"
    assert cell_kind("3.92") == "number"
    assert cell_kind("十") == "text"
    assert cell_kind("★甘油三酯") == "text"


def test_fix_unit_glyphs():
    assert fix_unit_glyphs("umo1/L") == "umol/L"
    assert fix_unit_glyphs("mmo1/L") == "mmol/L"
    assert fix_unit_glyphs("Munol/L") == "μmol/L"
    assert fix_unit_glyphs("ng/m1") == "ng/ml"
    assert fix_unit_glyphs("µmol/L") == "μmol/L"
    assert fix_unit_glyphs("10^9/L") == "10^9/L"  # 数字里的 1、0 不动
    assert fix_unit_glyphs("mL/min/1.73m2") == "mL/min/1.73m2"


# —— 字典匹配 ——
def test_name_variants():
    v = name_variants("★白蛋白（溴甲酚绿法）")
    assert "白蛋白" in v
    assert "α-羟丁酸脱氢酶" in name_variants("a-羟丁酸脱氢酶")


def test_match_by_name():
    m = match_item(item("★总蛋白", "Prot", "65.5"), CTX, None)
    assert m.code == "TP" and m.issues == []  # 缩写不认识没关系，名称能匹配


def test_match_method_in_parentheses():
    assert match_item(item("白蛋白（溴甲酚绿法）", "ALB", "41.5"), CTX, None).code == "ALB"


def test_match_greek_letter_misread():
    assert match_item(item("a-羟丁酸脱氢酶", "HBDH", "148"), CTX, None).code == "HBDH"


def test_name_misread_falls_back_to_code():
    """s1：OCR 把肌酐认成“肌酥”。"""
    m = match_item(item("肌酥（酶法）", "CRE", "72"), CTX, None)
    assert m.code == "CREA"
    assert [i["code"] for i in m.issues] == ["name_misread"] and m.issues[0]["level"] == "yellow"


def test_code_with_digit_one_for_l():
    assert match_item(item("", "c1", "104.8"), CTX, None).code == "CL"


def test_name_and_code_disagree():
    """4b 模型把“间按胆红系 IBIL”改写成了总胆红素：名称不在原图里，相信缩写。"""
    row = R("间按胆红系", "IBIL", "1.80", "μmo1/L")
    m = match_item(item("总胆红素", "IBIL", "1.80"), CTX, row)
    assert m.code == "IBIL" and [i["code"] for i in m.issues] == ["name_code_mismatch"]


def test_unmatched_is_never_created():
    m = match_item(item("5-核苷酸酶测定", "5-NT", "4.5"), CTX, None)
    assert m.code is None and [i["code"] for i in m.issues] == ["unmatched"]


def test_urine_context():
    assert match_item(item("白细胞", "WBC", "5", sample_type="urine"), CTX, None).code != \
        match_item(item("白细胞", "WBC", "5", sample_type="blood"), CTX, None).code


# —— 单位 ——
def test_unit_already_allowed():
    u = check_unit("umol/L", "CREA", CTX)
    assert u.unit == "μmol/L" and u.issue is None  # 只是写法不同，不算修正
    assert check_unit("ng/ml", "CTNI", CTX).issue is None


def test_unit_glyph_fix_is_yellow():
    u = check_unit("umo1/L", "CREA", CTX)
    assert u.unit == "μmol/L" and u.issue["code"] == "unit_corrected" and u.issue["level"] == "yellow"
    assert "umo1/L → μmol/L" in u.issue["message"]
    assert check_unit("mmo1/L", "GLU", CTX).unit == "mmol/L"


def test_unit_single_close_candidate():
    """s1：UA 的 μmol/L 被认成 mol/L；尿酸允许的单位里只有 μmol/L 接近。"""
    u = check_unit("mol/L", "UA", CTX)
    assert u.unit == "μmol/L" and u.issue["code"] == "unit_corrected"


def test_unit_ambiguous_left_for_magnitude_check():
    ctx = VerifyContext(CTX.index, {"X": ItemInfo("X", "某项目", "mmol/L")},
                        [Conversion("X", "μmol/L", "mmol/L", 0.001, 0)])
    u = check_unit("mol/L", "X", ctx)
    assert u.unit is None and u.candidates == ["mmol/L", "μmol/L"] and u.issue["code"] == "unit_ambiguous"


def test_unit_unknown():
    u = check_unit("U/L", "GLU", CTX)
    assert u.unit is None and u.issue["code"] == "unit_unknown"


def test_unit_of_unmatched_item_only_glyph_fixed():
    assert check_unit("umo1/L", None, CTX).unit == "μmol/L"
    u = check_unit("U/L", None, CTX)
    assert u.unit == "U/L" and u.issue is None


def test_unit_for_item_without_unit():
    assert check_unit("", "A_G", CTX).issue is None
    assert check_unit("%", "A_G", CTX).issue is None  # 比值项目没有标准单位：不检查


def test_unit_of_qualitative_result_not_checked():
    """乙肝表面抗原定性结果印 S/CO：只是附带信息；数值结果用 S/CO 则无法换算，要提示。"""
    assert check_unit("S/CO", "HBSAG", CTX, qualitative=True).issue is None
    assert check_unit("S/CO", "HBSAG", CTX).issue["code"] == "unit_unknown"


# —— 放错栏的字段 ——
def test_ref_holds_unit_and_unit_is_noise():
    """s1：TG 行“3.92 | 十 | mmol/L | 0.23-1.7”，LLM 把单位抄成“十”、参考范围抄成 mmol/L。"""
    row = R("★甘油三酯", "TG", "3.92", "十", "mmol/L", "0.23-1.7")
    unit, ref, issues = fix_columns("十", "mmol/L", "3.92", row, "甘油三酯", "TG")
    assert (unit, ref) == ("mmol/L", "0.23-1.7")
    assert [i["code"] for i in issues] == ["ref_misplaced", "unit_misplaced"]
    assert all(i["level"] == "yellow" for i in issues)


def test_ref_copied_into_unit():
    """s1：白球比的参考范围“(1.2-2.4):1”被填进单位栏；缩写 A/G 看起来像单位，不能拿来补单位。"""
    row = R("白球比", "A/G", "1.7", "(1.2-2.4）:1")
    unit, ref, issues = fix_columns("(1.2-2.4）:1", "", "1.7", row, "白球比", "A/G")
    assert (unit, ref) == ("", "(1.2-2.4）:1")
    assert [i["code"] for i in issues] == ["unit_misplaced"]


def test_ref_is_arrow():
    row = R("尿酸", "UA", "450", "↑", "μmol/L", "142-340")
    unit, ref, issues = fix_columns("μmol/L", "↑", "450", row, "尿酸", "UA")
    assert ref == "142-340" and [i["code"] for i in issues] == ["ref_misplaced"]


def test_missing_unit_filled_from_single_unit_cell():
    row = R("尿酸", "UA", "227", "μmol/L", "142-340")
    unit, ref, issues = fix_columns("", "142-340", "227", row, "尿酸", "UA")
    assert unit == "μmol/L" and [i["code"] for i in issues] == ["unit_missing"]


def test_no_correction_when_several_candidates():
    row = R("项目", "3.92", "十", "mmol/L", "mg/dL", "0.23-1.7")
    unit, ref, issues = fix_columns("十", "0.23-1.7", "3.92", row, "项目", "")
    assert unit == "" and issues[0]["code"] == "unit_misplaced" and "请对照原图" in issues[0]["message"]


def test_correct_row_has_no_issues():
    row = R("★葡萄糖", "GLU", "4.96", "mmol/L", "3.9-6.11")
    assert fix_columns("mmol/L", "3.9-6.11", "4.96", row, "葡萄糖", "GLU") == ("mmol/L", "3.9-6.11", [])


# —— 整项 ——
def test_verify_item_tg_end_to_end():
    row = R("★甘油三酯", "TG", "3.92", "十", "mmol/L", "0.23-1.7")
    it = item("甘油三酯", "TG", "3.92", unit="十", ref="mmol/L",
              issues=[{"code": "ref_unparsed", "level": "yellow", "message": "x"}])
    v = verify_item(it, row, CTX)
    assert v["item_code"] == "TG" and v["item_name"] == "甘油三酯"
    assert v["unit"] == "mmol/L" and v["unit_raw"] == "mmol/L"
    assert (v["ref_text"], v["ref_low"], v["ref_high"]) == ("0.23-1.7", 0.23, 1.7)
    assert "ref_unparsed" not in codes(v)  # 参考范围更正后能解析了
    assert v["llm_raw"]["unit_raw"] == "十" and v["llm_raw"]["ref_text"] == "mmol/L"  # LLM 原文保留
    assert v["status"] == "yellow"


def test_verify_item_ok():
    row = R("★总胆固醇", "TC", "4.59", "mmol/L", "2.8-5.2")
    v = verify_item(item("★总胆固醇", "TC", "4.59", "mmol/L", "2.8-5.2"), row, CTX)
    assert v["status"] == "ok" and v["issues"] == [] and v["unit"] == "mmol/L"


def test_field_not_in_row():
    row = R("尿酸", "UA", "227", "μmol/L", "142-340")
    v = verify_item(item("尿酸", "UA", "227", "μmol/L", "155-428"), row, CTX)
    assert "field_not_in_row" in codes(v) and v["status"] == "yellow"


def test_value_fuzzy_downgrades_not_located():
    row = R("尿酸", "UA", "1O5", "μmol/L", "142-340")
    red = {"code": "not_located", "level": "red", "message": "结果在原图对应的行里找不到，请核对"}
    v = verify_item(item("尿酸", "UA", "105", "μmol/L", "142-340", issues=[red]), row, CTX)
    assert "not_located" not in codes(v) and "value_fuzzy" in codes(v) and v["status"] == "yellow"
    v = verify_item(item("尿酸", "UA", "999", "μmol/L", "142-340", issues=[red]), row, CTX)
    assert "not_located" in codes(v) and v["status"] == "red"


def test_invalid_row_keeps_step6_issue():
    red = {"code": "row_invalid", "level": "red", "message": "x"}
    v = verify_item(item("尿酸", "UA", "227", "μmol/L", issues=[red]), None, CTX)
    assert v["status"] == "red" and v["item_code"] == "UA"


def test_verify_is_idempotent():
    rows = {1: [R("★甘油三酯", "TG", "3.92", "十", "mmol/L", "0.23-1.7")]}
    draft = {"version": 1, "meta": {}, "items": [item("甘油三酯", "TG", "3.92", unit="十", ref="mmol/L")]}
    once = verify_draft(draft, rows, CTX)
    twice = verify_draft(once, rows, CTX)
    assert once == twice and once["verified"] == VERIFY_VERSION
    assert draft["items"][0]["unit_raw"] == "十"  # 不修改传入的草稿


def test_truncated_name_is_not_misread():
    """报告栏宽把“丙氨酸氨基转移酶”截成“丙氨酸氨基转移”：不是识别错，不提示。"""
    m = match_item(item("丙氨酸氨基转移", "ALT", "36.09"), CTX, None)
    assert m.code == "ALT" and m.issues == [] and m.source == "code_truncated"
    m = match_item(item("天冬氨酸氨基转禾", "AST", "37.42"), CTX, None)  # 截断后又多了一个错字
    assert m.code == "AST" and [i["code"] for i in m.issues] == ["name_misread"] and m.source == "code"


def test_match_source_alias_vs_user_alias():
    """字典别名/缩写自动匹配 → alias；命中用户保存的写法 → user_alias（核对页重点核对）。"""
    assert match_item(item("ALT", "", "36"), CTX, None).source == "alias"
    assert match_item(item("★总蛋白", "Prot", "65.5"), CTX, None).source == "alias"
    index = {**CTX.index, ("红蛋白测试", ""): "HGB"}
    ctx = VerifyContext(index, CTX.items, CTX.conversions, user_keys={("红蛋白测试", "")})
    m = match_item(item("红蛋白测试", "", "130"), ctx, None)
    assert m.code == "HGB" and m.issues == [] and m.source == "user_alias"
    assert match_item(item("某某某", "", "1"), CTX, None).source is None


def test_joined_reference_is_split():
    """s2：LLM 把箭头和参考范围拼成“↑ | 3.88-6.11”。"""
    row = R("GLU", "葡萄糖", "8.28", "↑", "3.88-6.11", "mmol/L")
    v = verify_item(item("葡萄糖", "GLU", "8.28", "mmol/L", "↑ | 3.88-6.11", flag="↑"), row, CTX)
    assert (v["ref_text"], v["ref_low"], v["ref_high"]) == ("3.88-6.11", 3.88, 6.11)
    assert codes(v) == ["ref_misplaced"] and v["flag_raw"] == "↑"


# —— 第 7b 步：典型参考范围，按数值大小核对单位 ——
from app.services.typical import TypicalRange, load_typical_ranges, range_fits, validate_typical  # noqa: E402

TYPICAL = load_typical_ranges(DATA)
CTX7B = VerifyContext(CTX.index, CTX.items, CTX.conversions, TYPICAL)


def test_typical_ranges_valid():
    assert validate_typical(TYPICAL, {it.code: it.std_unit for it in D.items}) == []
    assert len(TYPICAL) >= 100


def test_typical_ranges_cover_items_with_unit_conversions():
    """有项目专属换算的项目（单位最容易认错的）都要有典型范围，激素等随周期变化的除外。"""
    skip = {"E2", "PROG", "TESTO", "HBA1C", "U_CREA", "NRBC_PCT"}  # 尿肌酐随饮水变化十几倍，没有可用的典型范围；有核红细胞正常为 0，上限 0 没法比数量级
    missing = {c.item_code for c in D.conversions if c.item_code} - set(TYPICAL) - skip
    assert missing == set()


def test_range_fits():
    assert range_fits(155, 428, "μmol/L", "UA", TYPICAL, D.conversions) is True
    assert range_fits(155, 428, "mg/dL", "UA", TYPICAL, D.conversions) is False  # 换算后大了 59 倍
    assert range_fits(2.6, 7.2, "mg/dL", "UA", TYPICAL, D.conversions) is True
    assert range_fits(None, 1.7, "mmol/L", "TG", TYPICAL, D.conversions) is True
    assert range_fits(1.0, 36.0, "U/L", "ALT", TYPICAL, D.conversions) is True  # s2：下限 1 不参与比较
    assert range_fits(1.04, None, "mmol/L", "HDL_C", TYPICAL, D.conversions) is True  # 只有下限
    assert range_fits(1.04, None, "mg/dL", "HDL_C", TYPICAL, D.conversions) is False
    assert range_fits(0, 0, "mmol/L", "TG", TYPICAL, D.conversions) is None   # 没有可比较的界限
    assert range_fits(1, 2, "U/L", "TG", TYPICAL, D.conversions) is None      # 无法换算
    assert range_fits(1, 2, "mmol/L", "INR", TYPICAL, D.conversions) is None  # 没有典型范围


def test_ambiguous_unit_resolved_by_magnitude():
    ctx = VerifyContext(CTX.index, {"X": ItemInfo("X", "某项目", "mmol/L")},
                        [Conversion("X", "μmol/L", "mmol/L", 0.001, 0)],
                        {"X": TypicalRange("X", 2.0, 8.0, "mmol/L")})
    u = check_unit("mol/L", "X", ctx, ref_low=2.5, ref_high=7.0)
    assert u.unit == "mmol/L" and u.issue["code"] == "unit_corrected" and "数值大小" in u.issue["message"]
    u = check_unit("mol/L", "X", ctx, ref_low=2500, ref_high=7000)
    assert u.unit == "μmol/L"
    u = check_unit("mol/L", "X", ctx)  # 没有参考范围：仍是两个候选
    assert u.unit is None and u.issue["code"] == "unit_ambiguous"


def test_unknown_unit_gets_magnitude_candidate_but_not_applied():
    """s9：胆固醇单位被认成“1/L”，参考范围 2.9~6.5 → 可能是 mmol/L，但离原文太远，不自动用。"""
    u = check_unit("1/L", "TC", CTX7B, ref_low=2.9, ref_high=6.5)
    assert u.unit is None and u.candidates == ["mmol/L"] and "可能是 mmol/L" in u.issue["message"]


def test_urea_units_too_close_to_tell():
    """尿素 mmol/L 和 mg/dL 只差 2.8 倍：参考范围 7–20 两种单位都说得通，不给候选；
    s9 的 1.7~8.3 按 mg/dL 就太小了，只剩 mmol/L 一个候选（仍不自动用）。"""
    u = check_unit("l/L", "UREA", CTX7B, ref_low=7, ref_high=20)
    assert u.unit is None and u.candidates == []
    u = check_unit("l/L", "UREA", CTX7B, ref_low=1.7, ref_high=8.3)
    assert u.unit is None and u.candidates == ["mmol/L"]


def test_known_unit_with_implausible_range_is_flagged():
    u = check_unit("mg/dL", "GLU", CTX7B, ref_low=3.9, ref_high=6.1)  # 印的是 mmol/L 的数值
    assert u.unit == "mg/dL" and u.extra["code"] == "unit_magnitude"
    assert check_unit("mmol/L", "GLU", CTX7B, ref_low=3.9, ref_high=6.1).extra is None
    assert check_unit("oL/L", "TC", CTX7B, ref_low=2.9, ref_high=6.5).extra is None  # 7a 的修正经得起检查


def test_missing_unit_inferred():
    u = check_unit("", "UA", CTX7B, ref_low=155, ref_high=428)
    assert u.unit == "μmol/L" and u.issue["code"] == "unit_inferred"
    u = check_unit("", "UREA", CTX7B, ref_low=7, ref_high=20)  # 两个单位都说得通
    assert u.unit is None and set(u.candidates) == {"mmol/L", "mg/dL"}
    assert check_unit("", "UA", CTX7B).issue is None  # 没有参考范围：不提示
    assert check_unit("", "A_G", CTX7B, ref_low=1.2, ref_high=2.4).issue is None  # 本身没有单位


def test_single_unit_item_without_unit_uses_it():
    """只有一种单位的指标（eGFR）原图没印单位、也没印参考范围：直接用它，黄色提示；几种单位的（尿素）不猜。"""
    for ctx in (CTX, CTX7B):
        v = verify_item({**item("Estimated GFR", None, "109.5"), "result_type": "numeric", "value_num": 109.5}, None, ctx)
        assert v["item_code"] == "EGFR" and v["unit"] == "mL/min/1.73m²" and "unit_inferred" in codes(v)
        v = verify_item({**item("尿素", None, "5.1"), "result_type": "numeric", "value_num": 5.1}, None, ctx)
        assert v["item_code"] == "UREA" and v["unit"] is None


def test_verify_item_uses_corrected_reference():
    """单位“十”被更正为 mmol/L 后，用更正后的参考范围 0.23-1.7 做数量级检查。"""
    row = R("★甘油三酯", "TG", "3.92", "十", "mmol/L", "0.23-1.7")
    v = verify_item(item("甘油三酯", "TG", "3.92", unit="十", ref="mmol/L"), row, CTX7B)
    assert v["unit"] == "mmol/L" and "unit_magnitude" not in codes(v)


# —— 识别文字去空白 ——
def test_compact_item_removes_line_break_gaps():
    from app.services.verify import compact_item
    it = {"raw_name": "糖化 血红蛋白", "raw_value": "6. 1", "unit_raw": "mmo m/L",
          "ref_text": "糖 尿病或高血压：<2.6mmo m/L，健康人：<4.11",
          "ref_options": [{"label": "糖 尿病或高血压", "text": "<2.6", "default": False}],
          "llm_raw": {"ref_text": "糖 尿病"}}
    out = compact_item(it)
    assert (out["raw_name"], out["raw_value"], out["unit_raw"]) == ("糖化血红蛋白", "6.1", "mmom/L")
    assert out["ref_text"] == "糖尿病或高血压：<2.6mmom/L，健康人：<4.11"
    assert out["ref_options"][0]["label"] == "糖尿病或高血压"
    assert out["llm_raw"] == {"ref_text": "糖 尿病"}  # 原始识别内容不动
    assert compact_item({"raw_name": "Vitamin D 总", "ref_text": None})["raw_name"] == "Vitamin D总"
    assert compact_item(out) == out  # 重复执行结果不变


# —— 参考范围的准确性：不带箭头，A-B 必须 A < B ——
def test_check_ref_text():
    assert check_ref_text("3.9-6.1") == []
    assert check_ref_text("<5.2") == [] and check_ref_text("阴性") == [] and check_ref_text(None) == []
    assert check_ref_text("(1.2-2.4):1") == []
    assert check_ref_text("18-60岁：3.5-5.0") == []      # 年龄条件不算上下限
    assert "箭头" in check_ref_text("↑3.9-6.1")[0]
    assert "下限 6.1 不小于上限 3.9" in check_ref_text("6.1-3.9")[0]
    assert check_ref_text("5-5") and check_ref_text("0.5～0.3")


def test_ref_suspect_issue_on_item():
    good = verify_item(item("葡萄糖", "GLU", "5.2", "mmol/L", "3.9-6.1"), None, CTX)
    assert "ref_suspect" not in codes(good)
    bad = verify_item(item("葡萄糖", "GLU", "5.2", "mmol/L", "6.1-3.9",
                           issues=[{"code": "ref_unparsed", "level": "yellow", "message": "x"}]), None, CTX)
    assert "ref_suspect" in codes(bad) and "ref_unparsed" not in codes(bad) and bad["status"] == "yellow"
    again = verify_item(bad, None, CTX)                    # 重复核对不会叠加
    assert codes(again).count("ref_suspect") == 1


# —— 参考范围自动修正：去箭头、重新识别（数据来自真实样例照片） ——
def test_strip_ref_arrows():
    assert strip_ref_arrows("↑0~1.71") == ("0~1.71", "↑")
    assert strip_ref_arrows("3.9-6.1") == ("3.9-6.1", None)
    assert strip_ref_arrows("→0.9~2.19") == ("0.9~2.19", None)   # → 是 ↓ 的误读，不当标记


def test_arrow_removed_from_ref_and_kept_as_flag():
    it = verify_item(item("甘油三酯", "TG", "1.77", "mmol/L", "↑0~1.71"), None, CTX)
    assert it["ref_text"] == "0~1.71" and it["ref_high"] == 1.71 and it["flag_raw"] == "↑"
    assert "ref_arrow" in codes(it) and "ref_suspect" not in codes(it)
    again = verify_item(it, None, CTX)
    assert again["ref_text"] == "0~1.71" and codes(again).count("ref_arrow") == 1
    edited = verify_item({**item("甘油三酯", "TG", "1.77", "mmol/L", "↑0~1.71"), "edited": True}, None, CTX)
    assert edited["ref_text"] == "↑0~1.71"                      # 用户自己填的不动，只提示


def test_reocr_line_and_pick():
    lines = {7: {"line_id": 7, "text": "17~8.3", "bbox": [100, 50, 160, 70]}, 6: {"line_id": 6, "text": "5.24", "bbox": [0, 50, 40, 70]}}
    it = {"ref_text": "17~8.3", "line_ids": [6, 7]}
    assert ref_order_bad("17~8.3") and not ref_order_bad("1.7~8.3")
    assert reocr_line(it, lines)["line_id"] == 7
    assert reocr_line({**it, "ref_reocr": {"from": "17~8.3", "to": None}}, lines) is None   # 只试一次
    assert reocr_line({**it, "edited": True}, lines) is None
    assert reocr_line({**it, "ref_text": "1.7~8.3"}, lines) is None
    # 放大 3 倍后的结果：上一行的 150450 不在原来那一段的高度范围内；10~3.36 → 0~3.36（↑ 被读成 1）
    res = [("150450", 0.88, [0, 0, 100, 30]), ("1.7~8.3", 0.96, [10, 40, 200, 80])]
    assert pick_reocr("17~8.3", res, (30, 90)) == "1.7~8.3"
    assert pick_reocr("10~3.36", [("0~3.36", 0.96, [5, 35, 150, 80])], (30, 90)) == "0~3.36"
    assert pick_reocr("17~8.3", [("17~8.3", 0.9, [10, 40, 200, 80])], (30, 90)) is None     # 还是 A ≥ B
    assert pick_reocr("17~8.3", [("50~120", 0.9, [10, 40, 200, 80])], (30, 90)) is None     # 差太多：相邻格子


def test_reocr_result_applied_by_verify():
    base = {**item("尿素", "UREA", "5.24", "mmol/L", "17~8.3"), "ref_reocr": {"from": "17~8.3", "to": "1.7~8.3", "line_id": 7}}
    it = verify_item(base, None, CTX)
    assert it["ref_text"] == "1.7~8.3" and (it["ref_low"], it["ref_high"]) == (1.7, 8.3)
    assert "ref_reocr" in codes(it) and "ref_suspect" not in codes(it) and it["status"] == "yellow"
    failed = verify_item({**base, "ref_reocr": {"from": "17~8.3", "to": None}}, None, CTX)
    assert failed["ref_text"] == "17~8.3" and "ref_suspect" in codes(failed)
