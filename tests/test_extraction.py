"""extraction：解析结果/参考范围/日期、正则找报告信息、定位 line_id。例子大多来自真实样例照片。"""
from datetime import datetime

from app.enums import Comparator, ResultType
from app.services.extraction import (build_items, find_hospital, find_patient, find_sampled_at, merge_page_items,
                                     parse_datetime, parse_reference, parse_result, render_rows, shift_line_ids)
from app.services.llm import LlmItem
from app.services.ocr_layout import Row


def R(block, *cells, start=1):
    """一行；line_id 从 start 开始连续。"""
    return Row(block, tuple(range(start, start + len(cells))), tuple(cells))


# —— 结果 ——
def test_parse_numeric():
    r = parse_result("36.09")
    assert r.result_type is ResultType.numeric and r.value_num == 36.09 and r.flag is None
    assert parse_result("３６．０９").value_num == 36.09  # 全角


def test_parse_numeric_with_flag():
    r = parse_result("8.2↑")
    assert (r.result_type, r.value_num, r.flag) == (ResultType.numeric, 8.2, "↑")
    assert parse_result("5.6 H").flag == "H"


def test_parse_range():
    r = parse_result("<0.010")
    assert (r.result_type, r.value_num, r.comparator) == (ResultType.range, 0.01, Comparator.lt)
    assert parse_result("≥70.0").comparator is Comparator.ge


def test_parse_qualitative_and_text():
    assert parse_result("阴性").result_type is ResultType.qualitative
    assert parse_result("++").result_type is ResultType.qualitative
    r = parse_result("3.l4")  # OCR 把 1 认成 l：不猜，按文字型
    assert r.result_type is ResultType.text and r.value_text == "3.l4"


# —— 参考范围 ——
def test_parse_reference_forms():
    assert (parse_reference("1.00-36.00").low, parse_reference("1.00-36.00").high) == (1.0, 36.0)
    assert (parse_reference("1.7~17").low, parse_reference("1.7~17").high) == (1.7, 17.0)
    assert parse_reference("0-0.10").high == 0.1
    assert (parse_reference(">1.04").low, parse_reference(">1.04").high) == (1.04, None)
    assert (parse_reference("<4.0").low, parse_reference("<4.0").high) == (None, 4.0)
    assert parse_reference("≥70.0").low == 70.0
    r = parse_reference("(1.2-2.4）:1")  # 白球比
    assert (r.low, r.high, r.parsed) == (1.2, 2.4, True)


def test_parse_reference_leading_arrow():
    r = parse_reference("↑0~1.71")  # OCR 把箭头粘到了参考范围前面
    assert (r.low, r.high, r.flag) == (0.0, 1.71, "↑")


def test_parse_reference_unparsed():
    assert not parse_reference("5-2").parsed  # 下限大于上限，多半认错了
    assert not parse_reference("mmol/L").parsed
    assert parse_reference("阴性").parsed and parse_reference("阴性").low is None
    assert not parse_reference(None).parsed


# —— 日期时间（OCR 常丢空格）——
def test_datetime_glued():
    assert parse_datetime("2026-10-0908:49:17").value == datetime(2026, 10, 9, 8, 49, 17)
    assert parse_datetime("2026/10/913:50:12").value == datetime(2026, 10, 9, 13, 50, 12)
    assert parse_datetime("2025/5/149:58:10").value == datetime(2025, 5, 14, 9, 58, 10)


def test_datetime_ambiguous_not_guessed():
    p = parse_datetime("2026/1/112:30")
    assert p.value is None
    assert p.candidates == [datetime(2026, 1, 1, 12, 30), datetime(2026, 1, 11, 2, 30)]


def test_datetime_normal_and_date_only():
    assert parse_datetime("2026-10-09 08:49:17").value == datetime(2026, 10, 9, 8, 49, 17)
    p = parse_datetime("2025/5/14")
    assert p.value == datetime(2025, 5, 14) and not p.has_time
    assert parse_datetime("2026年10月9日 13:50").value == datetime(2026, 10, 9, 13, 50)
    assert parse_datetime("无").value is None


# —— 采样时间 ——
def test_sampled_at_prefers_test_time():
    rows = [R(1, "检验时间：2026-10-0908:49:17", start=1), R(2, "报告时间：2026-10-0910:24:24", start=2)]
    m = find_sampled_at(rows)
    assert m["sampled_at"] == "2026-10-09T00:00:00" and m["sampled_at_label"] == "检验时间"  # 只要日期
    assert m["sampled_at_line_id"] == 1 and m["sampled_at_issue"] is None


