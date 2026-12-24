"""第 8 步确认页的纯函数。"""
from datetime import date

from app.services import review as rv
from app.services.verify import ItemInfo, VerifyContext, verify_draft

CTX = VerifyContext(
    index={("葡萄糖", ""): "GLU", ("血糖", ""): "GLU", ("丙氨酸氨基转移酶", ""): "ALT", ("谷丙转氨酶", ""): "ALT",
           ("天门冬氨酸氨基转移酶", ""): "AST", ("血红蛋白", ""): "HGB", ("红细胞压积", ""): "HCT", ("红细胞计数", ""): "RBC"},
    items={"GLU": ItemInfo("GLU", "葡萄糖", "mmol/L"), "ALT": ItemInfo("ALT", "丙氨酸氨基转移酶", "U/L"),
           "AST": ItemInfo("AST", "天门冬氨酸氨基转移酶", "U/L"), "HGB": ItemInfo("HGB", "血红蛋白", "g/L"),
           "HCT": ItemInfo("HCT", "红细胞压积", "%"), "RBC": ItemInfo("RBC", "红细胞计数", "10^12/L")},
    conversions=[])
NAMES = {c: i.name_cn for c, i in CTX.items.items()}


def item(**kw):
    base = {"id": 1, "image_id": 7, "page_no": 1, "row": 3, "raw_name": "葡萄糖", "raw_code": None, "raw_value": "5.2",
            "unit_raw": "mmol/L", "ref_text": "3.9-6.1", "ref_low": 3.9, "ref_high": 6.1, "flag_raw": None,
            "sample_type": "blood", "result_type": "numeric", "value_num": 5.2, "comparator": None, "value_text": None,
            "line_ids": [11, 12], "bbox": [0, 0, 10, 10], "issues": []}
    return {**base, **kw}


def draft(*items, **kw):
    return {"version": 1, "meta": {"sampled_at": "2026-01-19T00:00:00", "patient_name": "张三", "patient_sex": "male"},
            "items": list(items), **kw}


# —— 报告信息、成员 ——
def test_effective_meta_user_overrides():
    d = draft(review={"meta": {"sampled_at": "2026-01-18T00:00:00", "hospital_name": "某医院"}})
    d["meta"]["sampled_at_issue"] = {"code": "time_from_report", "level": "yellow", "message": "x"}
    m = rv.effective_meta(d)
    assert m["sampled_at"] == "2026-01-18T00:00:00" and m["sampled_at_issue"] is None and m["hospital_name"] == "某医院"
    assert rv.effective_meta(draft())["sampled_at"] == "2026-01-19T00:00:00"
    assert rv.parse_sampled_input("2026-01-19") == "2026-01-19T00:00:00"  # 只要日期
    old = draft(); old["meta"]["sampled_at"] = "2026-01-19T08:49:17"      # 之前识别的草稿带着时间
    assert rv.effective_meta(old)["sampled_at"] == "2026-01-19T00:00:00"
    assert rv.parse_sampled_input("bad") is None and rv.parse_sampled_input("") is None


def test_match_member_unique_name_and_sex():
    ms = [rv.MemberInfo(1, "张三", "male"), rv.MemberInfo(2, "李四", "female")]
    assert rv.match_member({"patient_name": "张 三", "patient_sex": "male"}, ms) == 1
    assert rv.match_member({"patient_name": "张三", "patient_sex": "female"}, ms) is None  # 性别不符
    assert rv.match_member({"patient_name": "张三", "patient_sex": None}, ms) == 1
    assert rv.match_member({"patient_name": None}, ms) is None
    assert rv.match_member({"patient_name": "王五"}, ms) is None


# —— 名称推荐 ——
def test_suggest_items():
    s = rv.suggest_items("谷丙转氨", CTX.index, NAMES)
    assert s[0][0] == "ALT" and len({c for c, _, _ in s}) == len(s) <= 3
    assert rv.suggest_items("红细胞比积测定", CTX.index, NAMES)[0][0] == "HCT"  # 不被“红细胞”前缀带到红细胞计数
    assert rv.suggest_items("★葡萄糖（己糖激酶法）", CTX.index, NAMES)[0][0] == "GLU"
    assert rv.suggest_items("", CTX.index, NAMES) == []


