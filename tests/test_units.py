from app.services.units import Conversion, convert, normalize_unit


def test_micro_variants():
    # u、希腊字母 μ、微符号 µ（U+00B5）都统一为 μ
    assert normalize_unit("umol/L") == normalize_unit("µmol/L") == normalize_unit("μmol/l") == "μmol/L"


def test_count_units():
    assert normalize_unit("10^9/L") == normalize_unit("×10⁹/L") == normalize_unit("10*9/L") == "10^9/L"
    # PDF 体检报告：*10^9/L，以及 U+02C6 的 ˆ
    assert normalize_unit("*10^9/L") == normalize_unit("*10ˆ9/L") == "10^9/L"
    assert normalize_unit("*10ˆ12/L") == "10^12/L"


def test_grams_not_confused_with_giga():
    assert normalize_unit("g/L") == "g/L"
    assert normalize_unit("G/L") != "10^9/L"


def test_equivalent_insulin_units():
    assert normalize_unit("μIU/mL") == normalize_unit("mU/L") == "mIU/L"


def test_unknown_unit_kept():
    assert normalize_unit(" 滴度 ") == "滴度"


CONV = [
    Conversion("GLU", "mg/dL", "mmol/L", 0.0555),
    Conversion("", "g/dL", "g/L", 10),
    Conversion("HBA1C", "mmol/mol", "%", 0.09148, 2.152),
]


def test_item_specific_conversion():
    assert round(convert(100, "mg/dl", "mmol/L", "GLU", CONV), 2) == 5.55


def test_generic_conversion():
    assert convert(13.5, "g/dL", "g/L", "HGB", CONV) == 135


def test_affine_conversion():
    # 48 mmol/mol ≈ 6.5%
    assert round(convert(48, "mmol/mol", "%", "HBA1C", CONV), 1) == 6.5


def test_same_unit_and_missing():
    assert convert(5.0, "mmol/L", "mmol/L", "GLU", CONV) == 5.0
    assert convert(5.0, "mg/dL", "mmol/L", "TC", CONV) is None


def test_spellings_of_same_unit():
    from app.services.units import spellings, unit_key
    m = spellings(["mIU/L", "pmol/L"])
    assert m[unit_key("uIU/mL")] == "mIU/L" and m[unit_key("μIU/mL")] == "mIU/L"
    assert m[unit_key("pmol/L")] == "pmol/L"
    assert unit_key("mmol/L") not in m


def test_display_unit_keeps_printed_spelling():
    from app.services.verify import display_unit
    assert display_unit({"unit": "mIU/L", "unit_raw": "uIU/mL"}) == "uIU/mL"
    assert display_unit({"unit": "U/L", "unit_raw": "IU/L"}) == "IU/L"
    assert display_unit({"unit": "mmol/L", "unit_raw": "mmo1/L"}) == "mmol/L"   # 字形修正后显示修正的写法
    assert display_unit({"unit": "μmol/L", "unit_raw": "mol/L"}) == "μmol/L"   # 校正过的单位：显示校正后的
    assert display_unit({"unit": None, "unit_raw": "1/L"}) == "1/L"
    assert display_unit({"unit": "g/L", "unit_raw": None}) == "g/L"
