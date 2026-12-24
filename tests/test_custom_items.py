"""用户新建的项目/别名按账户分开；删除确认文字；旧别名表迁移。用内存 SQLite。"""
from sqlalchemy import text
from sqlalchemy.pool import StaticPool
from sqlalchemy.schema import CreateTable
from sqlmodel import Session, SQLModel, create_engine

from app import models  # noqa: F401
from app.db import _migrate_alias_user
from app.models import ItemAlias, User
from app.models import TestItemMaster as ItemMaster
from app.services import custom_items as ci
from app.services import pipeline


def _engine():
    return create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)


def _setup(s: Session):
    a, b = User(username="a", password_hash="x"), User(username="b", password_hash="x")
    s.add_all([a, b])
    s.flush()
    hct = ItemMaster(code="HCT", name_cn="红细胞压积", std_unit="%")
    mine = ItemMaster(code="CUSTOM_1", name_cn="高密度脂蛋白胆固醇（兄弟v）", std_unit="兄弟v",
                          is_custom=True, created_by_user_id=a.id)
    s.add_all([hct, mine])
    s.flush()
    s.add_all([ItemAlias(item_id=hct.id, alias="HCT", alias_norm="hct"),
               ItemAlias(item_id=hct.id, alias="红细胞比积", alias_norm="红细胞比积", source="user", user_id=a.id),
               ItemAlias(item_id=mine.id, alias="兄弟", alias_norm="兄弟", source="user", user_id=a.id)])
    s.commit()
    return a, b


def test_custom_items_and_aliases_are_per_account():
    eng = _engine()
    SQLModel.metadata.create_all(eng)
    with Session(eng) as s:
        a, b = _setup(s)
        ctx_a = pipeline.load_verify_context(s, a.id)
        ctx_b = pipeline.load_verify_context(s, b.id)
        assert "CUSTOM_1" in ctx_a.items and "CUSTOM_1" not in ctx_b.items
        assert ctx_a.index[("红细胞比积", "")] == "HCT" and ("红细胞比积", "") not in ctx_b.index
        assert ctx_b.index[("hct", "")] == "HCT"
        assert pipeline.find_item(s, "CUSTOM_1", a.id) is not None
        assert pipeline.find_item(s, "CUSTOM_1", b.id) is None
        assert pipeline.find_item(s, "CUSTOM_1", None) is None
        # 另一个账户可以把同一写法存成自己的别名
        s.add(ItemAlias(item_id=1, alias="红细胞比积", alias_norm="红细胞比积", source="user", user_id=b.id))
        s.commit()


def test_seed_alias_wins_over_own_alias():
    eng = _engine()
    SQLModel.metadata.create_all(eng)
    with Session(eng) as s:
        a, _ = _setup(s)
        s.add(ItemAlias(item_id=2, alias="HCT", alias_norm="hct", source="user", user_id=a.id))
        s.commit()
        assert pipeline.load_verify_context(s, a.id).index[("hct", "")] == "HCT"


def test_migrate_old_alias_table():
    eng = _engine()
    SQLModel.metadata.create_all(eng)
    with Session(eng) as s:
        _setup(s)
    with eng.begin() as c:  # 退回旧结构：没有 user_id 列
        c.execute(text("DROP TABLE item_aliases"))
        c.execute(text("CREATE TABLE item_aliases (id INTEGER PRIMARY KEY, item_id INTEGER, alias VARCHAR, "
                       "alias_norm VARCHAR, context VARCHAR, hospital_name VARCHAR, source VARCHAR, created_at DATETIME, "
                       "CONSTRAINT uq_alias_context UNIQUE (alias_norm, context))"))
        c.execute(text("CREATE INDEX ix_item_aliases_alias_norm ON item_aliases (alias_norm)"))
        c.execute(text("INSERT INTO item_aliases VALUES (1, 1, 'HCT', 'hct', '', NULL, 'seed', '2026-01-01'),"
                       "(2, 2, '兄弟', '兄弟', '', NULL, 'user', '2026-01-01'),"
                       "(3, 1, '比积', '比积', '', NULL, 'user', '2026-01-01')"))
    _migrate_alias_user(eng)
    _migrate_alias_user(eng)  # 第二次什么都不做
    with eng.connect() as c:
        rows = c.execute(text("SELECT id, user_id FROM item_aliases ORDER BY id")).all()
    assert rows == [(1, None), (2, 1)]  # 找不到账户的用户别名不保留成共用


