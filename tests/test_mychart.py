"""美国 MyChart 英文报告按版式读取（纯函数）。坐标仿照真实样例的渲染图（约 2600 × 2000 像素），内容是虚构的。"""
from app.services import mychart as mc
from app.services.abnormal import classify_qualitative
from app.services.review import MemberInfo, pick_member

W, H = 2585, 2000
_id = iter(range(1, 10_000))


def L(text, x1, y1, x2=None, h=55, bold=False):
    d = {"line_id": next(_id), "text": text, "bbox": [x1, y1, x2 or x1 + 20 * len(text), y1 + h], "confidence": 1.0}
    if bold:
        d["bold"] = True
    return d


def cbc_page():
    """两栏色条卡片：名称（粗体）/ Normal range / 结果（粗体）/ 坐标轴数字。"""
    return [
        L("Name: Test Person | DOB: 3/15/1990 | MRN: 123 | Legal Name: Test Person", 480, 120),
        L("CBC", 218, 293, h=90),
        L("Collected on Jan 08, 2025 3:10 PM", 218, 384),
        L("WBC", 244, 603, bold=True), L("RBC", 1542, 603, bold=True),
        L("Normal range: 4.00 - 10.00 K/uL", 244, 665), L("Normal range: 3.90 - 5.20 M/uL", 1542, 665),
        L("4.68", 572, 738, bold=True), L("3.47 Low", 1592, 738, bold=True),
        L("4", 537, 903, h=30), L("10", 1134, 893), L("3.9", 1836, 893), L("5.2", 2432, 893),
        L("Hemoglobin", 244, 1009, bold=True), L("Hematocrit", 1542, 1009, bold=True),
        L("Normal range: 11.2 - 15.7 g/dL", 244, 1071), L("Normal range: 34.0 - 45.0 %", 1542, 1071),
        L("10.7 Low", 364, 1144, bold=True), L("33.3 Low", 1691, 1144, bold=True),
        L("11.2", 514, 1299), L("15.7", 1120, 1299), L("34", 1825, 1310), L("45", 2432, 1310),
    ]


def footer(y=1600):
    return [L("Collection date: Jan 08, 2025 3:10 PM", 218, y), L("Specimens: Blood (Peripheral)", 218, y + 57),
            L("Resulting lab:", 218, y + 114), L("TEST CITY HOSPITAL LABORATORY", 218, y + 171),
            L("MyChart® licensed from Epic Systems Corporation© 1999 - 2026", 968, y + 300)]


def items(lines, specimen=None):
    return [(i.name, i.result, i.unit, i.reference, i.flag, i.sample_type) for i in mc.page_items(lines, W, H, specimen)
            if not i.note]


def test_two_column_cards():
    got = items(cbc_page() + footer(), "blood")
    assert got == [
        ("WBC", "4.68", "K/uL", "4.00-10.00", None, "blood"),
        ("RBC", "3.47", "M/uL", "3.90-5.20", "L", "blood"),
        ("Hemoglobin", "10.7", "g/dL", "11.2-15.7", "L", "blood"),
        ("Hematocrit", "33.3", "%", "34.0-45.0", "L", "blood"),
    ]


def test_card_line_ids_cover_name_range_and_value():
    lines = cbc_page()
    rbc = next(i for i in mc.page_items(lines, W, H) if i.name == "RBC")
    texts = {ln["line_id"]: ln["text"] for ln in lines}
    assert [texts[i] for i in rbc.line_ids] == ["RBC", "Normal range: 3.90 - 5.20 M/uL", "3.47 Low"]


