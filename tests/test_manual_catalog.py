"""手动录入的项目提示：用真实字典（data/*.csv）检查搜索规则。页面上的 JS 用同样的规则（static/item_suggest.js，手动录入页和核对页共用）。"""
from pathlib import Path

from app.services.dictionary import load_dictionary
from app.services.manual import CatalogSource, build_catalog, search_catalog

DATA = Path(__file__).resolve().parent.parent / "data"


def catalog():
    d = load_dictionary(DATA)
    return build_catalog([CatalogSource(it.code, it.name_cn, it.abbr, it.std_unit, it.context,
                                        [(c, d.categories[c]) for c in it.categories], it.aliases, it.sort_order)
                          for it in d.items])


CAT = catalog()


def codes(q, limit=8):
    return [h["code"] for h in search_catalog(CAT, q, limit)]


def test_blood_glucose_suggests_fasting_and_2h():
    hits = search_catalog(CAT, "血糖")
    # 别名、名称匹配排在类别之前：空腹、随机、餐后1小时、餐后2小时（字典顺序）
    assert [h["code"] for h in hits[:4]] == ["GLU", "GLU_RANDOM", "GLU_1H", "GLU_2H"]
    assert hits[0]["label"] == "空腹血糖"     # 名称“葡萄糖”不含“血糖”：显示包含它的最长别名
    assert hits[3]["label"] == ""             # “餐后2小时血糖”本身就含
    assert (hits[0]["unit"], hits[0]["sample"]) == ("mmol/L", "blood")
    assert "U_GLU" not in codes("血糖")[:2]


def test_abbr_and_alias():
    assert codes("ALT")[0] == "ALT"
    assert codes("谷丙")[0] == "ALT"
    assert codes("ｈｂａ１ｃ")[0] == "HBA1C"  # 全角也行


def test_category_keywords_list_category_items():
    hits = search_catalog(CAT, "血脂", limit=20)
    lipid = {h["code"] for h in hits if h["label"] == "类别：血脂"}
    assert {"TC", "TG", "HDL_C", "LDL_C"} <= lipid
    assert {"FT3", "FT4", "TSH"} <= set(codes("甲功", limit=20))


def test_urine_items_default_to_urine_sample():
    hit = next(h for h in search_catalog(CAT, "尿蛋白") if h["code"] == "U_PRO")
    assert hit["sample"] == "urine"


def test_empty_and_unknown():
    assert search_catalog(CAT, "") == [] and search_catalog(CAT, "完全不存在的项目xyz") == []


def test_new_dictionary_items_and_aliases():
    assert codes("红细胞比积")[0] == "HCT"
    assert codes("好胆固醇")[0] == "HDL_C" and codes("坏胆固醇")[0] == "LDL_C"
    assert codes("非HDL")[0] == "NON_HDL_C"
    assert codes("胃蛋白酶原Ⅰ")[0] == "PGI" and codes("胃蛋白酶原Ⅱ")[0] == "PGII"  # 罗马数字 NFKC 成 I / II
    assert codes("幽门螺旋杆菌")[0] == "HP" and codes("血氨")[0] == "NH3"


def test_typical_range_hint_in_standard_unit():
    """蓝字提示的常用范围来自 data/typical_ranges.csv（标准单位）；随机血糖那种只核对数量级的不显示。"""
    from app.services.manual import typical_text
    from app.services.typical import load_typical_ranges

    t = load_typical_ranges(DATA)
    hint = {c: typical_text(c, r.low, r.high) for c, r in t.items()}
    assert hint["GLU"] == "3.9-6.1" and t["GLU"].unit == "mmol/L"
    assert hint["GLU_2H"] == "<7.8"       # 下限为 0 → 只写上限
    assert hint["EGFR"] == "≥90"          # 只有下限
    assert hint["GLU_RANDOM"] == ""
    d = load_dictionary(DATA)
    it = next(i for i in d.items if i.code == "GLU")
    cat = build_catalog([CatalogSource(it.code, it.name_cn, it.abbr, it.std_unit, typical=hint["GLU"])])
    assert cat[0]["typical"] == "3.9-6.1" and cat[0]["unit"] == "mmol/L"
