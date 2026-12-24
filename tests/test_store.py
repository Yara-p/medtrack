"""第 9 步入库的纯函数。"""
import pytest

from app.services import review as rv
from app.services import store
from app.services.units import Conversion

CONV = [Conversion("GLU", "mg/dL", "mmol/L", 0.0555), Conversion("", "g/dL", "g/L", 10.0)]
STD = {"GLU": "mmol/L", "ALT": "U/L", "HGB": "g/L", "AG": None, "HBSAG": None, "HBSAB": None}


def item(**kw):
    base = {"id": 1, "raw_name": "葡萄糖", "raw_code": None, "raw_value": "5.2", "unit_raw": "mmol/L", "unit": "mmol/L",
            "ref_text": "3.9-6.1", "ref_low": 3.9, "ref_high": 6.1, "flag_raw": None, "sample_type": "blood",
            "result_type": "numeric", "value_num": 5.2, "comparator": None, "value_text": None,
            "line_ids": [11, 12], "bbox": [0, 0, 10, 10], "issues": [], "item_code": "GLU", "item_name": "葡萄糖"}
    return {**base, **kw}


# —— 标准化 ——
def test_standardize_converts_value_and_reference():
    it = item(raw_value="99", value_num=99.0, unit_raw="mg/dl", unit="mg/dL", ref_low=70.0, ref_high=110.0)
    s = store.standardize(it, "GLU", "mmol/L", CONV)
    assert s.problem is None and s.unit_std == "mmol/L"
    assert s.value_std == pytest.approx(5.4945) and s.ref_low == pytest.approx(3.885) and s.ref_high == pytest.approx(6.105)
    same = store.standardize(item(), "GLU", "mmol/L", CONV)
    assert (same.value_std, same.ref_low, same.ref_high) == (5.2, 3.9, 6.1)


def test_standardize_generic_conversion_and_range_value():
    s = store.standardize(item(item_code="HGB", raw_value="<13.5", result_type="range", comparator="<", value_num=13.5,
                               unit="g/dL", ref_low=12.0, ref_high=16.0), "HGB", "g/L", CONV)
    assert s.value_std == pytest.approx(135) and s.ref_high == pytest.approx(160)


def test_standardize_problems():
    assert "单位不确定" in store.standardize(item(unit=None), "GLU", "mmol/L", CONV).problem
    assert "无法换算" in store.standardize(item(unit="μmol/L"), "GLU", "mmol/L", CONV).problem
    # 没有标准单位（比值）：原样保存
    s = store.standardize(item(item_code="AG", unit=None, unit_raw=None, value_num=1.5), "AG", None, CONV)
    assert s.problem is None and s.value_std == 1.5 and s.unit_std is None
    # 定性结果不需要单位
    q = item(item_code="HBSAG", result_type="qualitative", value_num=None, value_text="阴性", unit=None, unit_raw="S/CO",
             ref_low=None, ref_high=None)
    assert store.standardize(q, "HBSAG", None, CONV).problem is None


def test_unit_problems_and_blocking():
    items = [item(), item(id=2, unit=None, item_name="血红蛋白", item_code="HGB"), item(id=3, item_code=None, item_name=None)]
    probs = store.unit_problems(items, STD, CONV)
    assert len(probs) == 1 and probs[0].startswith("血红蛋白")
    d = {"meta": {"sampled_at": "2026-01-19T00:00:00"}, "items": items[:2]}
    assert rv.blocking_reasons(d, 1) == []  # 2026-11-22 起单位不确定不拦确认


def test_build_rows_stores_unit_problems_as_printed():
    """单位没认出来 / 换算不了：照原值入库，没有换算值；没有指标（连名称都没有）的跳过。"""
    no_unit = item(id=2, unit=None, unit_raw=None, item_name="血红蛋白", item_code="HGB", value_num=130.0,
                   raw_value="130", ref_low=115.0, ref_high=150.0)
    nameless = item(id=3, item_code=None, item_name=None)
    rows = store.build_rows([no_unit, nameless], STD, {}, CONV)
    assert len(rows) == 1
    r = rows[0]
    assert (r.item_code, r.value_num, r.value_std, r.unit_std, r.ref_low, r.ref_high) == ("HGB", 130.0, None, None, None, None)
    assert r.is_abnormal is False  # 异常仍按原值和报告上的参考范围判断


def test_new_item_specs_and_units():
    a = item(item_code=None, item_name="胱抑素C", new_item={"name": "胱抑素C", "unit": "mg/L"}, unit="mg/L")
    b = item(id=2, item_code=None, item_name="胱抑素C", new_item={"name": " 胱抑素c", "unit": None})
    specs = store.new_item_specs([a, b])
    assert len(specs) == 1 and specs[0].std_unit == "mg/L" and specs[0].key == "new:胱抑素c"
    assert store.unit_problems([a], STD, CONV) == []
    # 已有同名自定义项目：按它的标准单位换算
    assert store.unit_problems([a], {**STD, "new:胱抑素c": "μmol/L"}, CONV)