def test_full_width_card_value_right_of_middle_and_comment():
    """通栏卡片：结果色块在页面中线右边；下面的说明文字不是结果。"""
    lines = [L("Sodium", 244, 134, bold=True), L("Normal range: 136 - 145 mmol/L", 244, 196),
             L("139", 1341, 269, bold=True), L("136", 1115, 430), L("145", 1825, 430),
             L("Calcium Level Total", 244, 549, bold=True), L("Normal range: 8.6 - 10.3 mg/dL", 244, 611),
             L("9.5", 1243, 684, bold=True), L("8.6", 1119, 844), L("10.3", 1829, 844),
             L("LIPEMIA PRESENT. LIPEMIA AFFECTS ALC, ALT, ALP", 244, 905),
             L("Estimated GFR", 244, 1000, bold=True), L("Normal range: 60 mL/min/1.73m2 or above", 244, 1062),
             L("The eGFRcr is calculated with the 2021 CKD-EPI formula: 142 x 0.9", 244, 1120),
             L("128", 1500, 1300, bold=True), L("60", 1119, 1450)]
    assert items(lines) == [("Sodium", "139", "mmol/L", "136-145", None, "other"),
                            ("Calcium Level Total", "9.5", "mg/dL", "8.6-10.3", None, "other"),
                            ("Estimated GFR", "128", "mL/min/1.73m2", "≥60", None, "other")]


def test_value_cards_unit_line_and_no_value():
    lines = [L("Albumin Level Urine Random", 244, 100, bold=True), L("Normal range: 1.8 mg/dL or below", 244, 160),
             L("Value", 312, 260), L("<1.0", 312, 312, bold=True),
             L("Creatinine Urine Random", 1400, 100, bold=True), L("mg/dL", 1400, 160),
             L("Value", 1468, 260), L("20.37", 1468, 312, bold=True),
             L("Alb/Creat Ratio, Ur", 244, 520, bold=True), L("Value", 312, 620), L("No value", 312, 672, bold=True),
             L("UNABLE TO CALC", 244, 800)]
    all_ = mc.page_items(lines, W, H, "urine")
    assert items(lines, "urine") == [("Albumin Level Urine Random", "<1.0", "mg/dL", "≤1.8", None, "urine"),
                                     ("Creatinine Urine Random", "20.37", "mg/dL", None, None, "urine")]
    assert [i.note for i in all_ if i.note] == ["没有结果（No value）"]


def test_qualitative_and_text_results():
    lines = [L("Chlamydia trachomatis RNA", 244, 100, bold=True), L("Normal value: Negative", 244, 160),
             L("Value", 312, 260), L("Negative", 312, 312, bold=True),
             L("Cytologic Diagnosis", 244, 520, bold=True), L("Value", 312, 620),
             L("Negative for intraepithelial lesion or malignancy.", 312, 672, bold=True)]
    all_ = mc.page_items(lines, W, H)
    assert items(lines) == [("Chlamydia trachomatis RNA", "Negative", None, "Negative", None, "other")]
    assert all_[1].note == "文字结果，不是检验数值"


def test_conditional_ranges_after_value():
    """Quest 的 Value 卡片：分期 / 男女分开的参考范围写在结果下面。"""
    lines = [L("Testosterone Total", 244, 603, bold=True), L("ng/dL", 244, 665), L("Value", 312, 764),
             L("62", 312, 816, bold=True), L("Normal Range: Males (18yr - 150yr) 270 - 1100 ng/dL", 244, 941),
             L("Females 10 - 80 ng/dL", 244, 992),
             L("Free Estradiol", 1400, 603, bold=True), L("pg/mL", 1400, 665), L("Value", 1468, 764),
             L("1.26", 1468, 816, bold=True), L("Female Reference Ranges for Estradiol, Free", 1400, 941),
             L("Follicular Stage: 0.43-5.03", 1400, 1043), L("Postmenopausal: < or = 0.38", 1400, 1094)]
    got = items(lines)
    assert got[0][3] == "男 (18yr - 150yr)：270-1100；女：10-80" and got[0][2] == "ng/dL"
    assert got[1][3] == "Follicular Stage：0.43-5.03；Postmenopausal：≤0.38" and got[1][2] == "pg/mL"


def test_without_bold_falls_back_to_layout():
    """旧上传的文字层没有字重：按 “Normal range” 上方左对齐的一行找名称。"""
    lines = [{**ln, "bold": False} for ln in cbc_page()]
    assert [g[:2] for g in items(lines)] == [("WBC", "4.68"), ("RBC", "3.47"), ("Hemoglobin", "10.7"),
                                             ("Hematocrit", "33.3")]


