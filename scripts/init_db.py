"""建表并导入分类、标准项目字典、别名、指标解释和单位换算。

可重复运行：按 code 更新已有记录，不会重复插入；用户在确认页添加的别名和自建项目不会被删除。
修改 data/ 下的 CSV 后重新运行即可生效。

用法：python -m scripts.init_db
"""
import sys

from sqlmodel import Session, select

from app.config import BASE_DIR
from app.db import engine, init_db
from app.enums import ResultType
from app.models import ItemAlias, ItemCategory, TestItemMaster, UnitConversion
from app.services.dictionary import Dictionary, load_dictionary, validate
from app.services.text_norm import normalize_alias

DATA = BASE_DIR / "data"


def import_categories(s: Session, d: Dictionary) -> dict[str, ItemCategory]:
    order = {code: i for i, code in enumerate(d.categories)}
    cats: dict[str, ItemCategory] = {}
    for code, name in d.categories.items():
        cat = s.exec(select(ItemCategory).where(ItemCategory.code == code)).first() or ItemCategory(code=code)
        cat.name_cn = name
        cat.sort_order = (order[code] + 1) * 10 if code != "other" else 999
        s.add(cat)
        cats[code] = cat
    s.flush()
    return cats


def import_items(s: Session, d: Dictionary, cats: dict[str, ItemCategory]) -> tuple[int, int, list[str]]:
    n_alias, warnings = 0, []
    for row in d.items:
        item = s.exec(select(TestItemMaster).where(TestItemMaster.code == row.code)).first()
        if item is None:
            item = TestItemMaster(code=row.code, name_cn=row.name_cn)
        item.name_cn = row.name_cn
        item.abbr = row.abbr or None
        item.std_unit = row.std_unit or None
        item.default_result_type = ResultType(row.result_type)
        item.context = row.context
        item.high_is_normal = row.high_is_normal
        item.sort_order = row.sort_order
        item.categories = [cats[c] for c in row.categories]
        # 用户自己改过的解释不覆盖
        if item.explanation_source != "user":
            item.description = row.description
            item.high_meaning = row.high_meaning
            item.low_meaning = row.low_meaning
            item.explanation_source = "curated"
        s.add(item)
        s.flush()

        for alias in row.all_aliases():
            norm = normalize_alias(alias)
            existing = s.exec(select(ItemAlias).where(
                ItemAlias.alias_norm == norm, ItemAlias.context == row.context,
                ItemAlias.user_id == None)).first()  # noqa: E711  字典自带的（用户别名属于各自账户）
            if existing is None:
                s.add(ItemAlias(item_id=item.id, alias=alias, alias_norm=norm,
                                context=row.context, source="seed"))
                n_alias += 1
            elif existing.item_id != item.id:
                warnings.append(f"别名 {alias!r} 已属于其他项目，跳过")
    return len(d.items), n_alias, warnings


def import_conversions(s: Session, d: Dictionary) -> int:
    ids = {it.code: it.id for it in s.exec(select(TestItemMaster)).all()}
    n = 0
    for c in d.conversions:
        item_id = ids.get(c.item_code) if c.item_code else None
        row = s.exec(select(UnitConversion).where(
            UnitConversion.item_id == item_id,
            UnitConversion.from_unit == c.from_unit,
            UnitConversion.to_unit == c.to_unit)).first()
        if row is None:
            row = UnitConversion(item_id=item_id, from_unit=c.from_unit, to_unit=c.to_unit, factor=c.factor)
            n += 1
        row.factor, row.offset = c.factor, c.offset
        s.add(row)
    return n


def main() -> None:
    d = load_dictionary(DATA)
    errors = validate(d, DATA)
    if errors:
        print("字典校验未通过，请先修正 data/ 下的 CSV：")
        for e in errors:
            print("  -", e)
        sys.exit(1)

    init_db()
    with Session(engine) as s:
        cats = import_categories(s, d)
        n_items, n_alias, warnings = import_items(s, d, cats)
        n_conv = import_conversions(s, d)
        s.commit()

    print(f"数据表已就绪：分类 {len(cats)} 个，标准项目 {n_items} 个，"
          f"新增别名 {n_alias} 个，新增单位换算 {n_conv} 条")
    for w in warnings:
        print("  提示：", w)


if __name__ == "__main__":
    main()
