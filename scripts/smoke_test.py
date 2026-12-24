"""第 1 步验收：在内存数据库里插入测试数据并查询，验证表结构和关联正确。

用法：python -m scripts.smoke_test
"""
from datetime import date, datetime

from sqlmodel import Session, SQLModel, create_engine, select

from app.enums import Gender, ResultType
from app.models import (
    FamilyMember,
    ItemAlias,
    ItemCategory,
    Report,
    TestItemMaster,
    TestResult,
    User,
)
from app.services.abnormal import judge
from app.services.text_norm import normalize_alias


def make_result(report: Report, item: TestItemMaster, raw_name: str, value: float,
                low: float, high: float, flag_raw: str | None = None) -> TestResult:
    j = judge(ResultType.numeric, value_num=value, ref_low=low, ref_high=high, flag_raw=flag_raw)
    return TestResult(
        report_id=report.id, member_id=report.member_id, item_id=item.id,
        sampled_at=report.sampled_at, raw_name=raw_name, raw_value=str(value),
        result_type=ResultType.numeric, value_num=value, unit_raw="U/L",
        value_std=value, unit_std="U/L", ref_low=low, ref_high=high,
        ref_text=f"{low}-{high}", flag_raw=flag_raw, flag=j.direction, is_abnormal=j.is_abnormal,
    )


def main() -> None:
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)

    with Session(engine) as s:
        # 账户与成员
        user = User(username="demo", password_hash="x")
        s.add(user); s.commit(); s.refresh(user)
        mom = FamilyMember(user_id=user.id, name="王丽", gender=Gender.female,
                           birth_date=date(1965, 3, 2), relation="母亲")
        s.add(mom)

        # 标准项目 + 分类 + 别名
        liver = ItemCategory(code="liver", name_cn="肝功能", sort_order=40)
        alt = TestItemMaster(code="ALT", name_cn="丙氨酸氨基转移酶", abbr="ALT",
                             std_unit="U/L", categories=[liver])
        ast = TestItemMaster(code="AST", name_cn="天门冬氨酸氨基转移酶", abbr="AST",
                             std_unit="U/L", categories=[liver])
        s.add_all([alt, ast]); s.commit()
        for a in ["丙氨酸氨基转移酶", "谷丙转氨酶", "ALT", "GPT"]:
            s.add(ItemAlias(item_id=alt.id, alias=a, alias_norm=normalize_alias(a)))
        s.commit()

        # 两家医院、两个时间的报告
        r1 = Report(user_id=user.id, member_id=mom.id, hospital_name="市第一人民医院",
                    sampled_at=datetime(2025, 3, 10, 8, 30))
        r2 = Report(user_id=user.id, member_id=mom.id, hospital_name="省中医院",
                    sampled_at=datetime(2026, 9, 2, 7, 50))
        s.add_all([r1, r2]); s.commit()
        s.add_all([
            make_result(r1, alt, "谷丙转氨酶", 32, 7, 40),
            make_result(r1, ast, "谷草转氨酶", 28, 13, 35),
            make_result(r2, alt, "ALT", 58, 9, 50, flag_raw="↑"),
            make_result(r2, ast, "AST", 30, 15, 40),
        ])
        s.commit()

        # —— 检查 1：别名查找（全角、大小写不敏感）——
        hit = s.exec(select(ItemAlias).where(ItemAlias.alias_norm == normalize_alias("ｇｐｔ"))).one()
        assert hit.item.code == "ALT"
        print("✓ 别名“ｇｐｔ”映射到", hit.item.name_cn)

        # —— 检查 2：趋势查询 ——
        trend = s.exec(
            select(TestResult).where(TestResult.member_id == mom.id, TestResult.item_id == alt.id)
            .order_by(TestResult.sampled_at)
        ).all()
        assert [t.value_std for t in trend] == [32, 58]
        print("✓ ALT 趋势：", [(t.sampled_at.date().isoformat(), t.value_std, t.report.hospital_name) for t in trend])

        # —— 检查 3：“只看异常指标”过滤 ——
        abnormal_items = s.exec(
            select(TestItemMaster).join(TestResult)
            .where(TestResult.member_id == mom.id, TestResult.is_abnormal == True)  # noqa: E712
            .distinct()
        ).all()
        assert [i.code for i in abnormal_items] == ["ALT"]
        print("✓ 异常指标：", [i.name_cn for i in abnormal_items])

        # —— 检查 4：分类多对多 ——
        cat = s.exec(select(ItemCategory).where(ItemCategory.code == "liver")).one()
        assert {i.code for i in cat.items} == {"ALT", "AST"}
        print("✓ 肝功能分类包含：", sorted(i.abbr for i in cat.items))

        # —— 检查 5：按采样时间计算年龄 ——
        assert mom.age_at(r2.sampled_at.date()) == 61
        print("✓ 母亲在", r2.sampled_at.date(), "时年龄", mom.age_at(r2.sampled_at.date()))

    print("\n第 1 步验收通过")


if __name__ == "__main__":
    main()
