"""跨行、分段的参考范围；项目名取自本行。版式照抄体检报告 PDF 第 9 页（文字在参考范围那一列上下居中）。"""
from app.services.extraction import build_items, parse_ref_options, resolve_reference
from app.services.llm import LlmItem, LlmSection
from app.services.ocr_layout import Row
from app.services.verify import VerifyContext, verify_draft

LDL = "冠心病或脑梗死：<1.4mmom/L，糖尿病+高血压：<1.8mmom/L，糖尿病或高血压：<2.6mmom/L，健康人：<4.11mmom/L"
PGI = "提示：PGI<70，并且PGI/PGⅡ比率<3.0提示萎缩性胃炎"


def page():
    cells = [
        ("糖化血红蛋白测定", "审核时间：2026-01-19", "检验师：", "审核者："),  # R1 分组
        ("糖化血红蛋白", "6.7 ↑", "4-6", "%"),                                  # R2
        ("高密度脂蛋白", "1.08", ">0.9", "mmol/L"),                             # R3
        ("冠心病或脑梗死：",),                                                  # R4
        ("<1.4mmom/L，糖尿病+高",),                                             # R5
        ("血压：<1.8mmom/L，糖",),                                              # R6
        ("低密度脂蛋白", "2.48", "mmol/L"),                                     # R7（本行没有参考范围）
        ("尿病或高血压：<2.6mmo",),                                             # R8
        ("m/L，健康人：<4.11mmo",),                                             # R9
        ("m/L",),                                                               # R10
        ("男性肿瘤标志物12项", "审核时间：2026-01-19", "检验师：", "审核者："),  # R11 分组
        ("提示：PGI<70，并且PGI/",),                                            # R12
        ("胃蛋白酶原I(PGI)", "103.16", "PGⅡ比率<3.0提示萎缩性", "ng/mL"),      # R13
        ("胃炎",),                                                              # R14
        ("总前列腺特异性抗原(TPSA)", "3.15", "<4.0", "ng/mL"),                  # R15
    ]
    rows, lid = [], 1
    for c in cells:
        rows.append(Row(1, tuple(range(lid, lid + len(c))), c))
        lid += len(c)
    return rows


def lines(rows):
    return [{"line_id": i, "text": t, "bbox": [0, i * 10, 50, i * 10 + 8], "confidence": 1.0}
            for r in rows for i, t in zip(r.line_ids, r.cells)]


def item(**kw):
    base = dict(name="", code=None, result="", unit=None, reference=None, flag=None, sample_type="blood", row=1)
    return LlmItem(**{**base, **kw})


SECTIONS = [LlmSection(row=1, name="糖化血红蛋白测定"), LlmSection(row=11, name="男性肿瘤标志物12项")]


def llm_items(ldl_rows=(4, 5, 6, 8, 9, 10), ldl_ref=LDL):
    return [
        item(name="糖化血红蛋白测定", result="6.7 ↑", reference="4-6", unit="%", row=2),  # 模型用了分组名
        item(name="高密度脂蛋白", result="1.08", reference=">0.9", unit="mmol/L", row=3),
        item(name="低密度脂蛋白", result="2.48", reference=ldl_ref, unit="mmol/L", row=7, reference_rows=list(ldl_rows)),
        item(name="胃蛋白酶原I(PGI)", result="103.16", reference=PGI, unit="ng/mL", row=13, reference_rows=[12, 13, 14]),
        item(name="总前列腺特异性抗原(TPSA)", result="3.15", reference="<4.0", unit="ng/mL", row=15),
    ]


def by_name(out):
    return {d["raw_name"]: d for d in out}


def test_name_taken_from_own_row_not_section():
    rows = page()
    d = by_name(build_items(llm_items(), rows, lines(rows), 1, 9, SECTIONS))
    hba1c = d["糖化血红蛋白"]
    assert [i["code"] for i in hba1c["issues"]] == ["name_from_row"]
    assert "糖化血红蛋白测定" in hba1c["issues"][0]["message"]


def test_multi_row_reference_verified_and_split():
    rows = page()
    ldl = by_name(build_items(llm_items(), rows, lines(rows), 1, 9, SECTIONS))["低密度脂蛋白"]
    assert ldl["ref_text"] == LDL and ldl["ref_rows"] == [4, 5, 6, 8, 9, 10]
    assert [(o["label"], o["high"], o["default"]) for o in ldl["ref_options"]] == [
        ("冠心病或脑梗死", 1.4, False), ("糖尿病+高血压", 1.8, False), ("糖尿病或高血压", 2.6, False), ("健康人", 4.11, True)]
    assert (ldl["ref_low"], ldl["ref_high"]) == (None, 4.11)
    assert [i["code"] for i in ldl["issues"]] == ["ref_options"]
    assert set(rows[3].line_ids) <= set(ldl["line_ids"])  # 参考范围的几行也框进去