# —— 修改 ——
def test_apply_edit_rebuilds_and_keeps_original():
    it = item(issues=[{"code": "not_located", "level": "red", "message": "x"}], llm_raw={"unit_raw": "mmo1/L"})
    e = rv.ItemEdit(item_code="", raw_name="葡萄糖", raw_value="6.8↑", unit="mmol/L", ref_text="3.9-6.1", sample_type="blood")
    out = rv.apply_edit(it, e)
    assert out["edited"] and out["original"]["raw_value"] == "5.2" and "llm_raw" not in out
    assert (out["value_num"], out["flag_raw"], out["issues"]) == (6.8, "↑", [])
    assert out["line_ids"] == [11, 12]  # 原图位置保留
    again = rv.apply_edit(out, rv.ItemEdit(raw_name="葡萄糖", raw_value="7.0", sample_type="blood"))
    assert again["original"]["raw_value"] == "5.2"  # 只记第一次修改前的值


def test_edited_item_not_rechecked_against_image_row():
    from app.services.ocr_layout import Row
    rows = {7: [Row(1, (1,), ("x",)), Row(1, (2,), ("y",)), Row(1, (11, 12), ("葡萄糖", "5.2"))]}
    e = rv.ItemEdit(raw_name="葡萄糖", raw_value="6.0", unit="mmol/L", ref_text="3.9-6.1", sample_type="blood")
    out = verify_draft(draft(rv.apply_edit(item(), e)), rows, CTX)
    codes = [i["code"] for i in out["items"][0]["issues"]]
    assert "field_not_in_row" not in codes and out["items"][0]["item_code"] == "GLU"


def test_user_item_code_and_new_item():
    e = rv.ItemEdit(item_code="HCT", raw_name="红细胞比积测定", raw_value="44", unit="%", sample_type="blood")
    out = verify_draft(draft(rv.apply_edit(item(raw_name="红细胞比积测定"), e)), {}, CTX)["items"][0]
    assert out["item_code"] == "HCT" and not [i for i in out["issues"] if i["code"] == "unmatched"]
    e = rv.ItemEdit(item_code=rv.NEW_ITEM, new_name="胃蛋白酶原I", new_unit="ng/mL", raw_name="胃蛋白酶原I(PGI)",
                    raw_value="103.16", sample_type="blood")
    out = verify_draft(draft(rv.apply_edit(item(), e)), {}, CTX)["items"][0]
    assert out["item_code"] is None and out["item_name"] == "胃蛋白酶原I" and out["new_item"]["unit"] == "ng/mL"
    assert not [i for i in out["issues"] if i["code"] == "unmatched"]


def test_choose_reference_segment():
    ldl = "冠心病：<1.8，健康人：<3.4"
    base = dict(raw_name="低密度脂蛋白", raw_value="2.5", unit="mmol/L", ref_text=ldl, sample_type="blood")
    assert rv.apply_edit(item(), rv.ItemEdit(**base))["ref_high"] == 3.4                    # 默认健康人
    out = rv.apply_edit(item(), rv.ItemEdit(**base, ref_option="0"))
    assert out["ref_high"] == 1.8 and [o["default"] for o in out["ref_options"]] == [True, False] and out["issues"] == []
    out = rv.apply_edit(item(), rv.ItemEdit(**base, ref_option="none"))
    assert out["ref_high"] is None and out["issues"] == []
    assert rv.form_of(out).ref_option == ""


def test_validate_edit():
    codes = set(CTX.items)
    assert rv.validate_edit(rv.ItemEdit(raw_name="", raw_value=""), codes) == {"raw_name": "请填写项目名称", "raw_value": "请填写结果"}
    assert rv.validate_edit(rv.ItemEdit(item_code="GLU", raw_value="5"), codes) == {}  # 选了标准项目可以不填原文名称
    assert "new_name" in rv.validate_edit(rv.ItemEdit(item_code=rv.NEW_ITEM, raw_name="x", raw_value="1"), codes)
    assert "item_code" in rv.validate_edit(rv.ItemEdit(item_code="NOPE", raw_name="x", raw_value="1"), codes)


