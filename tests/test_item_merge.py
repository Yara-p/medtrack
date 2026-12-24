"""同一个检查被分成几个指标（2026-11-26）：单位写法、百分比/绝对值按单位改对、按报告原名并入字典指标。"""
from pathlib import Path

from app.services.custom_items import alias_target
from app.services.dictionary import build_alias_index, load_dictionary
from app.services.units import convert, normalize_unit
from app.services.verify import ItemInfo, VerifyContext, verify_item

DATA = Path(__file__).resolve().parent.parent / "data"
D = load_dictionary(DATA)
INDEX = build_alias_index(D.items)
CTX = VerifyContext(index=INDEX, conversions=D.conversions,
                    items={it.code: ItemInfo(it.code, it.name_cn, it.std_unit) for it in D.items})


def it(name, unit, value="0", sample=""):
    return {"raw_name": name, "raw_code": "", "raw_value": value, "unit_raw": unit, "sample_type": sample,
            "result_type": "numeric", "value_num": float(value), "issues": []}


def test_us_unit_spellings():
    assert normalize_unit("Thousand/uL") == "10^9/L" and normalize_unit("Thousand/μL") == "10^9/L"
    assert normalize_unit("Million/uL") == "10^12/L"
    assert normalize_unit("ug/mg") == "mg/g" and normalize_unit("μg/mg") == "mg/g"
    assert normalize_unit("#/100WBC") == "/100 WBC" == normalize_unit("#/100 WBC")


def test_nrbc_per_100_wbc_is_percent_only_for_nrbc():
    assert convert(2.0, "/100 WBC", "%", "NRBC_PCT", D.conversions) == 2.0
    assert convert(2.0, "/100 WBC", "%", "NEUT_PCT", D.conversions) is None


def test_new_items_match_by_alias_and_unit():
    assert verify_item(it("Platelet Count", "Thousand/uL", "178"), None, CTX)["item_code"] == "PLT"
    assert verify_item(it("Nucleated RBC", "#/100WBC"), None, CTX)["item_code"] == "NRBC_PCT"
    assert verify_item(it("Auto Nucleated Red Cell Count", "%"), None, CTX)["item_code"] == "NRBC_PCT"
    assert verify_item(it("Absolute NRBC", "10E3/mcL"), None, CTX)["item_code"] == "NRBC_ABS"
    assert verify_item(it("VLDL Cholesterol Cal", "mg/dL", "6"), None, CTX)["item_code"] == "VLDL_C"
    assert verify_item(it("Very Low Density Lipoprotein", "mg/dL", "8"), None, CTX)["item_code"] == "VLDL_C"
    acr = verify_item(it("Albumin/Creatinine Ratio, Urine", "ug/mg", "4.3", "urine"), None, CTX)
    assert acr["item_code"] == "U_ACR" and acr["unit"] == "mg/g"


def test_percent_or_absolute_follows_the_unit():
    """名称对到百分比，印的却是绝对值的单位 → 改用绝对值（反过来也一样），黄色提示。"""
    out = verify_item(it("Nucleated RBC", "10^9/L"), None, CTX)
    assert out["item_code"] == "NRBC_ABS" and any(i["code"] == "unit_sibling" for i in out["issues"])
    out = verify_item(it("Neutrophils", "K/uL", "3.1"), None, CTX)
    assert out["item_code"] == "NEUT_ABS"
    out = verify_item(it("Absolute NRBC", "%"), None, CTX)
    assert out["item_code"] == "NRBC_PCT"
    out = verify_item(it("Neutrophils", "%", "55"), None, CTX)          # 单位对得上：不动
    assert out["item_code"] == "NEUT_PCT" and not any(i["code"] == "unit_sibling" for i in out["issues"])
    out = verify_item(it("Neutrophils", "mg/dL", "55"), None, CTX)      # 两边都不认识：不动
    assert out["item_code"] == "NEUT_PCT"


def test_alias_target_needs_every_raw_name_to_agree():
    assert alias_target(["Auto Nucleated Red Cell Count"], "", INDEX) == "NRBC_PCT"
    assert alias_target(["Very Low Density Lipoprotein", "VLDL Cholesterol Cal"], "", INDEX) == "VLDL_C"
    assert alias_target(["Albumin/Creatinine Ratio, Urine"], "urine", INDEX) == "U_ACR"
    assert alias_target(["Nucleated RBC", "Absolute NRBC"], "", INDEX) is None   # 指向不同的指标
    assert alias_target(["Free Estradiol"], "", INDEX) is None                   # 查不到：不合并
    assert alias_target(["Estradiol", "Free Estradiol"], "", INDEX) is None
    assert alias_target([], "", INDEX) is None
