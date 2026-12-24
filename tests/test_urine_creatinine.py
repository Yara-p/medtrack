"""血肌酐（CREA）和尿肌酐（U_CREA）分开：字典写法按标本区分；模型把尿液的行对到血肌酐时改用尿肌酐。"""
from pathlib import Path

from app.services.dictionary import build_alias_index, load_dictionary
from app.services.units import convert
from app.services.verify import ItemInfo, VerifyContext, llm_match, match_item

DATA = Path(__file__).resolve().parent.parent / "data"
D = load_dictionary(DATA)
CTX = VerifyContext(index=build_alias_index(D.items), conversions=D.conversions,
                    items={it.code: ItemInfo(it.code, it.name_cn, it.std_unit) for it in D.items})


def it(name, sample="", **kw):
    return {"raw_name": name, "raw_code": "", "sample_type": sample, "issues": [], **kw}


def test_dictionary_by_specimen():
    assert match_item(it("Creatinine"), CTX, None).code == "CREA"
    assert match_item(it("肌酐"), CTX, None).code == "CREA"
    assert match_item(it("Creatinine", "urine"), CTX, None).code == "U_CREA"   # 尿液面板里只写 Creatinine
    assert match_item(it("Creatinine, Urine", "urine"), CTX, None).code == "U_CREA"
    assert match_item(it("尿肌酐", "urine"), CTX, None).code == "U_CREA"
    assert match_item(it("Creatinine, Random Urine", "urine"), CTX, None).code == "U_CREA"


def test_units():
    assert abs(convert(80.0, "mg/dL", "μmol/L", "U_CREA", D.conversions) - 7072) < 1
    assert convert(8.5, "mmol/L", "μmol/L", "U_CREA", D.conversions) == 8500


def test_model_pick_moved_to_urine_twin():
    row = it("Creatinine Random UR", "urine", llm_match={"name": "Creatinine Random UR", "context": "urine",
                                                         "code": "CREA"})
    m = llm_match(row, CTX)
    assert m.code == "U_CREA" and m.source == "llm"
    blood = it("Creat", "", llm_match={"name": "Creat", "context": "", "code": "CREA"})
    assert llm_match(blood, CTX).code == "CREA"                       # 血液的行不动


def test_ai_chinese_name_finds_urine_item():
    row = it("Creatinine, Urine (random)", "urine",
             llm_match={"name": "Creatinine, Urine (random)", "context": "urine", "code": None,
                        "name_cn": "尿肌酐（仪器法）"})
    assert llm_match(row, CTX).code == "U_CREA"