def test_new_remove_check():
    d = draft(item(id=1), item(id=2))
    added = rv.new_item(rv.ItemEdit(item_code="GLU", raw_value="5.0", sample_type="blood"), d["items"], names=NAMES)
    assert added["id"] == 3 and added["added"] and added["image_id"] is None and added["raw_name"] == "葡萄糖"
    assert "original" not in added
    d2 = rv.remove_item(d, 1)
    assert [it["id"] for it in d2["items"]] == [2] and d2["removed"][0]["id"] == 1 and len(d["items"]) == 2
    assert rv.set_checked(d, 2, True)["items"][1]["checked"] is True


# —— 能否确认 ——
def test_blocking_reasons():
    red = item(id=1, status="red", item_code="GLU")
    unmatched = item(id=2, status="yellow", item_code=None)
    d = draft(red, unmatched)
    # 2026-11-22 起只拦采样日期和家庭成员：红色、没对应指标、没有项目都不拦
    assert rv.blocking_reasons(d, None) == ["请选择家庭成员"]
    assert rv.blocking_reasons(d, 5) == []
    assert rv.blocking_reasons(draft(), 5) == []
    ok = draft(item(id=1, status="red", item_code="GLU", checked=True), item(id=2, status="yellow", item_code="GLU"))
    assert rv.blocking_reasons(ok, 5) == []  # 黄色不拦着；红色点了已核对
    no_time = draft(item(item_code="GLU", status="ok"))
    no_time["meta"]["sampled_at"] = None
    assert rv.blocking_reasons(no_time, 5) == ["请填写采样日期"]
    no_time["review"] = {"meta": {"sampled_at": "2026-01-19T08:00:00"}}
    assert rv.blocking_reasons(no_time, 5) == []


def test_needs_review_red_first_and_hides_checked():
    items = [item(id=1, status="yellow"), item(id=2, status="ok"), item(id=3, status="red"),
             item(id=4, status="red", checked=True)]
    assert [it["id"] for it in rv.needs_review(items)] == [3, 1]


# —— 核对页“修改”框：修改为 ——
KNOWN = {"GLU", "GLU_2H", "ALT"}


def test_edit_from_form_keeps_current_item_when_target_empty():
    it = item(id=1, raw_name="血糖", item_code="GLU")
    e = rv.edit_from_form(it, "", "", "5.6", "mmol/L", "3.9-6.1", "", "blood", KNOWN)
    assert (e.item_code, e.new_name, e.raw_name, e.raw_value) == ("GLU", "", "血糖", "5.6")


def test_edit_from_form_dictionary_pick_and_new_item():
    it = item(id=1, raw_name="血糖", item_code="GLU")
    picked = rv.edit_from_form(it, "餐后2小时血糖", "GLU_2H", "7.1", "mmol/L", "<7.8", "", "blood", KNOWN)
    assert (picked.item_code, picked.new_name, picked.raw_name) == ("GLU_2H", "", "血糖")
    new = rv.edit_from_form(it, "糖耐量", "", "7.1", "mmol/L", "", "", "blood", KNOWN)
    assert (new.item_code, new.new_name, new.new_unit, new.raw_name) == (rv.NEW_ITEM, "糖耐量", "mmol/L", "血糖")
    bogus = rv.edit_from_form(it, "葡萄糖", "NOPE", "7.1", "", "", "", "blood", KNOWN)
    assert bogus.item_code == rv.NEW_ITEM  # 代码不认识 → 按名称新建，不会挂到不存在的项目上


def test_edit_from_form_added_item_uses_target_as_name():
    added = {"id": 0, "raw_name": "", "added": True}
    e = rv.edit_from_form(added, "丙氨酸氨基转移酶", "ALT", "30", "U/L", "9-50", "", "blood", KNOWN)
    assert (e.item_code, e.raw_name) == ("ALT", "丙氨酸氨基转移酶")
    assert rv.validate_edit(rv.edit_from_form(added, "", "", "30", "", "", "", "blood", KNOWN), KNOWN)["raw_name"]


def test_saving_an_edit_marks_item_checked():
    it = item(id=1, status="red", item_code="GLU")
    out = rv.apply_edit(it, rv.edit_from_form(it, "", "", "5.6", "mmol/L", "3.9-6.1", "", "blood", KNOWN))
    assert out["checked"] is True and out["edited"] is True


# —— 患者姓名：报告上的姓名优先，没有就提示新建 ——
MS = [rv.MemberInfo(1, "张三", "male"), rv.MemberInfo(2, "李四", "female")]


