"""按名称含义对应指标（name_match.py + verify.llm_match）：纯逻辑，不调用模型。"""
from app.services import name_match as nm
from app.services.verify import ItemInfo, VerifyContext, verify_item

CANDS = [nm.Candidate("WBC", "白细胞计数", "WBC", "White Blood Cell"),
         nm.Candidate("U_GLU", "尿葡萄糖", "GLU", "Glucose", "urine")]
CTX = VerifyContext(index={}, items={"WBC": ItemInfo("WBC", "白细胞计数", "10^9/L"),
                                     "U_GLU": ItemInfo("U_GLU", "尿葡萄糖", "")})


def test_english_name_picks_full_name():
    assert nm.english_name(["白细胞", "WBC", "White Blood Cell"]) == "White Blood Cell"
    assert nm.english_name(["TSH Reflex Order", "sTSH", "Thyroid Stimulating Hormone", "Thyrotropin X"]) ==         "Thyroid Stimulating Hormone / TSH Reflex Order"
    assert nm.english_name(["白细胞", "WBC"]) == ""


def test_pending_skips_matched_edited_and_already_asked():
    items = [{"raw_name": "White Blood Count"},
             {"raw_name": "ALT", "item_code": "ALT"},
             {"raw_name": "X", "edited": True},
             {"raw_name": "Y", "new_item": {"name": "Y"}},
             {"raw_name": "Glucose", "sample_type": "urine",
              "llm_match": {"name": "Glucose", "context": "urine", "code": None, "name_cn": None}},
             {"raw_name": "Glucose", "sample_type": "blood",
              "llm_match": {"name": "Glucose", "context": "urine", "code": None, "name_cn": None}},
             {"raw_name": "NRBC", "llm_match": {"name": "NRBC", "context": "", "code": None}}]
    assert [q.index for q in nm.pending(items)] == [0, 5, 6]  # 样本变了、旧版本没有中文名的要重新问


def test_prompt_lists_candidates_and_names():
    p = nm.build_prompt([nm.Query(0, "White Blood Count", "", "")], CANDS)
    assert "WBC | 白细胞计数 | WBC | White Blood Cell | 血液等" in p
    assert "U_GLU | 尿葡萄糖 | GLU | Glucose | 尿液" in p
    assert "1 | White Blood Count | - | 未注明" in p
    assert nm.schema(["WBC"])["properties"]["matches"]["items"]["properties"]["code"]["enum"] == ["WBC", nm.NONE]


def test_parse_answer_ignores_bad_numbers_and_codes():
    qs = [nm.Query(3, "White Blood Count", "", ""), nm.Query(7, "Anion Gap", "", ""), nm.Query(9, "Z", "", "")]
    data = {"matches": [{"no": 1, "code": "WBC"}, {"no": 2, "code": "NONE"}, {"no": 3, "code": "MADEUP"},
                        {"no": 9, "code": "WBC"}, "junk"]}
    assert nm.parse_answer(data, qs, {"WBC"}) == {3: nm.Answer("WBC", None), 7: nm.Answer(None, None)}
    named = {"matches": [{"no": 2, "code": "NONE", "name_cn": " 阴离子 间隙。"}, {"no": 1, "code": "WBC", "name_cn": "WBC"}]}
    assert nm.parse_answer(named, qs, {"WBC"}) == {7: nm.Answer(None, "阴离子间隙"), 3: nm.Answer("WBC", None)}


def test_apply_and_verify_uses_match_only_while_name_unchanged():
    items = [{"raw_name": "White Blood Count", "raw_value": "6.1", "unit_raw": "K/uL", "sample_type": "blood", "issues": []}]
    qs = nm.pending(items)
    out = nm.apply(items, qs, {0: nm.Answer("WBC", "白细胞计数")})
    assert "llm_match" not in items[0] and out[0]["llm_match"] == {"name": "White Blood Count", "context": "", "code": "WBC",
                                                                 "name_cn": "白细胞计数"}
    v = verify_item(out[0], None, CTX)
    assert v["item_code"] == "WBC" and v["match_source"] == "llm" and v["status"] == "yellow"
    assert [i["code"] for i in v["issues"] if i["code"] in ("llm_match", "unmatched")] == ["llm_match"]
    assert "白细胞计数" in next(i["message"] for i in v["issues"] if i["code"] == "llm_match")
    # 名称改了（重新识别成别的字）→ 不再采用
    changed = verify_item({**out[0], "raw_name": "Red Blood Count"}, None, CTX)
    assert changed["item_code"] is None and "unmatched" in [i["code"] for i in changed["issues"]]
    # 模型说“都不是”、也没给中文名 → 照旧没匹配上
    none = verify_item(nm.apply(items, qs, {0: nm.Answer(None, None)})[0], None, CTX)
    assert none["item_code"] is None and "unmatched" in [i["code"] for i in none["issues"]]