def test_parse_normal():
    assert mc.parse_normal("Normal range: 4.00 - 10.00 K/uL") == ("4.00-10.00", "K/uL")
    assert mc.parse_normal("Normal range: 30 ng/mL or above") == ("≥30", "ng/mL")
    assert mc.parse_normal("Normal range: 0 #/100 WBC or below") == ("≤0", "#/100 WBC")
    assert mc.parse_normal("Normal range: 35.1 – 43.9 fL") == ("35.1-43.9", "fL")
    assert mc.parse_normal("Normal value: Negative") == ("Negative", None)
    assert mc.parse_normal("Normal Range: Males (18yr - 150yr) 270 - 1100 ng/dL") == (None, None)


def test_parse_normal_word_before_number():
    assert mc.parse_normal("Normal range: below 190 mg/dL") == ("<190", "mg/dL")
    assert mc.parse_normal("Normal range: less than 5.0 mg/L") == ("<5.0", "mg/L")
    assert mc.parse_normal("Normal range: above 40 mg/dL") == (">40", "mg/dL")
    assert mc.parse_normal("Normal range: greater than 60 mL/min/BSA") == (">60", "mL/min/BSA")
    assert mc.parse_normal("Normal range: 190 mg/dL or below") == ("≤190", "mg/dL")  # 原规则不变


def test_parse_normal_no_established_range():
    assert mc.parse_normal("Normal value: No established reference range mg/dL") == (None, "mg/dL")
    assert mc.parse_normal("Normal value: No established reference range mg/L") == (None, "mg/L")
    assert mc.parse_normal("Normal value: No reference range established") == (None, None)
    assert mc.parse_normal("Normal value: Not established") == (None, None)
    assert mc.parse_normal("Normal value: Negative") == ("Negative", None)
    assert mc.no_reference_unit("Negative") is None


def test_meta_and_detection():
    lines = cbc_page() + footer()
    texts = [ln["text"] for ln in lines]
    assert mc.is_mychart(texts)
    assert not mc.is_mychart(["姓名：张三", "白细胞 5.0 3.5-9.5"])
    meta = mc.build_meta(lines)
    assert meta["sampled_at"] == "2025-01-08T00:00:00" and meta["sampled_at_label"] == "Collected on"
    assert meta["hospital_name"] == "TEST CITY HOSPITAL LABORATORY"
    assert meta["patient_name"] == "Test Person" and meta["patient_age"] == 34
    assert mc.specimen_of(texts) == "blood"
    assert mc.parse_date("Mar 04, 2026 11:20 AM").isoformat() == "2026-03-04"


def test_hospital_skips_browser_header():
    lines = [L("Collected on Nov 14, 2024 7:00 PM", 0, 0), L("Resulting lab:", 0, 100),
             L("https://example.org/MyChartPRD/app/test-results/details?x=1", 0, 160), L("2/3", 0, 220),
             L("TEST MEDICAL CENTER LAB", 0, 280)]
    assert mc.build_meta(lines)["hospital_name"] == "TEST MEDICAL CENTER LAB"


def test_english_qualitative_words():
    assert classify_qualitative("Not Detected") == "negative"
    assert classify_qualitative("Nonreactive") == "negative"
    assert classify_qualitative("Detected") == "positive"


def test_english_printed_name_does_not_propose_new_member():
    members = [MemberInfo(1, "张三", "female")]
    pick = pick_member({"patient_name": "Test Person", "patient_sex": None}, members, 1, False)
    assert pick.member_id == 1 and pick.missing_name is None


def test_normal_value_with_numeric_range():
    assert mc.parse_normal("Normal value: 35.1 - 43.9 fL") == ("35.1-43.9", "fL")
    assert mc.parse_normal("Normal value: 0.00 - 0.40 umol/L") == ("0.00-0.40", "umol/L")


def test_zero_zero_range_is_not_suspect():
    from app.services.verify import check_ref_text, ref_order_bad

    assert check_ref_text("0.0-0.0") == [] and not ref_order_bad("0.0-0.0")
    assert check_ref_text("17~8.3") and ref_order_bad("17~8.3")
