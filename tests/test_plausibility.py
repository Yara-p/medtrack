"""plausibility（第 7c 步）：计算公式、数量级、预判异常；以及 verify 里的 OCR 置信度。不依赖数据库。"""
from pathlib import Path

from app.services.dictionary import build_alias_index, load_dictionary
from app.services.ocr_layout import Row
from app.services.plausibility import check_formulas, check_magnitude, check_report, prejudge
from app.services.verify import ItemInfo, VerifyContext, verify_draft

DATA = Path(__file__).resolve().parent.parent / "data"
D = load_dictionary(DATA)
STD = {it.code: it.std_unit for it in D.items}
NAMES = {it.code: it.name_cn for it in D.items}
HIN = {it.code: it.high_is_normal for it in D.items}
CTX = VerifyContext(build_alias_index(D.items),
                    {it.code: ItemInfo(it.code, it.name_cn, it.std_unit, it.high_is_normal) for it in D.items},
                    D.conversions)


def it(code, raw, unit=None, low=None, high=None, flag=None, rtype="numeric", text=None):
    num = None
    if rtype == "numeric":
        num = float(raw)
    return {"item_code": code, "raw_value": raw, "value_num": num, "result_type": rtype, "value_text": text,
            "comparator": None, "unit": unit if unit is not None else STD.get(code), "ref_low": low,
            "ref_high": high, "ref_text": None, "flag_raw": flag, "issues": []}


def codes_at(result, i):
    return [x["code"] for x in result.get(i, [])]


# —— 计算公式 ——
def test_protein_formula_holds():
    """s1：总蛋白 65.5、白蛋白 41.5、球蛋白 24.0、白球比 1.7。"""
    items = [it("TP", "65.5"), it("ALB", "41.5"), it("GLB", "24.0"), it("A_G", "1.7")]
    assert check_formulas(items, STD, NAMES, D.conversions) == {}


def test_protein_formula_catches_misread_digit():
    items = [it("TP", "65.5"), it("ALB", "41.5"), it("GLB", "29.0")]  # OCR 把 24.0 认成 29.0
    r = check_formulas(items, STD, NAMES, D.conversions)
    assert codes_at(r, 0) == codes_at(r, 1) == codes_at(r, 2) == ["formula_mismatch"]
    msg = r[2][0]["message"]
    assert "24.00" in msg and "29.0" in msg and "可能识别错误" in msg and "总蛋白、白蛋白、球蛋白" in msg


def test_rounding_tolerance():
    """印的都是整数：TP 66、ALB 42、GLB 23 —— 真实值可能是 65.6 − 42.4 = 23.2，不算错。"""
    assert check_formulas([it("TP", "66"), it("ALB", "42"), it("GLB", "23")], STD, NAMES, D.conversions) == {}


def test_bilirubin_formula():
    ok = [it("TBIL", "12.74"), it("DBIL", "3.14"), it("IBIL", "9.60")]
    assert check_formulas(ok, STD, NAMES, D.conversions) == {}
    bad = [it("TBIL", "12.74"), it("DBIL", "3.14"), it("IBIL", "6.60")]
    assert codes_at(check_formulas(bad, STD, NAMES, D.conversions), 2) == ["formula_mismatch"]


def test_red_cell_indices_with_hct_in_l_per_l():
    """HCT 印 L/L：先换算到标准单位 %（0.45 L/L = 45%）。"""
    items = [it("RBC", "5.00"), it("HGB", "150"), it("HCT", "0.450", unit="L/L"),
             it("MCV", "90.0"), it("MCH", "30.0"), it("MCHC", "333")]
    assert check_formulas(items, STD, NAMES, D.conversions) == {}
    items[3] = it("MCV", "98.0")
    assert codes_at(check_formulas(items, STD, NAMES, D.conversions), 3) == ["formula_mismatch"]


def test_differential():
    items = [it("WBC", "6.50"), it("NEUT_PCT", "60.0"), it("LYMPH_PCT", "30.0"), it("MONO_PCT", "7.0"),
             it("EO_PCT", "2.5"), it("BASO_PCT", "0.5"), it("NEUT_ABS", "3.90"), it("BASO_ABS", "0.03")]
    assert check_formulas(items, STD, NAMES, D.conversions) == {}
    items[2] = it("LYMPH_PCT", "80.0")  # 加起来 150%
    r = check_formulas(items, STD, NAMES, D.conversions)
    assert "formula_mismatch" in codes_at(r, 1) and "150.0%" in r[1][-1]["message"]


def test_formula_skipped_when_unit_unknown_or_item_repeated():
    items = [it("TP", "65.5"), it("ALB", "41.5"), it("GLB", "29.0", unit="")]
    items[2]["unit"] = None
    assert check_formulas(items, STD, NAMES, D.conversions) == {}
    items = [it("TP", "65.5"), it("ALB", "41.5"), it("GLB", "29.0"), it("GLB", "24.0")]
    assert check_formulas(items, STD, NAMES, D.conversions) == {}