# —— 入库行 ——
def test_build_rows_judges_abnormal_and_marks_edits():
    items = [item(raw_value="7.2↑", value_num=7.2, flag_raw="↑"),
             item(id=2, item_code="HBSAB", raw_name="乙肝表面抗体", result_type="qualitative", value_num=None,
                  value_text="阳性", raw_value="阳性", unit=None, unit_raw=None, ref_text="阴性", ref_low=None,
                  ref_high=None, edited=True),
             item(id=3, issues=[{"code": "not_located", "level": "red", "message": ""}], checked=True)]
    rows = store.build_rows(items, STD, {"HBSAB": True}, CONV)
    assert rows[0].is_abnormal and rows[0].flag == "high" and rows[0].value_std == 7.2
    assert not rows[1].is_abnormal and rows[1].was_edited  # 乙肝表面抗体阳性不算异常
    assert rows[2].validation_status == "not_found"
    f = rows[0].db_fields()
    assert f["ocr_line_ids"] == [11, 12] and "item_code" not in f and "draft_item_id" not in f


def test_build_rows_uses_chosen_ref_option():
    # 分段参考范围：确认页选定的那一段已写在 ref_low/ref_high
    it = item(item_code="ALT", raw_value="45", value_num=45.0, unit="U/L", ref_text="男：9-50；女：7-40",
              ref_low=7.0, ref_high=40.0)
    assert store.build_rows([it], STD, {}, CONV)[0].flag == "high"


# —— 去重 ——
def ex(i, code="GLU", value=5.2, rt="numeric", text=None, comp=None, report=9, raw=None):
    return store.Existing(i, report, code, rt, value, comp, text, value, "mmol/L" if rt != "qualitative" else None,
                          raw or (text or str(value)))


def test_same_value_rules():
    rows = store.build_rows([item(raw_value="99", value_num=99.0, unit="mg/dL")], STD, {}, CONV)
    assert store.same_value(rows[0], ex(1, value=99 * 0.0555))        # 不同单位，换算后相同
    assert not store.same_value(rows[0], ex(1, value=5.4))
    q = store.build_rows([item(item_code="HBSAG", result_type="qualitative", value_num=None, value_text="阴性(-)",
                               raw_value="阴性(-)", unit=None)], STD, {}, CONV)[0]
    assert store.same_value(q, ex(2, "HBSAG", None, "qualitative", "阴性"))
    assert not store.same_value(q, ex(2, "HBSAG", None, "qualitative", "阳性"))
    r = store.build_rows([item(result_type="range", comparator="<", value_num=0.5, raw_value="<0.5")], STD, {}, CONV)[0]
    assert not store.same_value(r, ex(3, value=0.5))                   # “<0.5”和“0.5”不同
    assert store.same_value(r, ex(3, value=0.5, rt="range", comp="<"))


def test_find_duplicates_and_plan():
    rows = store.build_rows([item(), item(id=2, item_code="ALT", unit="U/L", raw_value="30", value_num=30.0),
                             item(id=3, item_code="HGB", unit="g/L", raw_value="130", value_num=130.0),
                             item(id=4, item_code="HGB", unit="g/L", raw_value="130", value_num=130.0),
                             item(id=5, item_code="HGB", unit="g/L", raw_value="128", value_num=128.0)], STD, {}, CONV)
    existing = [ex(100, "GLU", 5.2), ex(101, "ALT", 25.0, report=8)]
    dups = {d.row.draft_item_id: d for d in store.find_duplicates(rows, existing)}
    assert dups[1].kind == "same" and dups[1].existing[0].id == 100
    assert dups[2].kind == "conflict" and dups[2].can_replace
    assert 3 not in dups
    assert dups[4].kind == "same" and dups[4].earlier            # 本报告里重复的一行
    assert dups[5].kind == "conflict" and not dups[5].can_replace  # 只和本报告的另一行不同

    plan = store.plan_store(rows, list(dups.values()), {})
    assert [r.draft_item_id for r in plan.insert] == [2, 3, 5] and plan.delete_ids == []
    assert {d.row.draft_item_id for d in plan.skipped_same} == {1, 4}
    plan = store.plan_store(rows, list(dups.values()), {2: store.REPLACE, 5: store.SKIP})
    assert plan.delete_ids == [101] and [r.draft_item_id for r in plan.insert] == [2, 3]
    assert [r.draft_item_id for r in plan.skipped_user] == [5]
    # 只能替换已入库的：本报告内的冲突选“替换”按都保留处理
    plan = store.plan_store(rows, list(dups.values()), {5: store.REPLACE})
    assert plan.delete_ids == [] and 5 in [r.draft_item_id for r in plan.insert]


# —— 别名 ——
INDEX = {("葡萄糖", ""): "GLU", ("血红蛋白", ""): "HGB", ("白细胞", "urine"): "U_WBC", ("白细胞", ""): "WBC",
         ("红细胞压积", ""): "HCT"}