def test_pick_member_prefers_report_name_over_upload_choice():
    p = rv.pick_member({"patient_name": "张三", "patient_sex": "male"}, MS, 2, fixed=False)
    assert p == rv.MemberPick(1)
    assert rv.pick_member({"patient_name": "张三", "patient_sex": "male"}, MS, 2, fixed=True) == rv.MemberPick(2)
    assert rv.pick_member({}, MS, 2, fixed=False) == rv.MemberPick(2)  # 没识别出姓名 → 上传时选的人


def test_pick_member_offers_new_member_when_name_unknown():
    p = rv.pick_member({"patient_name": "王五", "patient_sex": "male"}, MS, 2, fixed=False)
    assert p == rv.MemberPick(2, "王五", "male")
    other_sex = rv.pick_member({"patient_name": "张三", "patient_sex": "female"}, MS, None, fixed=False)
    assert other_sex == rv.MemberPick(None, "张三", "female")
    twins = [rv.MemberInfo(1, "张三", "male"), rv.MemberInfo(3, "张三", "female")]
    assert rv.pick_member({"patient_name": "张三"}, twins, None, fixed=False) == rv.MemberPick(None)  # 不唯一：让用户选


# —— 手动创建新单位 ——
def _ok(code, unit):
    return unit in {"mmol/L", "mg/dL"}


def test_new_unit_not_convertible_becomes_separate_item():
    it = item(id=1, raw_name="血糖", item_code="GLU")
    e = rv.edit_from_form(it, "", "", "90", "mg/L", "70-110", "", "blood", KNOWN, new_unit_name="葡萄糖",
                          unit_ok=_ok, names={"GLU": "葡萄糖"})
    assert (e.item_code, e.new_name, e.new_unit) == (rv.NEW_ITEM, "葡萄糖（mg/L）", "mg/L")
    other = rv.edit_from_form(it, "", "", "90", "mg/L", "", "", "blood", KNOWN, new_unit_name="血糖(干化学)",
                              unit_ok=_ok, names={"GLU": "葡萄糖"})
    assert other.new_name == "血糖(干化学)"


def test_new_unit_that_converts_keeps_the_dictionary_item():
    it = item(id=1, raw_name="血糖", item_code="GLU")
    e = rv.edit_from_form(it, "", "", "99", "mg/dL", "", "", "blood", KNOWN, new_unit_name="葡萄糖",
                          unit_ok=_ok, names={"GLU": "葡萄糖"})
    assert (e.item_code, e.new_name) == ("GLU", "")


def test_unit_choices_order_and_fallback():
    assert rv.unit_choices("mmo1/L", ["mmol/L"], ["mmol/L", "mg/dL"], ["g/L"]) == ["mmo1/L", "mmol/L", "mg/dL"]
    assert rv.unit_choices("", [], [], ["g/L", "U/L"]) == ["g/L", "U/L"]


# —— 带英文的新项目名称：先在字典里找 ——
def test_english_hits_only_for_unpicked_english_names():
    calls = []

    def fake_search(catalog, q, limit):
        calls.append(q)
        return [{"code": "ALT", "name": "丙氨酸氨基转移酶"}]

    assert rv.english_hits("ALT", "", False, [], fake_search) == [{"code": "ALT", "name": "丙氨酸氨基转移酶"}]
    assert rv.english_hits("谷丙转氨酶", "", False, [], fake_search) == []
    assert rv.english_hits("ALT", "ALT", False, [], fake_search) == []   # 已选字典项目
    assert rv.english_hits("ALT", "", True, [], fake_search) == []       # 已确认新建
    assert calls == ["ALT"]


# —— 确认时自动新建家庭成员 ——
def test_new_member_spec_uses_printed_name_and_sex():
    assert rv.new_member_spec({"patient_name": " 王 小明", "patient_sex": "male"}, "") == ("王小明", "male", "")
    assert rv.new_member_spec({"patient_name": "王小明"}, "female") == ("王小明", "female", "")
    name, sex, err = rv.new_member_spec({"patient_name": "王小明"}, "")
    assert name is None and "性别" in err
    assert rv.new_member_spec({}, "male")[2]
    assert rv.new_member_spec({"patient_name": "王小明", "patient_sex": "male"}, "female")[1] == "female"  # 页面上改选的优先


