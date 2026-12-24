"""第 10 步：从数据库取趋势数据（已入库的 TestResult + 报告的医院名），交给 trends.py 的纯函数。"""
from typing import Optional

from fastapi import Request
from sqlmodel import Session, select

from app.deps import list_members, pick_current_member
from app.models import FamilyMember, Report, TestItemMaster, TestResult, User
from app.services import meds_db, trends


def _row(r: TestResult, hospital: Optional[str]) -> trends.Row:
    return trends.Row(
        result_id=r.id, report_id=r.report_id, sampled_at=r.sampled_at, hospital=hospital,
        result_type=r.result_type.value, raw_value=r.raw_value, value_num=r.value_num, value_std=r.value_std,
        unit_std=r.unit_std, unit_raw=r.unit_raw, comparator=r.comparator.value if r.comparator else None,
        value_text=r.value_text, ref_low=r.ref_low, ref_high=r.ref_high, ref_text=r.ref_text,
        flag=r.flag.value, is_abnormal=r.is_abnormal)


def pick_member(request: Request, session: Session, user: Optional[User],
                member_param: Optional[str]) -> Optional[FamilyMember]:
    """?member=<id>（从报告页点进来时，为那份报告的成员；必须属于当前账号，否则忽略），否则当前成员。"""
    if user is None:
        return None
    members = list_members(session, user)
    for m in members:
        if member_param and str(m.id) == member_param.strip():
            return m
    return pick_current_member(request, members)


def item_rows(session: Session, member_id: int, item_id: int, user_id: Optional[int] = None) -> list[trends.Row]:
    """一个项目的已入库结果；给了 user_id 时连同本账户“自己新增的单位”（base_item_id = 这个项目）的结果。"""
    ids = [item_id]
    if user_id is not None:
        ids += session.exec(select(TestItemMaster.id).where(
            TestItemMaster.base_item_id == item_id, TestItemMaster.created_by_user_id == user_id)).all()
    q = (select(TestResult, Report.hospital_name).join(Report, TestResult.report_id == Report.id)
         .where(TestResult.member_id == member_id, TestResult.item_id.in_(ids))
         .order_by(TestResult.sampled_at, TestResult.id))
    return [_row(r, h) for r, h in session.exec(q).all()]


def item_trend(session: Session, member: FamilyMember, item: TestItemMaster) -> Optional[dict]:
    """一个成员一个项目的趋势：折线图数据、定性色块、明细表；没有已入库结果 → None。"""
    rows = item_rows(session, member.id, item.id, member.user_id)
    if not rows:
        return None
    data = trends.item_trend_data(rows, item.std_unit)
    chart = data["chart"]
    if chart:  # 用药和事件的小旗、用药区间（只画在图的时间范围里）
        chart.update(meds_db.chart_marks(session, member.id, chart["xmin"], chart["xmax"]))
    return data


def member_rows(session: Session, member_id: int) -> tuple[dict[str, list[trends.Row]], dict[str, trends.ItemMeta]]:
    """成员已入库的全部结果，按项目代码分开，加上各项目的名称/分类。"""
    q = (select(TestResult, Report.hospital_name, TestItemMaster)
         .join(Report, TestResult.report_id == Report.id)
         .join(TestItemMaster, TestResult.item_id == TestItemMaster.id)
         .where(TestResult.member_id == member_id))
    by_item: dict[str, list[trends.Row]] = {}
    metas: dict[str, trends.ItemMeta] = {}
    found = session.exec(q).all()
    # “自己新增的单位”（“血小板计数（%）”这类）并到基础项目下显示（2026-11-26）：同一个检查只占一行
    bases = {b.id: b for b in session.exec(select(TestItemMaster).where(TestItemMaster.id.in_(
        {it.base_item_id for _, _, it in found if it.base_item_id}))).all()} if found else {}
    for r, h, it in found:
        it = bases.get(it.base_item_id, it)
        by_item.setdefault(it.code, []).append(_row(r, h))
        if it.code not in metas:
            metas[it.code] = trends.ItemMeta(it.code, it.name_cn, it.sort_order, it.std_unit,
                                             tuple((c.sort_order, c.name_cn) for c in it.categories))
    return by_item, metas


def member_overview(session: Session, member_id: int, only_abnormal: bool,
                    only_codes: Optional[set[str]] = None):
    """成员做过的全部项目，按分类分组的小结。"""
    by_item, metas = member_rows(session, member_id)
    return trends.overview(by_item, metas, only_abnormal, only_codes), len(by_item)
