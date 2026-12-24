"""services/bench.py：用核对页的修改记录统计识别准确率。"""
import copy

from app.services import bench as b
from app.services.review import ItemEdit, apply_edit, new_item, remove_item


def _item(i, name="丙氨酸氨基转移酶", code="ALT", value="36.09", num=36.09, unit="U/L", ref="9-50",
          lo=9.0, hi=50.0, issues=(), direction="none"):
    return {"id": i, "page_no": 1, "raw_name": name, "item_code": code, "item_name": name, "raw_value": value,
            "result_type": "numeric", "value_num": num, "comparator": None, "value_text": None,
            "unit_raw": unit, "unit": unit, "ref_text": ref, "ref_low": lo, "ref_high": hi,
            "issues": list(issues), "abnormal": {"is_abnormal": direction != "none", "direction": direction}}


def _draft(items, **meta):
    return {"items": items, "meta": {"sampled_at": "2026-10-09T00:00:00", "hospital_name": "某某医院", **meta},
            "review": {"reviewed_at": "2026-11-17T00:00:00+00:00"}}


def _edited(item, **changes):
    """模拟核对页“修改”：apply_edit 记下修改前的快照；verify 之后的字段这里直接写上。"""
    e = ItemEdit(item_code=item["item_code"], raw_name=item["raw_name"], raw_value=item["raw_value"],
                 unit=item["unit"], ref_text=item["ref_text"])
    for k, v in changes.items():
        setattr(e, k, v)
    out = apply_edit(item, e)
    out["unit"] = out["unit_raw"]
    out["item_name"] = item["item_name"]
    out["item_code"] = out["user_item_code"] or item["item_code"]
    return out


def test_unedited_items_are_correct():
    sc = b.score_report(_draft([_item(1), _item(2, "白细胞计数", "WBC", "6.1", 6.1, "10^9/L", "3.5-9.5", 3.5, 9.5)]))
    assert [s.kind for s in sc.items] == ["ok", "ok"]
    assert sc.date_ok and sc.hospital_ok
    t = b.totals([sc]).summary()
    assert t["all_ok_rate"] == "100.0%" and t["false_alarm"] == "0.0%"


def test_edit_without_change_is_not_an_error():
    it = _item(1)
    sc = b.score_report(_draft([_edited(it)]))
    assert sc.items[0].kind == "ok"


def test_numbers_compare_by_value():
    it = _item(1)
    sc = b.score_report(_draft([_edited(it, raw_value="36.090")]))
    assert sc.items[0].kind == "ok"


def test_wrong_value_and_unit_found():
    it = _item(1, value="3.609", num=3.609, unit="mmo1/L", issues=[{"code": "unit_corrected", "level": "yellow",
                                                                           "by_magnitude": True}])
    sc = b.score_report(_draft([_edited(it, raw_value="36.09", unit="U/L")]))
    s = sc.items[0]
    assert s.kind == "wrong" and s.wrong == ["result", "unit"]
    assert s.pred["result"] == "3.609" and s.truth["result"] == "36.09"
    assert s.flagged and s.reasons == ["unit_guessed"]
    t = b.totals([sc]).summary()
    assert t["flag_recall"] == "100.0%" and t["all_ok_rate"] == "0.0%"


def test_unflagged_error_counted():
    sc = b.score_report(_draft([_edited(_item(1), ref_text="9-40")]))
    s = sc.items[0]
    assert s.wrong == ["ref"] and not s.flagged
    assert b.totals([sc]).summary()["problem_unflagged"] == 1


def test_removed_and_added_items():
    d = _draft([_item(1), _item(2, "审核时间", None, "08:49", None, None, None, None, None)])
    d = remove_item(d, 2)
    d["items"].append(new_item(ItemEdit(item_code="WBC", raw_name="白细胞计数", raw_value="6.1"), d["items"]))
    sc = b.score_report(d)
    kinds = sorted(s.kind for s in sc.items)
    assert kinds == ["extra", "missed", "ok"]
    t = b.totals([sc]).summary()
    assert t["expected"] == 2 and t["missed"] == 1 and t["extra"] == 1 and t["recall"] == "50.0%"