def test_chinese_name_found_in_dictionary_or_marks_new_item():
    from app.services import review as rv

    ctx = VerifyContext(index={("白细胞", ""): "WBC"}, items=CTX.items)
    items = [{"raw_name": "Leukocyte Total", "raw_value": "6.1", "sample_type": "blood", "issues": []},
             {"raw_name": "Nucleated RBC", "raw_value": "0", "unit_raw": "/100 WBC", "sample_type": "blood", "issues": []}]
    qs = nm.pending(items)
    out = nm.apply(items, qs, {0: nm.Answer(None, "白细胞"), 1: nm.Answer(None, "有核红细胞")})
    found = verify_item(out[0], None, ctx)   # 中文名就是指标库里的写法 → 对应过去
    assert found["item_code"] == "WBC" and found["match_source"] == "llm"
    new = verify_item(out[1], None, ctx)     # 还找不到 → 黄色“新指标”
    assert new["item_code"] is None and new["match_source"] == "llm_new" and new["status"] == "yellow"
    msg = next(i["message"] for i in new["issues"] if i["code"] == "llm_new")
    assert msg == "指标库里没有“Nucleated RBC”，确认时将新建为「有核红细胞」，请核对"
    assert "unmatched" not in [i["code"] for i in new["issues"]]
    assert rv.row_reasons(new)[0]["short"] == "AI翻译名"
    assert rv.row_reasons(found)[0]["short"] == "AI翻译名"
    # 确认提交：按中文名新建，不受“有相近指标”的限制
    d, ask = rv.auto_new_items({"items": [new]}, lambda n: [("RBC", "红细胞计数", 99)])
    assert ask == [] and d["items"][0]["new_item"]["name"] == "有核红细胞" and d["items"][0]["auto_new"]


def test_translation_fills_chinese_names_for_none_answers():
    qs = [nm.Query(0, "Nucleated RBC", "", ""), nm.Query(4, "Xyzzq", "", ""), nm.Query(6, "WBC count", "", "")]
    p = nm.translate_prompt(qs)
    assert p.splitlines()[1] == "1 | Nucleated RBC | - | 未注明 | -" and len(p.splitlines()) == 4
    names = nm.parse_translation({"names": [{"no": 1, "name_cn": "有核红细胞"}, {"no": 2, "name_cn": ""},
                                            {"no": 5, "name_cn": "乱"}, {"no": 3, "name_cn": "white"}]}, qs)
    assert names == {0: "有核红细胞"}
    answers = {0: nm.Answer(None, None), 4: nm.Answer(None, None), 6: nm.Answer("WBC", None)}
    assert nm.merge(answers, names) == {0: nm.Answer(None, "有核红细胞"), 4: nm.Answer(None, None), 6: nm.Answer("WBC", None)}


def test_clean_name_moves_leading_method_to_the_end():
    assert nm.clean_name_cn("（仪器法）有核红细胞计数") == "有核红细胞计数（仪器法）"
    assert nm.clean_name_cn("有核红细胞计数（仪器法）。") == "有核红细胞计数（仪器法）"


def test_translate_prompt_lists_existing_names():
    p = nm.translate_prompt([nm.Query(0, "Absolute NRBC", "", "")], ["白细胞计数", "有核红细胞", "有核红细胞"])
    assert p.splitlines()[0] == "已有指标：白细胞计数、有核红细胞"
    assert p.splitlines()[-1] == "1 | Absolute NRBC | - | 未注明 | -"