def test_sampled_at_empty_label_falls_back_to_report_time():
    # 样例 s7：采样时间是空的，只有接收时间和报告日期 → 用报告日期
    rows = [R(0, "采样时间：", "联系电话：", start=1), R(0, "接收时间：2026/10/913:50:12", start=3),
            R(1, "报告日期：2026/10/915:13:48", start=4)]
    m = find_sampled_at(rows)
    assert m["sampled_at"] == "2026-10-09T00:00:00" and m["sampled_at_label"] == "报告日期"
    assert m["sampled_at_issue"]["code"] == "time_from_report"


def test_sampled_at_falls_back_to_audit_time():
    # 体检报告 PDF：没有采样/检验/报告时间，只有各分组的审核时间、一般项目的检查时间
    rows = [R(0, "审核时间：2026-01-19", "检验师：某某", start=1), R(1, "检查时间：2026-01-18", start=3)]
    m = find_sampled_at(rows)
    assert m["sampled_at"] == "2026-01-19T00:00:00" and m["sampled_at_label"] == "审核时间"
    assert m["sampled_at_issue"] == {"code": "time_from_report", "level": "yellow",
                                     "message": "报告上没有采样/检验日期，暂用“审核时间”的日期"}
    # 总检时间（写结论的日子）排在检查/审核时间之后，即使它出现在前面的页
    assert find_sampled_at([R(0, "总检时间：2026-01-20", start=9)] + rows)["sampled_at_label"] == "审核时间"
    assert find_sampled_at([R(0, "总检时间：2026-01-20", start=9)])["sampled_at_label"] == "总检时间"
    # 有报告时间就不用审核时间；有检验时间就都不用
    rows.append(R(2, "报告时间：2026-01-20 10:00", start=4))
    assert find_sampled_at(rows)["sampled_at_label"] == "报告时间"
    rows.append(R(3, "检验时间：2026-01-19 08:00", start=5))
    assert find_sampled_at(rows)["sampled_at_issue"] is None


def test_sampled_at_value_in_next_cell():
    m = find_sampled_at([R(1, "申请医生：", "某某", "检验日期：", "2025/5/14")])
    assert m["sampled_at"] == "2025-05-14T00:00:00" and m["sampled_at_line_id"] == 4
    assert m["sampled_at_issue"] is None  # 只有日期是正常的，不再提示


def test_sampled_at_missing_and_ambiguous():
    assert find_sampled_at([R(0, "入院时间：2026-11-1115:28")])["sampled_at_issue"]["code"] == "time_missing"
    m = find_sampled_at([R(0, "采样时间：2026/1/112:30")])  # 1月11日 2:30 或 1月1日 12:30：日期不同 → 仍要选
    assert m["sampled_at"] is None and sorted(m["sampled_at_candidates"]) == ["2026-01-01T00:00:00", "2026-01-11T00:00:00"]
    assert m["sampled_at_issue"]["level"] == "red"


# —— 医院、患者 ——
def test_hospital_only_above_table():
    assert find_hospital([R(0, "湖南妇女儿童医院", "姓名：某某")]) == ("湖南妇女儿童医院", 1)
    assert find_hospital([R(0, "湖南妇女儿童医院检验报告单")])[0] == "湖南妇女儿童医院"
    assert find_hospital([R(1, "报告者：", "徐某实验室：发光室")]) == (None, None)
    assert find_hospital([R(0, "心血管内科住院医生")]) == (None, None)  # 样例 s1：不是医院


def test_patient():
    assert find_patient([R(0, "姓名：郑明远", "性别：男", "年龄：59岁")]) == \
        {"patient_name": "郑明远", "patient_sex": "male", "patient_age": 59}
    assert find_patient([R(0, "别：女", "床号：")])["patient_sex"] == "female"  # 标签被裁掉一半
    assert find_patient([R(0, "姓名：", "张三")])["patient_name"] == "张三"
    assert find_patient([R(0, "送检医生：邹小花")]) == {"patient_name": None, "patient_sex": None, "patient_age": None}
    assert find_patient([R(0, "年龄：", "60岁")])["patient_age"] == 60


def test_find_patient_name_stops_at_sex_or_bracket():
    assert find_patient([R(0, "姓名：张三性别：男")])["patient_name"] == "张三"
    assert find_patient([R(0, "姓名：张三性别：男")])["patient_sex"] == "male"
    assert find_patient([R(0, "姓名：张三 性 别：女")])["patient_name"] == "张三"
    p = find_patient([R(0, "姓名：李四（女）")])
    assert (p["patient_name"], p["patient_sex"]) == ("李四", "female")
    assert find_patient([R(0, "姓名：王一男")])["patient_name"] == "王一男"   # 名字末尾的男/女不截掉
    assert find_patient([R(0, "姓名：欧阳娜娜")])["patient_name"] == "欧阳娜娜"


