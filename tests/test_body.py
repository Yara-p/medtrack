"""身高、体重、BMI：表单数值、BMI 分类、从体检单文字读取、加进草稿、BMI 默认参考范围。"""
from pathlib import Path

from app.services import body
from app.services.accounts import parse_member_form
from app.services.dictionary import build_alias_index, load_dictionary
from app.services.extraction import add_body_items
from app.services.ocr_layout import Row
from app.services.typical import load_typical_ranges
from app.services.verify import ItemInfo, VerifyContext, verify_draft

DATA = Path(__file__).resolve().parent.parent / "data"
D = load_dictionary(DATA)
CTX = VerifyContext(index=build_alias_index(D.items), conversions=D.conversions,
                    items={it.code: ItemInfo(it.code, it.name_cn, it.std_unit) for it in D.items},
                    typical=load_typical_ranges(DATA))


def rows(*cell_lists):
    """每行的 line_id 依次编号。"""
    out, n = [], 0
    for cells in cell_lists:
        out.append(Row(1, tuple(range(n + 1, n + 1 + len(cells))), tuple(cells)))
        n += len(cells)
    return out


def test_parse_number():
    assert body.parse_number("", 30, 250) == (None, "")
    assert body.parse_number(" 164.55 ", 30, 250) == (164.6, "")
    assert body.parse_number("164，5", 30, 250) == (164.5, "")
    assert body.parse_number("abc", 30, 250)[1] == "请填写数字"
    assert body.parse_number("1.65", 30, 250)[1].startswith("请检查数值")


def test_member_form_height_weight():
    form, errors = parse_member_form("王丽", "female", "", "", height="164.5", weight="60.4")
    assert errors == {} and form.height_cm == 164.5 and form.weight_kg == 60.4
    _, errors = parse_member_form("王丽", "female", "", "", height="1.65", weight="x")
    assert set(errors) == {"height", "weight"}


def test_bmi_and_class():
    assert body.bmi(164.5, 60.4) == 22.3
    assert body.bmi(None, 60) is None and body.bmi(170, None) is None
    assert body.bmi_class(18.4).label == "偏瘦" and body.bmi_class(18.4).direction == "low"
    assert body.bmi_class(18.5).label == "正常" and body.bmi_class(23.9).direction == "none"
    assert body.bmi_class(24.0).label == "超重" and body.bmi_class(27.9).direction == "high"
    assert body.bmi_class(28.0).label == "肥胖"
    assert body.bmi_class(30, age=12) is None   # 儿童不套用成人标准
    assert body.bmi_class(None) is None


def test_find_body_physical_exam_page():
    """体检报告第 4 页“一般项目”：两栏并排，单位大小写不一。"""
    rs = rows(["项目", "结果", "项目", "结果"],
              ["血压", "145/87 mmHg", "身高", "164.5 CM"],
              ["BMI", "22.32 kg/m²", "脉搏", "80 次/分"],
              ["体重", "60.4 Kg", "--", "--"])
    f = body.find_body(rs)
    assert (f["HEIGHT"].raw_value, f["HEIGHT"].unit_raw, f["HEIGHT"].row) == ("164.5", "CM", 2)
    assert f["HEIGHT"].line_ids == (7, 8) and f["HEIGHT"].name == "身高"
    assert (f["WEIGHT"].raw_value, f["WEIGHT"].unit_raw) == ("60.4", "Kg")
    assert (f["BMI"].raw_value, f["BMI"].unit_raw, f["BMI"].name) == ("22.32", "kg/m²", "BMI")


def test_find_body_variants_and_noise():
    f = body.find_body(rows(["身高：170cm 体重：65.5kg"], ["体重指数(BMI)：22.7"]))
    assert f["HEIGHT"].raw_value == "170" and f["WEIGHT"].raw_value == "65.5" and f["BMI"].raw_value == "22.7"
    # 说明文字、超出范围、标准体重、米制身高都不要
    f = body.find_body(rows(["体重指数是体重除以身高的平方"], ["标准体重 60 kg"], ["身高 1.65 m"], ["体重 900 kg"]))
    assert f == {}


def test_add_body_items_and_verify():
    rs = rows(["血压", "145/87 mmHg", "身高", "164.5 CM"], ["BMI", "22.32 kg/m²"], ["体重", "60.4 Kg"])
    ocr = [{"line_id": i, "bbox": [0, i * 10, 50, i * 10 + 8]} for i in range(1, 9)]
    items = add_body_items([], {5: rs}, {5: ocr}, {5: 4})
    assert [it["raw_name"] for it in items] == ["身高", "BMI", "体重"]   # 按行排序
    assert items[0]["bbox"] == [0, 30, 50, 48] and items[0]["section"] == "一般项目" and items[0]["body"]
    draft = verify_draft({"items": items}, {5: rs}, CTX)
    by = {it["item_code"]: it for it in draft["items"]}
    assert by["HEIGHT"]["unit"] == "cm" and by["WEIGHT"]["unit"] == "kg" and by["BMI"]["unit"] == "kg/m²"
    assert all(it["status"] == "ok" for it in draft["items"]), [it["issues"] for it in draft["items"]]
    # BMI 没印参考范围 → 补上中国成人标准
    assert by["BMI"]["ref_text"] == "18.5-23.9" and by["BMI"]["ref_default"]
    assert (by["BMI"]["ref_low"], by["BMI"]["ref_high"]) == (18.5, 23.9)
    assert by["HEIGHT"]["ref_text"] is None
    # 再跑一次：不重复添加；已有 LLM 抽到的同一项目时不加
    again = add_body_items(draft["items"], {5: rs}, {5: ocr}, {5: 4})
    assert len(again) == 3
    llm_height = {**draft["items"][0], "body": False}
    assert [it.get("item_code") for it in add_body_items([llm_height], {5: rs}, {5: ocr}, {5: 4})].count("HEIGHT") == 1


def test_add_body_items_nothing_found_returns_same_list():
    items = [{"image_id": 5, "row": 1, "raw_name": "ALT"}]
    assert add_body_items(items, {5: rows(["ALT", "20"])}, {5: []}, {5: 1}) is items


def test_body_item_without_unit_gets_std_unit():
    rs = rows(["身高", "170"], ["体重", "65"])
    d = verify_draft({"items": add_body_items([], {1: rs}, {1: []}, {1: 1})}, {1: rs}, CTX)
    assert [(it["item_code"], it["unit"], it["status"]) for it in d["items"]] == [
        ("HEIGHT", "cm", "yellow"), ("WEIGHT", "kg", "yellow")]
    assert d["items"][0]["issues"][0]["code"] == "unit_inferred"
