"""item_ai.py：新指标说明的提示词和回答检查（不调用模型）。"""
from app.services import item_ai as ai


def test_prompt_contains_item_and_categories():
    p = ai.build_prompt(ai.NewItemInfo("某罕见指标", "U/L", "血液", "0-40"), [("liver", "肝功能"), ("kidney", "肾功能")])
    assert "某罕见指标" in p and "U/L" in p and "0-40" in p and "liver=肝功能" in p and "other" in p
    q = ai.build_prompt(ai.NewItemInfo("某定性指标", qualitative=True), [])
    assert "定性" in q and "单位" not in q


def test_parse_answer():
    data = {"description": "这是一项肝脏相关的酶，反映肝细胞情况。", "high_meaning": "偏高可能与肝细胞受损有关。",
            "low_meaning": "一般没有特别意义。", "category": "liver"}
    e = ai.parse_answer(data, {"liver", "kidney"})
    assert e.category == "liver" and e.description.startswith("这是")
    assert ai.parse_answer({**data, "category": "other"}, {"liver"}).category is None
    assert ai.parse_answer({**data, "category": "made_up"}, {"liver"}).category is None
    assert ai.parse_answer({**data, "description": " "}, {"liver"}) is None


def test_parse_answer_cleans_text():
    e = ai.parse_answer({"description": "字典里\n没有的   指标，" + "很" * 600, "high_meaning": "", "low_meaning": "",
                         "category": ""}, set())
    assert "字典" not in e.description and "\n" not in e.description and len(e.description) <= ai.MAX_LEN["description"]