def test_undo_edit_restores_recognized_item():
    from app.services import review as rv
    item = {"id": 3, "raw_name": "总胆固醇", "raw_value": "4.2", "unit_raw": "mmol/L", "ref_text": "<5.2",
            "item_code": "TC", "item_name": "总胆固醇", "llm_raw": {"unit_raw": "mmol/L"}, "issues": []}
    e = rv.ItemEdit(item_code="TC", raw_name="总胆固醇", raw_value="5.9", unit="mmol/L", ref_text="<5.2")
    once = rv.apply_edit(item, e)
    twice = rv.apply_edit(once, rv.ItemEdit(item_code="TC", raw_name="总胆固醇", raw_value="6.1", unit="mmol/L"))
    assert rv.can_undo(twice) and twice["original_item"] == item
    out = rv.undo_edit({"items": [twice]}, 3)
    assert out["items"][0] == item and not rv.can_undo(out["items"][0])
    added = rv.apply_edit({"id": 4, "added": True}, e)
    assert not rv.can_undo(added)
    assert rv.undo_edit({"items": [added]}, 4)["items"][0] == added


def test_undo_edit_of_older_draft_without_snapshot():
    from app.services import review as rv
    item = {"id": 5, "raw_name": "总胆固醇", "raw_value": "6.6", "unit_raw": "jj", "ref_text": "1-9", "edited": True,
            "checked": True, "user_item_code": "CUSTOM_1", "item_code": "CUSTOM_1", "base_code": "TC", "base_name": "总胆固醇",
            "original": {"raw_name": "总胆固醇", "raw_value": "4.2", "unit_raw": "mmol/L", "ref_text": "<5.2",
                         "sample_type": "blood", "item_code": "TC"}}
    assert rv.can_undo(item)
    out = rv.undo_edit({"items": [item]}, 5)["items"][0]
    assert (out["raw_value"], out["unit_raw"], out["ref_text"], out["item_code"]) == ("4.2", "mmol/L", "<5.2", "TC")
    assert out["ref_high"] == 5.2 and not out.get("edited") and not out.get("base_code") and not rv.can_undo(out)


def test_focus_reason_only_risky_matches_or_low_confidence():
    from app.services import review as rv
    base = {"item_code": "HCT", "item_name": "红细胞压积", "raw_name": "红细胞压积", "issues": [], "match_source": "alias"}
    assert rv.focus_reason(base) == ""
    assert rv.focus_reason({**base, "raw_name": "红细胞比积"}) == ""                  # 字典别名自动匹配：不高亮
    assert rv.focus_reason({**base, "raw_name": "HCT"}) == ""                         # 缩写也不高亮
    assert rv.focus_reason({**base, "raw_name": "红细胞比积", "match_source": None}) == ""  # 旧草稿（重新核对后才有来源）
    msg = rv.focus_reason({**base, "raw_name": "★红细胞比积", "match_source": "user_alias"})
    assert "“红细胞比积”" in msg and "以前核对时" in msg and msg.endswith("请重点核对")
    msg = rv.focus_reason({**base, "raw_name": "红细胞压", "match_source": "code_truncated"})
    assert "不完整" in msg and "缩写" in msg
    assert "把握较低" in rv.focus_reason({**base, "value_confidence": 0.62})
    assert "把握较低" in rv.focus_reason({**base, "issues": [{"code": "low_confidence", "level": "yellow"}]})
    assert rv.focus_reason({**base, "match_source": "user_alias", "raw_name": "比积", "checked": True}) == ""
    assert rv.focus_reason({"raw_name": "某项目", "issues": []}) == ""        # 未匹配的另有黄色提示


def test_row_reasons_short_text_and_unit_spelling_fix():
    from app.services import review as rv
    base = {"item_code": "UREA", "item_name": "尿素", "raw_name": "尿素", "match_source": "alias", "status": "yellow"}
    spelling = {"code": "unit_corrected", "level": "yellow", "message": "单位已修正：mmo1/L → mmol/L，请核对"}
    assert rv.row_reasons({**base, "issues": [spelling]}) == []                   # 只修了写法：不高亮
    guessed = {**spelling, "by_magnitude": True}
    assert [r["short"] for r in rv.row_reasons({**base, "issues": [guessed]})] == ["单位是推断的"]
    rows = rv.row_reasons({**base, "match_source": "code_truncated", "raw_name": "尿",
                           "issues": [{"code": "ref_rows_unverified", "level": "yellow", "message": "跨行"}],
                           "value_confidence": 0.5})
    assert [r["short"] for r in rows] == ["名称不全", "范围对不上", "识别不清"] and all(r["full"] for r in rows)
    assert rv.row_reasons({**base, "issues": [guessed], "checked": True}) == []
    assert set(rv.SHORT_REASONS) >= {c for c in __import__("app.services.bench", fromlist=["x"]).REASON_LABELS}