# —— 发给 LLM 的输入 ——
def test_render_rows():
    text = render_rows([R(0, "某医院"), R(1, "项目名称", "结果"), R(1, "尿素", "4.38"), R(2, "TC", "4.16")])
    assert text.splitlines() == ["=== 表头以上 ===", "R1: 某医院", "=== 栏 1 ===", "R2: 项目名称 | 结果",
                                 "R3: 尿素 | 4.38", "=== 栏 2 ===", "R4: TC | 4.16"]


# —— 检验项目 ——
def _lines(rows):
    return [{"line_id": lid, "text": t, "bbox": [lid * 10, 0, lid * 10 + 5, 5], "confidence": 0.99}
            for r in rows for lid, t in zip(r.line_ids, r.cells)]


def item(**kw):
    base = dict(name="", code=None, result="", unit=None, reference=None, flag=None, sample_type="blood", row=1)
    return LlmItem(**{**base, **kw})


def test_build_item_merged_cell():
    rows = [R(1, "ALT", "丙氨酸氨基转移36.09", "1.00-36.00", "U/L", start=14)]
    out = build_items([item(name="丙氨酸氨基转移", code="ALT", result="36.09", unit="U/L", reference="1.00-36.00")],
                      rows, _lines(rows), image_id=7, page_no=1)
    d = out[0]
    assert d["line_ids"] == [14, 15, 16, 17] and d["issues"] == []
    assert (d["result_type"], d["value_num"], d["ref_low"], d["ref_high"]) == ("numeric", 36.09, 1.0, 36.0)
    assert d["bbox"] == [140, 0, 175, 5] and d["image_id"] == 7


def test_build_item_flags_from_strings():
    rows = [R(1, "TG", "甘油三酯", "3.44", "↑0~1.71", "mmoL/L")]
    d = build_items([item(name="甘油三酯", code="TG", result="3.44", unit="mmoL/L", reference="↑0~1.71")],
                    rows, _lines(rows), 1, 1)[0]
    assert d["flag_raw"] == "↑" and d["ref_high"] == 1.71
    assert d["unit_raw"] == "mmoL/L"  # 照抄原文，单位校正在第 7 步


def test_name_star_is_not_flag():
    # 样例 s7：“*胰岛素”的 * 是湖南省互认项目标记
    rows = [R(1, "*胰岛素（空腹）", "13.72", "μIU/ml", "1.50-25.00")]
    d = build_items([item(name="*胰岛素（空腹）", result="13.72", unit="μIU/ml", reference="1.50-25.00", flag="*")],
                    rows, _lines(rows), 1, 1)[0]
    assert d["flag_raw"] is None and d["raw_name"] == "*胰岛素（空腹）"
    rows = [R(1, "尿蛋白", "+", "*")]  # 名称不带 *，结果旁的 * 仍是异常标记
    assert build_items([item(name="尿蛋白", result="+", flag="*")], rows, _lines(rows), 1, 1)[0]["flag_raw"] == "*"


def test_build_item_problems():
    rows = [R(1, "GLU", "葡萄糖", "8.28")]
    out = build_items([item(name="葡萄糖", result="8.28", row=5),       # 行号不存在
                       item(name="葡萄糖", result="9.99", row=1),       # 编造：行里没有 9.99
                       item(name="葡萄糖", result="8.28", row=1),
                       item(name="GLU", result="8.28", row=1)],          # 同一行同一结果：重复
                      rows, _lines(rows), 1, 1)
    assert [i["code"] for d in out for i in d["issues"]] == ["row_invalid", "not_located"]
    assert len(out) == 3


def test_build_item_unparsed_warnings():
    rows = [R(1, "GLU", "葡萄糖", "8.2B", "mmol/L")]
    d = build_items([item(name="葡萄糖", result="8.2B", reference="mmol/L")], rows, _lines(rows), 1, 1)[0]
    assert {i["code"] for i in d["issues"]} == {"result_unparsed", "ref_unparsed"}


def test_merge_and_shift():
    old = [{"image_id": 1, "row": 3, "line_ids": [5]}, {"image_id": 2, "row": 1, "line_ids": [40]}]
    new = [{"image_id": 1, "row": 2, "line_ids": [2]}]
    merged = merge_page_items(old, 1, new, {1: 1, 2: 2})
    assert [(d["id"], d["image_id"], d["row"]) for d in merged] == [(1, 1, 2), (2, 2, 1)]
    shifted = shift_line_ids(merged, {2: -8})
    assert shifted[1]["line_ids"] == [32] and shifted[0]["line_ids"] == [2]


