"""本账户在核对页新建的单位（自建项目）：查询、修改、删除。"""
from dataclasses import dataclass
from typing import Optional

from sqlalchemy.orm.attributes import flag_modified
from sqlmodel import Session, select

from app.models import FavoriteItem, ItemAlias, ItemCategoryLink, Report, TestItemMaster, TestResult
from app.services import custom_items as ci
from app.services import favorites_db
from app.services.text_norm import normalize_alias


@dataclass
class OwnUnit:
    item: TestItemMaster
    base_code: Optional[str]   # 从哪个字典项目建的
    confirm: str               # 删除前的确认文字


def own_items(session: Session, user_id: int) -> list[TestItemMaster]:
    return list(session.exec(select(TestItemMaster).where(
        TestItemMaster.is_custom == True, TestItemMaster.created_by_user_id == user_id)).all())  # noqa: E712


def own_units(session: Session, user_id: int) -> dict[str, OwnUnit]:
    """code → OwnUnit（含删除确认文字里要写的结果条数）。"""
    items = own_items(session, user_id)
    codes = {it.id: it.code for it in session.exec(select(TestItemMaster).where(
        TestItemMaster.id.in_([it.base_item_id for it in items if it.base_item_id]))).all()}
    out = {}
    for it in items:
        rows = session.exec(select(TestResult.report_id).where(TestResult.item_id == it.id)).all()
        out[it.code] = OwnUnit(it, codes.get(it.base_item_id),
                               ci.delete_message(it.name_cn, it.std_unit, len(rows), len(set(rows))))
    return out


def owned(session: Session, user_id: int, code: str) -> Optional[TestItemMaster]:
    it = session.exec(select(TestItemMaster).where(TestItemMaster.code == code)).first()
    return it if it is not None and it.is_custom and it.created_by_user_id == user_id else None


def update(session: Session, user_id: int, it: TestItemMaster, name: str, unit: str, ref: str) -> Optional[str]:
    """改单位、默认参考范围（名称为空 = 不改；从字典项目新增的按“项目（单位）”自动改）。已入库结果的标准单位跟着改名（同一个单位换个写法）；
    它们各自的参考范围不动（以检查单上印的为准）。返回错误文字，成功返回 None。"""
    base = session.get(TestItemMaster, it.base_item_id) if it.base_item_id else None
    if base is not None:  # 从字典项目新增的单位：名称跟着单位走（页面上仍显示字典项目的名称）
        name = f"{base.name_cn}（{unit}）"
    name = name or it.name_cn
    if not unit or not ref:
        return "请填写单位和参考范围"
    norm = normalize_alias(name)
    if any(o.id != it.id and normalize_alias(o.name_cn) == norm for o in own_items(session, user_id)):
        return f"已经有名为“{name}”的项目"
    old_unit = it.std_unit
    it.name_cn, it.std_unit, it.ref_text = name[:64], unit[:32], ref[:128]
    session.add(it)
    for r in session.exec(select(TestResult).where(TestResult.item_id == it.id)).all():
        if r.unit_std == old_unit:
            r.unit_std = it.std_unit
            session.add(r)
    session.commit()
    return None


def delete(session: Session, user_id: int, it: TestItemMaster) -> None:
    """连同参考范围、别名、分类、用到它的结果一起删；草稿里指向它的条目改回原来的字典项目（没有就是未匹配）。"""
    base = session.get(TestItemMaster, it.base_item_id) if it.base_item_id else None
    for model, col in ((TestResult, TestResult.item_id), (ItemAlias, ItemAlias.item_id),
                       (ItemCategoryLink, ItemCategoryLink.item_id)):
        for row in session.exec(select(model).where(col == it.id)).all():
            session.delete(row)
    favorites_db.delete_for(session, item_id=it.id)
    for rep in session.exec(select(Report).where(Report.user_id == user_id)).all():
        if ci.forget_item(rep.draft_json, it.code, base.code if base else None,
                          base.name_cn if base else None):
            flag_modified(rep, "draft_json")
            session.add(rep)
    session.flush()
    session.delete(it)
    session.commit()


def unused_items(session: Session, user_id: int, report: Optional[Report] = None) -> list[TestItemMaster]:
    """没有用处的自建指标（不含“自己新增的单位”，那是单位设置）：没有任何检查单的结果或草稿用到它。
    report：假设这份检查单已经删掉（删除检查单时一并清理它新建、别处没用到的指标）；为空 = 整个账户（清理脚本）。"""
    items = [it for it in own_items(session, user_id) if it.base_item_id is None]
    if report is not None:
        mine = ci.draft_codes(report.draft_json)
        items = [it for it in items if it.code in mine]
    if not items:
        return []
    used: set[str] = set()
    for r in session.exec(select(Report).where(Report.user_id == user_id)).all():
        if report is None or r.id != report.id:
            used |= ci.draft_codes(r.draft_json)
    out = []
    for it in items:
        q = select(TestResult.id).where(TestResult.item_id == it.id)
        if report is not None:
            q = q.where(TestResult.report_id != report.id)
        if it.code not in used and session.exec(q).first() is None:
            out.append(it)
    return out


@dataclass
class MergePlan:
    item: TestItemMaster             # 要并掉的自建指标
    target: TestItemMaster           # 同名的字典指标
    results: list[tuple[TestResult, tuple]]  # （结果, 换算后的 value_std / ref_low / ref_high）
    problem: Optional[str] = None    # 不能合并的原因（单位换算不了、同一天已有结果）