def test_false_alarm_reasons():
    ok = {**_item(1, name="ALT", issues=[{"code": "unit_corrected", "level": "yellow"}]), "item_name": "丙氨酸氨基转移酶",
          "match_source": "user_alias"}
    sc = b.score_report(_draft([ok]))
    s = sc.items[0]
    assert s.kind == "ok" and set(s.reasons) == {"user_alias"}            # 只修了单位写法：不算提示
    auto = {**ok, "match_source": "alias"}                                  # 字典别名自动匹配：不算提示
    assert not b.score_report(_draft([auto])).items[0].flagged
    t = b.totals([sc]).summary()
    assert t["false_alarm"] == "100.0%"
    assert dict(t["ok_reasons"])["按用户以前的选择匹配（重点核对）"] == 1


def test_checked_rows_still_count_as_flagged():
    it = {**_item(1, issues=[{"code": "low_confidence", "level": "yellow"}]), "checked": True}
    assert b.score_report(_draft([it])).items[0].flagged


def test_wrong_item_match():
    it = _item(1, name="维生素C", code="VITD", )
    edited = _edited(it)
    edited.update(user_item_code=None, item_code=None, new_item={"name": "维生素C", "unit": None})
    s = b.score_report(_draft([edited])).items[0]
    assert s.wrong == ["item"]


def test_new_item_unmatched_is_correct():
    it = _item(1, name="某新指标", code=None)
    edited = _edited(it)
    edited.update(new_item={"name": "某新指标", "unit": "U/L"})
    assert b.score_report(_draft([edited])).items[0].kind == "ok"


def test_qualitative_classes():
    neg = {**_item(1), "result_type": "qualitative", "value_num": None, "raw_value": "阴性(-)", "value_text": "阴性(-)",
           "ref_low": None, "ref_high": None, "ref_text": "阴性", "unit": None, "unit_raw": None}
    truth = {**copy.deepcopy(neg), "raw_value": "阴性", "value_text": "阴性", "edited": True,
             "original_item": copy.deepcopy(neg)}
    assert b.score_report(_draft([truth])).items[0].kind == "ok"
    plus2 = {**truth, "raw_value": "++", "value_text": "++", "original_item": {**neg, "raw_value": "+", "value_text": "+"}}
    assert b.score_report(_draft([plus2])).items[0].wrong == ["result"]


def test_meta_corrected():
    d = _draft([_item(1)], sampled_at="2026-01-11T00:00:00")
    d["review"]["meta"] = {"sampled_at": "2026-01-01T00:00:00", "hospital_name": "某某医院"}
    sc = b.score_report(d)
    assert sc.date_ok is False and sc.pred_date == "2026-01-11" and sc.truth_date == "2026-01-01"
    assert sc.hospital_ok
    assert b.totals([sc]).summary()["date"] == "0/1"


def test_abnormal_direction():
    it = _item(1, value="60", num=60.0, direction="high")
    edited = _edited(it, raw_value="6.0")
    edited["abnormal"] = {"is_abnormal": False, "direction": "none"}
    s = b.score_report(_draft([edited])).items[0]
    assert s.abnormal_ok is False


def test_benchable():
    assert b.is_benchable(_draft([]))
    assert not b.is_benchable({**_draft([]), "source": "manual"})
    assert not b.is_benchable({"items": []})
    assert not b.is_benchable(None)


def test_expected_record():
    d = _draft([_edited(_item(1), raw_value="36.90")])
    rec = b.expected_record(d)
    assert rec["sampled_at"] == "2026-10-09"
    assert rec["expected"][0]["result"] == "36.90" and rec["predicted"][0]["result"] == "36.09"
    assert rec["expected"][0]["code"] == "ALT"
