"""核对页重复项提示（duplicates.py）。"""
from app.services import duplicates as dup
from app.services import review as rv


def it(**kw):
    base = {"raw_name": "", "raw_value": "1", "sample_type": "", "issues": [], "status": "ok"}
    return {**base, **kw}


def codes(item):
    return [i["code"] for i in item["issues"]]


def test_same_dictionary_item_twice():
    items = [it(raw_name="白细胞计数", raw_value="6.2", item_code="WBC", item_name="白细胞计数"),
             it(raw_name="White Blood Count", raw_value="6.2", item_code="WBC", item_name="白细胞计数",
                match_source="llm"),
             it(raw_name="血红蛋白", item_code="HGB", item_name="血红蛋白")]
    out = dup.check_duplicates(items)
    assert codes(out[0]) == codes(out[1]) == ["duplicate"] and codes(out[2]) == []
    assert "“White Blood Count 6.2”" in out[0]["issues"][0]["message"] and "「白细胞计数」" in out[0]["issues"][0]["message"]


def test_ai_name_equals_recognized_item():
    """AI 译名（新指标）和另一行已对上的字典指标同名 → 重复。"""
    items = [it(raw_name="白细胞计数", item_code="WBC", item_name="白细胞计数"),
             it(raw_name="Leukocyte Count", item_code=None, match_source="llm_new",
                llm_match={"name": "Leukocyte Count", "code": None, "name_cn": "白细胞计数"})]
    out = dup.check_duplicates(items)
    assert codes(out[0]) == codes(out[1]) == ["duplicate"]


def test_two_ai_names_and_own_unit():
    a = it(raw_name="Absolute NRBC", match_source="llm_new", llm_match={"name_cn": "有核红细胞绝对值"})
    b = it(raw_name="NRBC Abs", match_source="llm_new", llm_match={"name_cn": "有核红细胞绝对值"})
    own = it(raw_name="TSH", item_code="CUSTOM_9", item_name="TSH（uIU/mL）", base_code="TSH", base_name="促甲状腺激素")
    tsh = it(raw_name="促甲状腺激素", item_code="TSH", item_name="促甲状腺激素")
    out = dup.check_duplicates([a, b, own, tsh])
    assert all(codes(x) == ["duplicate"] for x in out)


def test_different_specimen_or_items_not_duplicates():
    items = [it(raw_name="白细胞", item_code="WBC", item_name="白细胞计数"),
             it(raw_name="白细胞", item_code="U_WBC", item_name="尿白细胞", sample_type="urine"),
             it(raw_name="X", item_code=None)]  # 没有对应、没有译名：不参与
    assert all(codes(x) == [] for x in dup.check_duplicates(items))


def test_recomputed_and_highlighted():
    items = [it(raw_name="A", item_code="WBC", item_name="白细胞计数"),
             it(raw_name="B", item_code="WBC", item_name="白细胞计数")]
    out = dup.check_duplicates(items)
    out = dup.check_duplicates([out[0], {**out[1], "item_code": "HGB", "item_name": "血红蛋白"}])  # 改掉一行 → 提示消失
    assert codes(out[0]) == codes(out[1]) == []
    row = {**dup.check_duplicates(items)[0], "status": "yellow"}
    assert [r["short"] for r in rv.row_reasons(row)] == ["重复项"]
