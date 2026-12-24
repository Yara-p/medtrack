from pathlib import Path

from app.services.dictionary import build_alias_index, load_dictionary, lookup, validate

DATA = Path(__file__).resolve().parent.parent / "data"
D = load_dictionary(DATA)
INDEX = build_alias_index(D.items)


def test_dictionary_is_valid():
    assert validate(D, DATA) == []


def test_size():
    assert len(D.items) >= 150


def test_every_item_has_explanation():
    for it in D.items:
        assert it.description and it.high_meaning and it.low_meaning, it.code


def test_alt_aliases():
    for name in ["谷丙转氨酶", "丙氨酸氨基转移酶", "ＡＬＴ", "gpt", "SGPT"]:
        assert lookup(INDEX, name) == "ALT", name


def test_raw_code_fallback():
    assert lookup(INDEX, "谷丙转氨酶(新)", raw_code="ALT") == "ALT"


def test_urine_vs_blood_context():
    assert lookup(INDEX, "白细胞") == "WBC"
    assert lookup(INDEX, "白细胞", context="urine") == "U_WBC"
    assert lookup(INDEX, "白细胞", context="stool") == "S_WBC"
    assert lookup(INDEX, "葡萄糖") == "GLU"
    assert lookup(INDEX, "葡萄糖", context="urine") == "U_GLU"


def test_urine_context_falls_back_to_generic():
    # 尿液语境下找不到的名称，回退到通用项目
    assert lookup(INDEX, "尿微量白蛋白", context="urine") == "MALB"


def test_percent_vs_absolute_not_merged():
    assert lookup(INDEX, "NEUT%") == "NEUT_PCT"
    assert lookup(INDEX, "NEUT#") == "NEUT_ABS"


def test_crp_vs_hscrp_not_merged():
    assert lookup(INDEX, "C反应蛋白") == "CRP"
    assert lookup(INDEX, "超敏C反应蛋白") == "HS_CRP"


def test_ambiguous_pct_not_indexed():
    assert lookup(INDEX, "PCT") is None
    assert lookup(INDEX, "血小板压积") == "PLTCRIT"
    assert lookup(INDEX, "降钙素原") == "PCT"


def test_tumor_marker_spellings():
    for name in ["CA19-9", "CA199", "CA19.9", "糖类抗原19-9"]:
        assert lookup(INDEX, name) == "CA199", name


def test_english_names():
    cases = {"Gamma-Glutamyl Transferase": "GGT", "T4, Free": "FT4", "Free T3": "FT3",
             "ALT (SGPT)": "ALT", "Prothrombin Time": "PT", "Troponin I": "CTNI",
             "C-Reactive Protein": "CRP", "hs-CRP": "HS_CRP", "CA 19-9": "CA199",
             "Hepatitis B Surface Antigen": "HBSAG", "Uric Acid": "UA", "Magnesium": "MG",
             "Plateletcrit": "PLTCRIT", "Body Mass Index": "BMI"}
    for name, code in cases.items():
        assert lookup(INDEX, name) == code, name


def test_english_urine_and_stool_names_need_context():
    assert lookup(INDEX, "Glucose") == "GLU"
    assert lookup(INDEX, "Glucose", context="urine") == "U_GLU"
    assert lookup(INDEX, "Protein, Urine", context="urine") == "U_PRO"
    assert lookup(INDEX, "Protein") is None          # 不把单独的 Protein 当成血清总蛋白
    assert lookup(INDEX, "Occult Blood", context="urine") == "U_BLD"
    assert lookup(INDEX, "Occult Blood", context="stool") == "S_OB"