# —— 分组标题（体检报告 PDF：类别名一行，下面几行才是项目）——
def _section_page():
    return [
        R(1, "检验项目名称", "检验结果", "参考范围", "单位", start=1),                              # R1 表头
        R(1, "同型半胱氨酸测定（化学发光法）", "审核时间：2026-01-19", "检验师：某某", start=5),  # R2 分组，同一行有审核信息
        R(1, "同型半胱氨酸(HCY)", "10.21", "5.00-20.00", "µmol/L", start=8),                      # R3
        R(1, "甲功三项", start=12),                                                                # R4 分组，单独一行
        R(1, "审核时间：2026-01-19", "检验师：", "审核者：", start=13),                            # R5
        R(1, "游离三碘甲状腺原氨酸", "4.97", "2.43-6.01", "pmol/L", start=16),                     # R6
        R(1, "游离甲状腺素", "11.05", "9.01-19.05", "pmol/L", start=20),                           # R7
        R(1, "促甲状腺激素", "1.87", "0.35-4.94", "uIU/mL", start=24),                             # R8
    ]


def _sec(row, name):
    from app.services.llm import LlmSection
    return LlmSection(row=row, name=name)


def test_sections_assigned_and_titles_never_items():
    rows = _section_page()
    llm = [item(name="同型半胱氨酸(HCY)", result="10.21", reference="5.00-20.00", unit="µmol/L", row=3, section_row=2),
           # 模型把分组标题也当成了项目，旁边的审核信息当成了结果
           item(name="甲功三项", result="审核时间：2026-01-19 | 检验师：| 审核者：", row=4, section_row=None),
           item(name="游离三碘甲状腺原氨酸", result="4.97", row=6, section_row=4),
           item(name="游离甲状腺素", result="11.05", row=7, section_row=4),
           item(name="促甲状腺激素", result="1.87", row=8, section_row=4)]
    out = build_items(llm, rows, _lines(rows), 1, 1, [_sec(2, "同型半胱氨酸测定（化学发光法）"), _sec(4, "甲功三项")])
    assert [(d["raw_name"], d["section"], d["section_row"]) for d in out] == [
        ("同型半胱氨酸(HCY)", "同型半胱氨酸测定（化学发光法）", 2), ("游离三碘甲状腺原氨酸", "甲功三项", 4),
        ("游离甲状腺素", "甲功三项", 4), ("促甲状腺激素", "甲功三项", 4)]


def test_section_row_with_own_result_stays_an_item():
    # 模型把有结果的行误判为分组：这一行有自己的结果 → 仍是项目，分组不认
    rows = _section_page()
    llm = [item(name="游离甲状腺素", result="11.05", row=7, section_row=6),
           item(name="游离三碘甲状腺原氨酸", result="4.97", row=6)]
    out = build_items(llm, rows, _lines(rows), 1, 1, [_sec(6, "游离三碘甲状腺原氨酸")])
    assert [(d["raw_name"], d["section"]) for d in out] == [("游离甲状腺素", None), ("游离三碘甲状腺原氨酸", None)]


def test_invalid_sections_ignored_items_kept():
    rows = _section_page()
    llm = [item(name="游离三碘甲状腺原氨酸", result="4.97", row=6, section_row=4),
           item(name="游离甲状腺素", result="11.05", row=7, section_row=8),   # 分组在项目下面
           item(name="促甲状腺激素", result="1.87", row=8, section_row=99)]  # 分组行号不存在
    out = build_items(llm, rows, _lines(rows), 1, 1, [_sec(4, "肝功能"), _sec(8, "促甲状腺激素")])  # 名称不在那一行
    assert [d["section"] for d in out] == [None, None, None] and len(out) == 3


def test_section_name_wrapped_to_next_line_and_other_column():
    rows = [R(1, "血清葡萄糖测定（体检空", "审核时间：2026-01-19", start=1), R(1, "腹）", start=3),
            R(1, "空腹葡萄糖", "5.20", "3.90-6.11", "mmol/L", start=4),
            R(2, "尿酸", "400", "208-428", "μmol/L", start=8)]  # 另一栏
    llm = [item(name="空腹葡萄糖", result="5.20", row=3, section_row=1), item(name="尿酸", result="400", row=4, section_row=1)]
    out = build_items(llm, rows, _lines(rows), 1, 1, [_sec(1, "血清葡萄糖测定（体检空腹）")])
    assert [d["section"] for d in out] == ["血清葡萄糖测定（体检空腹）", None]