def test_restore_removed_puts_item_back_in_place():
    from app.services.review import remove_item, restore_removed
    d = {"items": [{"id": 1}, {"id": 2}, {"id": 3}]}
    d = remove_item(remove_item(d, 2), 3)
    assert [it["id"] for it in d["items"]] == [1]
    d, rid = restore_removed(d)
    assert rid == 3 and [it["id"] for it in d["items"]] == [1, 3]
    d, rid = restore_removed(d)
    assert rid == 2 and [it["id"] for it in d["items"]] == [1, 2, 3]
    assert all("removed_index" not in it for it in d["items"]) and d["removed"] == []
    d2, rid = restore_removed(d)
    assert rid is None and d2 == d


def test_auto_new_items_even_when_close():
    """2026-11-21 起：确认提交时没有对应指标的都直接新建，和已有指标很接近的也不拦（黄色不拦）。"""
    far = item(id=1, raw_name="★某罕见指标", item_code=None)
    close = item(id=2, raw_name="间按胆红系", item_code=None)
    known = item(id=3, item_code="GLU")
    nameless = item(id=4, raw_name="", item_code=None)
    scores = {"某罕见指标": [("X", "x", 60)], "间按胆红系": [("IBIL", "间接胆红素", 90)]}
    out, ask = rv.auto_new_items(draft(far, close, known, nameless), lambda n: scores.get(n, []))
    a, b, c, d = out["items"]
    assert a["new_item"] == {"name": "某罕见指标", "unit": a.get("unit") or a.get("unit_raw"), "base": None} and a["auto_new"]
    assert b["new_item"]["name"] == "间按胆红系" and b["auto_new"]
    assert not c.get("new_item")
    assert [it["id"] for it in ask] == [4] and rv.unmatched_items(out["items"]) == [d]


def test_saving_unmatched_without_target_makes_new_item():
    it = item(id=1, raw_name="★某罕见指标", item_code=None, raw_value="3.2")
    e = rv.edit_from_form(it, "", "", "3.2", "", "", "", "blood", {"GLU"})
    assert e.item_code == rv.NEW_ITEM and e.new_name == "某罕见指标"
    matched = item(id=2, raw_name="葡萄糖", item_code="GLU", raw_value="5.1")
    assert rv.edit_from_form(matched, "", "", "5.1", "", "", "", "blood", {"GLU"}).item_code == "GLU"


def test_category_only_kept_for_new_items():
    it = item(id=1, raw_name="血糖", item_code="GLU")
    picked = rv.edit_from_form(it, "餐后2小时血糖", "GLU_2H", "7.1", "mmol/L", "", "", "blood", KNOWN, category="lipid")
    assert picked.category == ""   # 已有指标用它自己的类别
    new = rv.edit_from_form(it, "糖耐量", "", "7.1", "mmol/L", "", "", "blood", KNOWN, category="glucose")
    assert new.category == "glucose"
    out = rv.apply_edit(it, new)
    assert out["new_item"]["category"] == "glucose"
    assert rv.form_of(out).category == "glucose"
    auto = rv.apply_edit(it, rv.edit_from_form(it, "糖耐量", "", "7.1", "", "", "", "blood", KNOWN))
    assert auto["new_item"]["category"] is None


def test_saving_ai_named_item_uses_chinese_name():
    it = item(id=1, raw_name="Nucleated RBC", item_code=None, match_source="llm_new",
              llm_match={"name": "Nucleated RBC", "context": "", "code": None, "name_cn": "有核红细胞"})
    e = rv.edit_from_form(it, "", "", "0", "", "", "", "blood", KNOWN)
    assert (e.item_code, e.new_name, e.raw_name) == (rv.NEW_ITEM, "有核红细胞", "Nucleated RBC")