def test_manual_wording():
    items = [it("TP", "65.5"), it("ALB", "41.5"), it("GLB", "29.0")]
    msg = check_formulas(items, STD, NAMES, D.conversions, manual=True)[0][0]["message"]
    assert "可能输入有误" in msg and "原图" not in msg


# —— 数量级 ——
def test_magnitude():
    assert check_magnitude(it("GLU", "496", low=3.9, high=6.11))["code"] == "magnitude"  # 漏了小数点
    assert check_magnitude(it("K", "0.3", low=3.5, high=5.3))["code"] == "magnitude"
    assert check_magnitude(it("GLU", "4.96", low=3.9, high=6.11)) is None
    assert check_magnitude(it("CRP", "180", low=0, high=10)) is None  # 豁免
    assert check_magnitude(it("ALT", "1200", low=7, high=40)) is None
    assert check_magnitude(it("EO_ABS", "0.00", low=0.02, high=0.52)) is None
    assert check_magnitude(it("TC", "4.5", low=0, high=0)) is None  # 没有可用的界限


# —— 预判异常 ——
def test_prejudge():
    ab, c = prejudge(it("TG", "3.92", low=0.23, high=1.7), False)
    assert ab == {"is_abnormal": True, "direction": "high", "reason": "高于参考范围"} and c is None
    ab, c = prejudge(it("HDL_C", "0.54", low=0.83, high=1.96, flag="↑"), False)
    assert ab["direction"] == "low" and c["code"] == "flag_conflict" and "“↑”" in c["message"]
    ab, c = prejudge(it("GLU", "4.96", low=3.9, high=6.11), False)
    assert ab["is_abnormal"] is False and c is None


def test_prejudge_high_is_normal():
    hbsab = it("HBSAB", "阳性", rtype="qualitative", text="阳性")
    assert prejudge(hbsab, True)[0]["is_abnormal"] is False
    assert prejudge(hbsab, False)[0]["is_abnormal"] is True


def test_check_report_is_idempotent():
    items = [it("TP", "65.5"), it("ALB", "41.5"), it("GLB", "29.0", low=20, high=40)]
    once = check_report(items, STD, NAMES, HIN, D.conversions)
    twice = check_report(once, STD, NAMES, HIN, D.conversions)
    assert once == twice and [x["code"] for x in once[2]["issues"]] == ["formula_mismatch"]


# —— 整份草稿：置信度、状态 ——
def _draft_item(raw_value, row=1, ref="3.9-6.11"):
    return {"image_id": 1, "page_no": 1, "row": row, "raw_name": "葡萄糖", "raw_code": "GLU",
            "raw_value": raw_value, "unit_raw": "mmol/L", "ref_text": ref, "flag_raw": None, "sample_type": "blood",
            "result_type": "numeric", "value_num": float(raw_value), "comparator": None, "value_text": None,
            "ref_low": 3.9, "ref_high": 6.11, "issues": []}


def test_low_confidence_value():
    rows = {1: [Row(1, (10, 11, 12, 13, 14), ("GLU", "葡萄糖", "4.96", "mmol/L", "3.9-6.11"))]}
    conf = {10: 0.99, 11: 0.99, 12: 0.62, 13: 0.97, 14: 0.95}
    d = verify_draft({"items": [_draft_item("4.96")]}, rows, CTX, conf)
    x = d["items"][0]
    assert [i["code"] for i in x["issues"]] == ["low_confidence"] and "62%" in x["issues"][0]["message"]
    assert x["value_confidence"] == 0.62 and x["status"] == "yellow"
    conf[12] = 0.95
    assert verify_draft({"items": [_draft_item("4.96")]}, rows, CTX, conf)["items"][0]["status"] == "ok"


def test_draft_gets_abnormal_and_status():
    rows = {1: [Row(1, (1, 2, 3, 4, 5), ("GLU", "葡萄糖", "8.28", "mmol/L", "3.9-6.11"))]}
    x = verify_draft({"items": [_draft_item("8.28")]}, rows, CTX)["items"][0]
    assert x["abnormal"]["direction"] == "high" and x["status"] == "ok"  # 异常本身不是识别问题


def test_non_hdl_formula():
    # 体检报告 PDF 第 9 页：总胆固醇 3.60、高密度脂蛋白 1.08、非HDL-C 2.52
    ok = [it("TC", "3.60"), it("HDL_C", "1.08"), it("NON_HDL_C", "2.52")]
    assert check_formulas(ok, STD, NAMES, D.conversions) == {}
    bad = [it("TC", "3.60"), it("HDL_C", "1.08"), it("NON_HDL_C", "2.82")]  # OCR 把 5 认成 8
    out = check_formulas(bad, STD, NAMES, D.conversions)
    assert set(out) == {0, 1, 2}
    assert "总胆固醇 − 高密度脂蛋白胆固醇 算出来约是 2.520" in out[2][0]["message"]
    # 没印非HDL-C 就不检查
    assert check_formulas([it("TC", "3.60"), it("HDL_C", "1.08")], STD, NAMES, D.conversions) == {}