def test_delete_message():
    assert ci.delete_message("X（兄弟v）", "兄弟v", 0, 0) == "删除单位“兄弟v”会同时删除对应的参考范围。删除后不能恢复，确定删除吗？"
    assert "以及用到它的 3 条化验结果（来自 2 份检查单）" in ci.delete_message("X", "兄弟v", 3, 2)
    assert ci.delete_message("某项目", None, 0, 0).startswith("删除项目“某项目”")


def test_forget_item():
    d = {"items": [{"item_code": "CUSTOM_1", "item_name": "X", "user_item_code": "CUSTOM_1"},
                   {"item_code": "HCT", "item_name": "红细胞压积"}]}
    assert ci.forget_item(d, "CUSTOM_1")
    assert d["items"][0] == {} and d["items"][1]["item_code"] == "HCT"
    assert not ci.forget_item(d, "CUSTOM_1") and not ci.forget_item(None, "X")


def test_migrate_resumes_after_interrupted_run():
    """上次改名后中途出错：旧表 item_aliases_old 还在（带旧索引），新表是空的、没有索引。"""
    eng = _engine()
    SQLModel.metadata.create_all(eng)
    with Session(eng) as s:
        _setup(s)
    with eng.begin() as c:
        c.execute(text("DROP TABLE item_aliases"))
        c.execute(text("CREATE TABLE item_aliases_old (id INTEGER PRIMARY KEY, item_id INTEGER, alias VARCHAR, "
                       "alias_norm VARCHAR, context VARCHAR, hospital_name VARCHAR, source VARCHAR, created_at DATETIME)"))
        c.execute(text("CREATE INDEX ix_item_aliases_alias_norm ON item_aliases_old (alias_norm)"))
        c.execute(text("INSERT INTO item_aliases_old VALUES (1, 1, 'HCT', 'hct', '', NULL, 'seed', '2026-01-01')"))
    with eng.begin() as c:
        c.execute(CreateTable(ItemAlias.__table__))  # 只有表，索引没建成
    _migrate_alias_user(eng)
    with eng.connect() as c:
        assert c.execute(text("SELECT id, user_id FROM item_aliases")).all() == [(1, None)]
        names = {r[0] for r in c.execute(text("SELECT name FROM sqlite_master WHERE type = 'index'")).all()}
        tables = {r[0] for r in c.execute(text("SELECT name FROM sqlite_master WHERE type = 'table'")).all()}
    assert {"ix_item_aliases_alias_norm", "ix_item_aliases_item_id"} <= names and "item_aliases_old" not in tables


def test_forget_item_falls_back_to_base():
    d = {"items": [{"item_code": "CUSTOM_1", "item_name": "X（兄弟v）", "user_item_code": "CUSTOM_1"},
                   {"item_code": "CUSTOM_1"}]}
    assert ci.forget_item(d, "CUSTOM_1", "HDL_C", "高密度脂蛋白胆固醇")
    assert d["items"][0] == {"item_code": "HDL_C", "item_name": "高密度脂蛋白胆固醇", "user_item_code": "HDL_C"}
    assert d["items"][1] == {"item_code": "HDL_C", "item_name": "高密度脂蛋白胆固醇"}


def test_new_unit_records_base_item_and_range():
    from app.services import review as rv
    from app.services import store
    item = {"id": 1, "item_code": "HDL_C", "item_name": "高密度脂蛋白胆固醇", "raw_name": "HDL", "raw_value": "1.5",
            "unit": "mmol/L"}
    e = rv.edit_from_form(item, "", "", "1.5", "兄弟v", "1-2", "", "blood", {"HDL_C"}, "高密度脂蛋白胆固醇",
                          lambda c, u: False, {"HDL_C": "高密度脂蛋白胆固醇"})
    assert e.item_code == rv.NEW_ITEM and e.base_code == "HDL_C" and e.new_name == "高密度脂蛋白胆固醇（兄弟v）"
    out = {**rv.apply_edit(item, e), "item_code": None}  # verify 会按 new_item 清掉原来的字典项目
    assert out["new_item"]["base"] == "HDL_C"
    spec = store.new_item_specs([out])[0]
    assert (spec.base_code, spec.ref_text, spec.std_unit) == ("HDL_C", "1-2", "兄弟v")
    # 直接新建项目（不是从字典项目的单位来的）：没有 base，也不记默认范围
    e2 = rv.edit_from_form(item, "某新项目", "", "1.5", "U", "1-2", "", "blood", {"HDL_C"})
    spec2 = store.new_item_specs([{**rv.apply_edit(item, e2), "item_code": None}])[0]
    assert spec2.base_code is None and spec2.ref_text is None