def test_alias_plan():
    items = [
        item(),                                                                  # 自动匹配：不存
        item(id=2, raw_name="★红细胞比积", item_code="HCT", user_item_code="HCT"),  # 用户选的、查不到：存
        item(id=3, raw_name="葡萄糖（己糖激酶法）", user_item_code="GLU"),           # 去掉括号就查得到：不存
        item(id=4, raw_name="血红蛋白", item_code="HCT", user_item_code="HCT"),   # 已属于别的项目：不覆盖
        item(id=5, raw_name="PCT", item_code="HCT", user_item_code="HCT"),        # 有歧义的别名永不保存
        item(id=6, raw_name="镜检白细胞", item_code="U_WBC", user_item_code="U_WBC", sample_type="urine"),
        item(id=7, raw_name="胱抑素", item_code=None, new_item={"name": "胱抑素C", "unit": "mg/L"}),
    ]
    acts = {a.alias: a for a in store.alias_plan(items, INDEX, {"HCT": "", "U_WBC": "urine", "GLU": ""})}
    assert set(acts) == {"红细胞比积", "血红蛋白", "镜检白细胞", "胱抑素C", "胱抑素"}
    assert acts["红细胞比积"].conflict_with is None and acts["红细胞比积"].context == ""
    assert acts["血红蛋白"].conflict_with == "HGB"
    assert acts["镜检白细胞"].context == "urine"
    assert acts["胱抑素C"].item_code == "new:胱抑素c" and acts["胱抑素"].item_code == "new:胱抑素c"


def test_new_item_specs_category():
    a = item(item_code=None, item_name="X", new_item={"name": "X", "unit": None})
    b = item(id=2, item_code=None, item_name="X", new_item={"name": "X", "unit": None, "category": "hormone"})
    assert store.new_item_specs([a, b])[0].category == "hormone"   # 同名的有一行选了类别就用它
    own = item(item_code=None, item_name="TSH（uIU/mL）",
               new_item={"name": "TSH（uIU/mL）", "unit": "uIU/mL", "base": "TSH", "category": "lipid"})
    spec = store.new_item_specs([own])[0]
    assert spec.base_code == "TSH" and spec.category is None    # 新单位沿用字典项目的类别


def test_auto_new_units_for_unconvertible_units():
    """确认提交时：单位换算不到标准单位的数值项目，按报告上的单位自动“新建单位”（base = 原指标）。"""
    bad = item(id=1, item_code="CUSTOM_1", item_name="有核红细胞", unit=None, unit_raw="%", value_num=0.2)
    ok = item(id=2)
    no_unit = item(id=3, item_code="CUSTOM_1", item_name="有核红细胞", unit=None, unit_raw=None, value_num=0.2)
    std = {**STD, "CUSTOM_1": "#/100 WBC"}
    assert len(store.unit_problems([bad, ok, no_unit], std, CONV)) == 2
    out = store.auto_new_units([bad, ok, no_unit], std, CONV, {"CUSTOM_1": "有核红细胞"})
    a, b, c = out
    assert a["new_item"] == {"name": "有核红细胞（%）", "unit": "%", "base": "CUSTOM_1"}
    assert (a["base_code"], a["base_name"], a["user_item_code"]) == ("CUSTOM_1", "有核红细胞", None)
    assert b == ok and not c.get("new_item")            # 没印单位的不替用户猜
    assert [s.base_code for s in store.new_item_specs(out)] == ["CUSTOM_1"]
    assert len(store.unit_problems(out, std, CONV)) == 1  # 只剩没单位的那项


def test_alias_source_new_item_vs_user_choice():
    """新建指标时存的名称/原文记为 new_item；用户在“修改”里选的记为 user。"""
    items = [item(id=2, raw_name="红细胞比积", item_code="HCT", user_item_code="HCT"),
             item(id=7, raw_name="Nucleated RBC", item_code=None, new_item={"name": "有核红细胞", "unit": None})]
    acts = {a.alias: a for a in store.alias_plan(items, INDEX, {"HCT": ""})}
    assert acts["红细胞比积"].source == store.ALIAS_SOURCE_USER
    assert acts["有核红细胞"].source == acts["Nucleated RBC"].source == store.ALIAS_SOURCE_NEW


def test_is_user_choice():
    from datetime import datetime, timedelta, timezone
    t = datetime(2026, 11, 22, 2, 8, 26)
    assert store.is_user_choice("user", False, t, t)                      # 选了字典项目
    assert not store.is_user_choice("new_item", True, t, t)               # 新建指标时存的
    assert not store.is_user_choice("seed", False)
    # 旧数据都记为 user：和自建指标同一次入库建的 → 新建时存的；隔了很久 → 用户后来选的
    assert not store.is_user_choice("user", True, t + timedelta(seconds=0.02), t)
    assert store.is_user_choice("user", True, t + timedelta(days=2), t)
    assert not store.is_user_choice("user", True, t.replace(tzinfo=timezone.utc), t)  # 一个带时区也能比