def test_explanatory_reference_is_a_note():
    rows = page()
    pgi = by_name(build_items(llm_items(), rows, lines(rows), 1, 9, SECTIONS))["胃蛋白酶原I(PGI)"]
    assert pgi["ref_text"] == PGI and pgi["ref_rows"] == [12, 13, 14] and pgi["ref_options"] == []
    assert (pgi["ref_low"], pgi["ref_high"]) == (None, None)
    assert pgi["issues"][0]["code"] == "ref_unparsed" and "说明文字" in pgi["issues"][0]["message"]


def test_reference_rows_outside_neighbours_or_text_mismatch_rejected():
    rows = page()
    # R3 是上一个项目（高密度脂蛋白）的行，不能算进低密度脂蛋白的参考范围
    ldl = by_name(build_items(llm_items(ldl_rows=(3, 4, 5, 6, 8, 9, 10)), rows, lines(rows), 1, 9, SECTIONS))["低密度脂蛋白"]
    assert ldl["ref_text"] is None and [i["code"] for i in ldl["issues"]] == ["ref_rows_unverified"]
    # 模型改了文字（4.11 → 4.1）
    ldl = by_name(build_items(llm_items(ldl_ref=LDL.replace("4.11", "4.1")), rows, lines(rows), 1, 9, SECTIONS))["低密度脂蛋白"]
    assert ldl["ref_text"] is None and ldl["ref_high"] is None


def test_verify_does_not_flag_multi_row_reference():
    rows = page()
    draft = {"version": 1, "items": build_items(llm_items(), rows, lines(rows), 1, 9, SECTIONS)}
    out = verify_draft(draft, {1: rows}, VerifyContext(index={}, items={}, conversions=[]))
    ldl = by_name(out["items"])["低密度脂蛋白"]
    codes = [i["code"] for i in ldl["issues"]]
    assert "field_not_in_row" not in codes and "ref_misplaced" not in codes
    assert ldl["ref_high"] == 4.11 and ldl["ref_text"] == LDL


def test_resolve_reference_by_age_and_sex():
    ref, opts, iss = resolve_reference("≥60岁| 5.00-20.00", age=60)
    assert (ref.low, ref.high) == (5.0, 20.0) and "按年龄 60 岁" in iss["message"]
    ref, opts, iss = resolve_reference("≥60岁 5.00-20.00", age=None)  # 年龄不知道：不选，确认时选
    assert (ref.low, ref.high) == (None, None) and opts and "确认时请选择" in iss["message"]
    ref, opts, iss = resolve_reference("<60岁：5-15，≥60岁：5-20", age=45)
    assert (ref.low, ref.high) == (5.0, 15.0)
    ref, opts, iss = resolve_reference("男：0-40 女：0-35", sex="female")
    assert (ref.low, ref.high) == (0.0, 35.0) and "按性别" in iss["message"]


def test_plain_ranges_unchanged():
    assert resolve_reference("3.9-6.1") [1:] == ([], None)
    assert resolve_reference(">1.04")[0].low == 1.04
    assert parse_ref_options(PGI) == []  # “提示：PGI<70”里的 PGI 不是条件
    assert parse_ref_options("参考值：3.5-5.5") == []  # 只有一段且不带年龄/性别：不算分段


def test_merged_name_with_range_as_result_is_red():
    from app.services.extraction import merged_name_suspect
    rows = [Row(1, (1, 2, 3), ("天冬氨酸氨基转24.29", "11.00-34.00", "U/L"))]
    out = build_items([item(name="天冬氨酸氨基转24.29", result="11.00-34.00", unit="U/L", reference="", row=1)],
                      rows, lines(rows), 1, 1)
    assert [(i["code"], i["level"]) for i in out[0]["issues"]] == [("result_is_range", "red")]
    assert not merged_name_suspect("糖类抗原125", "8.5", "0-35")        # 正常：结果是数值
    assert not merged_name_suspect("镜检红细胞", "0-2", "")               # 尿沉渣结果本来就是区间
    assert not merged_name_suspect("维生素B12", "200-900", "")           # 数字前面不是汉字


def test_newlines_from_joining_removed():
    rows = page()
    joined = LDL.replace("糖尿病+高", "糖尿病+高" + chr(10)).replace("健康人：", "健康人：" + chr(10))
    ldl = by_name(build_items(llm_items(ldl_ref=joined), rows, lines(rows), 1, 9, SECTIONS))["低密度脂蛋白"]
    assert ldl["ref_text"] == LDL and ldl["ref_high"] == 4.11