def test_new_unit_keeps_item_name_and_saves_no_alias():
    from app.services import review as rv
    from app.services import store
    item = {"id": 1, "item_code": "TC", "item_name": "总胆固醇", "raw_name": "总胆固醇", "raw_value": "4.2", "unit": "mmol/L"}
    e = rv.edit_from_form(item, "", "", "4.2", "jj", "1-9", "", "blood", {"TC"}, "总胆固醇",
                          lambda c, u: False, {"TC": "总胆固醇"})
    out = {**rv.apply_edit(item, e, names={"TC": "总胆固醇"}), "item_code": None}
    assert (out["base_code"], out["base_name"]) == ("TC", "总胆固醇")  # 页面上仍显示“总胆固醇”
    assert store.alias_plan([out], {("总胆固醇", ""): "TC"}, {"TC": ""}) == []


def test_draft_codes():
    d = {"items": [{"item_code": "WBC"}, {"item_code": None, "user_item_code": "CUSTOM_9"}, {}]}
    assert ci.draft_codes(d) == {"WBC", "CUSTOM_9"} and ci.draft_codes(None) == set()


def test_unused_items_when_deleting_a_report():
    """删除检查单时一起删的自建指标：这份检查单用到、别的检查单（结果或草稿）都没用到；自己新增的单位不算。"""
    from app.models import Report
    from app.services import custom_items_db as cdb

    eng = _engine()
    SQLModel.metadata.create_all(eng)
    with Session(eng) as s:
        u = User(username="u", password_hash="x")
        s.add(u)
        s.flush()
        hgb = ItemMaster(code="HGB", name_cn="血红蛋白")
        s.add(hgb)
        s.flush()
        made = [ItemMaster(code=c, name_cn=c, is_custom=True, created_by_user_id=u.id) for c in ("CUSTOM_1", "CUSTOM_2")]
        unit = ItemMaster(code="CUSTOM_3", name_cn="血红蛋白（g/dL）", is_custom=True, created_by_user_id=u.id,
                          base_item_id=hgb.id)
        s.add_all([*made, unit])
        s.flush()
        doomed = Report(user_id=u.id, draft_json={"items": [{"item_code": "CUSTOM_1"}, {"item_code": "CUSTOM_2"},
                                                            {"item_code": "CUSTOM_3"}, {"item_code": "HGB"}]})
        other = Report(user_id=u.id, draft_json={"items": [{"user_item_code": "CUSTOM_2"}]})
        s.add_all([doomed, other])
        s.commit()
        assert [it.code for it in cdb.unused_items(s, u.id, doomed)] == ["CUSTOM_1"]
        assert cdb.unused_items(s, u.id) == []       # 现在都还有检查单在用
        s.delete(other)
        s.commit()
        assert [it.code for it in cdb.unused_items(s, u.id, doomed)] == ["CUSTOM_1", "CUSTOM_2"]


def test_merge_converts_value_and_range_to_target_unit():
    from app.services.custom_items import convert_result, same_name_key
    from app.services.units import Conversion
    convs = [Conversion("U_CREA", "mg/dL", "μmol/L", 88.4, 0)]
    v, lo, hi = convert_result(35.8, 20.0, 300.0, "mg/dL", "μmol/L", "U_CREA", convs)
    assert round(v, 2) == 3164.72 and round(lo, 1) == 1768.0 and round(hi, 1) == 26520.0
    assert convert_result(35.8, None, None, "mg/dL", "μmol/L", "U_CREA", convs)[1:] == (None, None)
    assert convert_result(5.0, None, None, "mmol/L", "mmol/L", "X", []) == (5.0, None, None)
    assert convert_result(5.0, None, None, "g/L", "μmol/L", "U_CREA", convs) is None  # 换算不了：不合并
    assert same_name_key("尿 肌酐", "urine") == same_name_key("尿肌酐", "urine") != same_name_key("尿肌酐", "")