def test_translated_name_with_other_unit_becomes_new_item():
    """译名查到了已有指标（自建的“有核红细胞”，单位 #/100 WBC），但这一行单位不同 → 不套用，当新指标。"""
    ctx = VerifyContext(index={("有核红细胞", ""): "CUSTOM_1"},
                        items={**CTX.items, "CUSTOM_1": ItemInfo("CUSTOM_1", "有核红细胞", "#/100 WBC")})
    base = {"raw_name": "Absolute NRBC", "raw_value": "0.01", "sample_type": "blood", "issues": [],
            "llm_match": {"name": "Absolute NRBC", "context": "", "code": None, "name_cn": "有核红细胞"}}
    other = verify_item({**base, "unit_raw": "10^9/L"}, None, ctx)
    assert other["item_code"] is None and other["match_source"] == "llm_new"
    same = verify_item({**base, "unit_raw": "#/100 WBC"}, None, ctx)
    assert same["item_code"] == "CUSTOM_1" and same["match_source"] == "llm"


def test_model_pick_with_other_unit_is_not_used():
    """第一问模型直接选了已有指标，但这一行单位不是它的单位 → 不套用（有译名就当新指标）。"""
    ctx = VerifyContext(index={}, items={**CTX.items, "CUSTOM_1": ItemInfo("CUSTOM_1", "有核红细胞", "#/100 WBC")})
    base = {"raw_name": "Auto Nucleated Red Cell Count", "raw_value": "0.0", "unit_raw": "%", "sample_type": "blood",
            "issues": []}
    picked = {"name": base["raw_name"], "context": "", "code": "CUSTOM_1"}
    v = verify_item({**base, "llm_match": {**picked, "name_cn": None}}, None, ctx)
    assert v["item_code"] is None and v["match_source"] is None
    v = verify_item({**base, "llm_match": {**picked, "name_cn": "有核红细胞计数（仪器法）"}}, None, ctx)
    assert v["item_code"] is None and v["match_source"] == "llm_new"
    assert nm.pending([base])[0].unit == "%"


def test_free_and_total_are_different_tests():
    assert nm.qualifier_conflict("Free Estradiol", ["雌二醇", "E2", "Total Estradiol"])
    assert not nm.qualifier_conflict("Total Estradiol", ["雌二醇", "E2", "Total Estradiol"])
    assert not nm.qualifier_conflict("T4, Free", ["游离甲状腺素", "FT4"])
    assert nm.qualifier_conflict("Thyroxine, Total", ["游离甲状腺素", "FT4"])
    assert not nm.qualifier_conflict("PSA, Free/Total Ratio", ["游离PSA/总PSA比值"])  # 比值两边都有“游离”


def test_model_pick_free_for_total_item_is_not_used():
    """模型把 Free Estradiol 选成了雌二醇 E2（2026-11-21 真实情况）→ 不套用，有译名就当新指标。"""
    ctx = VerifyContext(index={("totalestradiol", ""): "E2", ("雌二醇", ""): "E2"},
                        items={"E2": ItemInfo("E2", "雌二醇", "pg/mL")})
    base = {"raw_name": "Free Estradiol", "raw_value": "1.26", "unit_raw": "pg/mL", "sample_type": "blood",
            "issues": []}
    picked = {"name": base["raw_name"], "context": "", "code": "E2"}
    v = verify_item({**base, "llm_match": {**picked, "name_cn": "游离雌二醇"}}, None, ctx)
    assert v["item_code"] is None and v["match_source"] == "llm_new"
    # 译名正好是“雌二醇”也不行
    v = verify_item({**base, "llm_match": {**picked, "code": None, "name_cn": "雌二醇"}}, None, ctx)
    assert v["item_code"] is None


def _dup_items():
    return [{"raw_name": "Free Estradiol", "raw_value": "1.26", "unit": "pg/mL", "ref_text": "卵泡期：0.43-5.03",
             "item_code": "E2", "item_name": "雌二醇", "match_source": "llm",
             "llm_match": {"name": "Free Estradiol", "context": "", "code": "E2", "name_cn": "雌二醇"}},
            {"raw_name": "Total Estradiol", "raw_value": "80", "unit": "pg/mL", "ref_text": "卵泡期：39-375",
             "item_code": "E2", "item_name": "雌二醇", "match_source": "alias"},
            {"raw_name": "TSH", "raw_value": "1.2", "item_code": "TSH", "item_name": "促甲状腺激素",
             "match_source": "alias"}]