def same_name_items(session: Session, user_id: int) -> list[tuple[TestItemMaster, TestItemMaster]]:
    """本账户和字典指标同名（同标本）的自建指标（不含“自己新增的单位”）→ [(自建, 字典)]。"""
    dict_items = {ci.same_name_key(it.name_cn, it.context): it
                  for it in session.exec(select(TestItemMaster).where(TestItemMaster.is_custom == False)).all()}  # noqa: E712
    return [(it, dict_items[k]) for it in own_items(session, user_id) if it.base_item_id is None
            and (k := ci.same_name_key(it.name_cn, it.context)) in dict_items]


def own_unit_items(session: Session, user_id: int) -> list[tuple[TestItemMaster, TestItemMaster]]:
    """“自己新增的单位”（名为“项目（单位）”、带 base_item_id）→ [(自建, 基础字典指标)]。
    能不能并由 merge_plan 判断：单位现在能换算到基础指标的标准单位才并（如后来登记了 Thousand/uL = 10^9/L）。"""
    items = [it for it in own_items(session, user_id) if it.base_item_id]
    bases = {b.id: b for b in session.exec(select(TestItemMaster).where(
        TestItemMaster.id.in_([it.base_item_id for it in items]), TestItemMaster.is_custom == False)).all()}  # noqa: E712
    return [(it, bases[it.base_item_id]) for it in items if it.base_item_id in bases]


def raw_name_items(session: Session, user_id: int) -> list[tuple[TestItemMaster, TestItemMaster]]:
    """自建指标（不含自建单位）的每条结果的报告原名，现在都能用字典写法查到同一个字典指标 → [(自建, 字典)]。
    只用字典自带的写法（不用账户别名：新建指标时存的写法指向自建指标本身）。没有结果的不算（交给清理脚本）。"""
    dict_items = {it.id: it for it in session.exec(select(TestItemMaster).where(TestItemMaster.is_custom == False)).all()}  # noqa: E712
    index = {(a.alias_norm, a.context): dict_items[a.item_id].code
             for a in session.exec(select(ItemAlias).where(ItemAlias.user_id == None)).all()  # noqa: E711
             if a.item_id in dict_items}
    by_code = {it.code: it for it in dict_items.values()}
    out = []
    for it in own_items(session, user_id):
        if it.base_item_id:
            continue
        names = sorted({r.raw_name for r in session.exec(select(TestResult).where(TestResult.item_id == it.id)).all()
                        if r.raw_name})
        code = ci.alias_target(names, it.context, index) if names else None
        if code:
            out.append((it, by_code[code]))
    return out


def merge_candidates(session: Session, user_id: int) -> list[tuple[TestItemMaster, TestItemMaster, str]]:
    """三条确定的规则找出可以并入字典指标的自建指标 → [(自建, 字典, 规则说明)]，每个自建指标只出现一次。
    名字只是“相近”的不算（游离雌二醇 ≠ 雌二醇、有核红细胞百分比 ≠ 绝对值）。"""
    out, seen = [], set()
    for rule, pairs in (("同名", same_name_items(session, user_id)),
                        ("自己新增的单位，现在能换算", own_unit_items(session, user_id)),
                        ("报告原名能查到", raw_name_items(session, user_id))):
        for it, target in pairs:
            if it.id not in seen:
                seen.add(it.id)
                out.append((it, target, rule))
    return out


def merge_plan(session: Session, item: TestItemMaster, target: TestItemMaster, conversions: list) -> MergePlan:
    plan = MergePlan(item, target, [])
    rows = session.exec(select(TestResult).where(TestResult.item_id == item.id)).all()
    taken = {(r.member_id, r.sampled_at.date()) for r in
             session.exec(select(TestResult).where(TestResult.item_id == target.id)).all()}
    for r in rows:
        conv = ci.convert_result(r.value_num, r.ref_low, r.ref_high, r.unit_std or r.unit_raw, target.std_unit,
                                 target.code, conversions)
        if r.value_num is None and r.result_type.value in ("numeric", "range"):
            conv = None
        if conv is None:
            plan.problem = f"{r.sampled_at.date()} 的结果 {r.raw_value} {r.unit_raw or ''} 换算不到 {target.std_unit}"
            break
        if (r.member_id, r.sampled_at.date()) in taken:
            plan.problem = f"{r.sampled_at.date()} 在「{target.name_cn}」下已经有结果，请手动处理"
            break
        plan.results.append((r, conv))
    return plan


def merge(session: Session, user_id: int, plan: MergePlan) -> None:
    """把自建指标的结果、收藏、草稿引用移到字典指标，再删掉自建指标（连同它的 AI 说明、别名、类别）。"""
    target = plan.target
    for r, (v, lo, hi) in plan.results:
        r.item_id, r.value_std, r.ref_low, r.ref_high = target.id, v, lo, hi
        r.unit_std = target.std_unit or r.unit_std
        session.add(r)
    have = {f.member_id for f in session.exec(select(FavoriteItem).where(FavoriteItem.item_id == target.id)).all()}
    for f in session.exec(select(FavoriteItem).where(FavoriteItem.item_id == plan.item.id)).all():
        if f.member_id in have:
            session.delete(f)
        else:
            f.item_id = target.id
            session.add(f)
    for rep in session.exec(select(Report).where(Report.user_id == user_id)).all():
        if ci.forget_item(rep.draft_json, plan.item.code, target.code, target.name_cn):
            flag_modified(rep, "draft_json")
            session.add(rep)
    session.flush()
    delete(session, user_id, plan.item)  # 结果和收藏已经移走，这里只删说明、别名、类别和指标本身