def test_no_sections_is_backward_compatible():
    rows = _section_page()
    out = build_items([item(name="游离甲状腺素", result="11.05", row=7)], rows, _lines(rows), 1, 1)
    assert out[0]["section"] is None and out[0]["section_row"] is None


def test_missing_section_row_filled_from_nearest_title_above():
    # 实测：模型在 sections 里认出了分组，但项目的 section_row 都是 null
    rows = _section_page()
    llm = [item(name="同型半胱氨酸(HCY)", result="10.21", row=3), item(name="游离甲状腺素", result="11.05", row=7)]
    out = build_items(llm, rows, _lines(rows), 1, 1, [_sec(2, "同型半胱氨酸测定（化学发光法）"), _sec(4, "甲功三项")])
    assert [d["section"] for d in out] == ["同型半胱氨酸测定（化学发光法）", "甲功三项"]
    # 上方没有分组 → 仍然没有
    out = build_items([item(name="同型半胱氨酸(HCY)", result="10.21", row=3)], rows, _lines(rows), 1, 1, [_sec(4, "甲功三项")])
    assert out[0]["section"] is None


# —— 分组跨页延续 ——
def _it(image_id, row, name, section=None):
    return {"image_id": image_id, "page_no": None, "row": row, "raw_name": name, "section": section,
            "section_row": 1 if section else None}


def test_carry_sections_across_adjacent_pages():
    from app.services.extraction import carry_sections
    order = {7: 7, 8: 8, 10: 10}
    items = [_it(7, 20, "游离甲状腺素", "甲功三项"), _it(7, 27, "血红蛋白", "血细胞分析（五分类）"),
             _it(8, 1, "红细胞比积"), _it(8, 2, "平均红细胞体积"),
             _it(8, 26, "总蛋白", "肝功能常规检查"), _it(8, 27, "白蛋白", "肝功能常规检查"),
             _it(10, 1, "尿胆原")]  # 第 9 页被跳过：不相邻，不延续
    out = carry_sections(items, order)
    assert [(d["raw_name"], d["section"], d.get("section_carried", False)) for d in out] == [
        ("游离甲状腺素", "甲功三项", False), ("血红蛋白", "血细胞分析（五分类）", False),
        ("红细胞比积", "血细胞分析（五分类）", True), ("平均红细胞体积", "血细胞分析（五分类）", True),
        ("总蛋白", "肝功能常规检查", False), ("白蛋白", "肝功能常规检查", False), ("尿胆原", None, False)]
    # 重新计算是幂等的；上一页最后一项分组变了，延续的也跟着变
    assert carry_sections(out, order) == out
    out[1]["section"] = None
    assert carry_sections(out, order)[2]["section"] is None


def test_english_ref_conditions_translated():
    from app.services.extraction import choose_ref_option, parse_ref_options
    o = parse_ref_options("FollicularStage：0.43-5.03；LutealStage：0.40-5.55；Postmenopausal：≤0.38")
    assert [x["label"] for x in o] == ["卵泡期", "黄体期", "绝经后"]
    assert o[0]["label_raw"] == "FollicularStage"
    assert choose_ref_option(o, 40, "female") is None  # 月经周期哪一期按年龄性别选不出：让用户选
    o = parse_ref_options("Follicular Phase: 39-375; Mid-cycle Peak: 94-762; Postmenopausal Phase: ≤10")
    assert [x["label"] for x in o] == ["卵泡期", "排卵期", "绝经后"]
    o = parse_ref_options("1st Trimester: 1-5；2nd Trimester: 2-6；Adult: 2-9；Females Pre-menopausal: 1-3；Xyz: 1-2")
    assert [x["label"] for x in o] == ["孕早期", "孕中期", "成人", "女绝经前", "Xyz"]
    assert "label_raw" not in o[-1]  # 对照表里没有的词保留英文


def test_sex_and_age_conditions_choose_by_both():
    from app.services.extraction import choose_ref_option, parse_ref_options
    o = parse_ref_options("男 (18yr - 150yr)：270-1100；男 (10yr - 17yr)：10-500；女：10-80")
    assert [x["label"] for x in o] == ["男18-150岁", "男10-17岁", "女"]
    assert choose_ref_option(o, 40, "male") == 0
    assert choose_ref_option(o, 15, "male") == 1
    assert choose_ref_option(o, 40, "female") == 2