def test_split_asks_only_groups_with_model_rows():
    items = _dup_items()
    assert nm.split_groups(items) == [[0, 1]]
    prompt = nm.split_prompt(items, [0, 1], "雌二醇")
    assert "Free Estradiol | 1.26 | pg/mL | 卵泡期：0.43-5.03 | 待判断" in prompt
    assert "Total Estradiol | 80 | pg/mL | 卵泡期：39-375 | 已确定" in prompt
    items[0]["match_source"] = "alias"  # 都是按指标库写法对上的：不问
    assert nm.split_groups(items) == []


def test_parse_and_apply_split():
    items = _dup_items()
    data = {"rows": [{"no": 1, "is_this_item": False, "name_cn": "游离雌二醇"},
                     {"no": 2, "is_this_item": False, "name_cn": "总雌二醇"}]}  # 第 2 行不是“待判断”，不收
    ans = nm.parse_split(data, items, [0, 1], "雌二醇")
    assert ans == {0: "游离雌二醇"}
    out = nm.apply_split(items, ans)
    assert out[0]["llm_match"] == {"name": "Free Estradiol", "context": "", "code": None, "name_cn": "游离雌二醇",
                                   "split": True, "not_code": "E2"}
    assert nm.split_groups(out) == []  # 问过了，不再问
    # 说“不是”却给了和目标相同的名称 → 当作没回答；说“就是” → 记下不再问
    assert nm.parse_split({"rows": [{"no": 1, "is_this_item": False, "name_cn": "雌二醇"}]}, items, [0, 1], "雌二醇") == {}
    same = nm.parse_split({"rows": [{"no": 1, "is_this_item": True, "name_cn": ""}]}, items, [0, 1], "雌二醇")
    assert same == {0: None} and nm.apply_split(items, same)[0]["llm_match"]["split"] is False


def test_split_name_never_falls_back_to_rejected_item():
    """模型说“Estradiol, Ultrasensitive”不是雌二醇、叫“雌二醇（超敏）”：去掉括号查到 E2 也不用。"""
    ctx = VerifyContext(index={("雌二醇", ""): "E2"}, items={"E2": ItemInfo("E2", "雌二醇", "pg/mL")})
    it = {"raw_name": "Estradiol, Ultrasensitive", "raw_value": "82", "unit_raw": "pg/mL", "sample_type": "blood",
          "issues": [], "llm_match": {"name": "Estradiol, Ultrasensitive", "context": "", "code": None,
                                      "name_cn": "雌二醇（超敏）", "split": True, "not_code": "E2"}}
    v = verify_item(it, None, ctx)
    assert v["item_code"] is None and v["match_source"] == "llm_new"


def test_answer_count_fixed_and_report_items_in_translation():
    """只问一两个名称时模型常回空列表：数组限定正好 n 条；翻译时附上单位和同一份检查单的其他项目。"""
    sch = nm.counted(nm.TRANSLATE_SCHEMA, 2)["properties"]["names"]
    assert sch["minItems"] == sch["maxItems"] == 2 and "minItems" not in nm.TRANSLATE_SCHEMA["properties"]["names"]
    assert nm.schema(["WBC"], 1)["properties"]["matches"]["maxItems"] == 1
    items = [{"raw_name": "Iron", "item_name": "血清铁"}, {"raw_name": "Uibc"}, {"raw_name": "TIBC", "item_name": "总铁结合力"},
             {"raw_name": "Iron", "item_name": "血清铁"}]
    others = nm.report_items(items, {1})
    assert others == ["血清铁", "总铁结合力"]
    p = nm.translate_prompt([nm.Query(1, "Uibc", "", "", "mcg/dL")], None, others)
    assert p.splitlines()[0] == "同一份化验单上的其他项目（帮助判断是什么检验）：血清铁、总铁结合力"
    assert p.splitlines()[-1] == "1 | Uibc | - | 未注明 | mcg/dL"
