"""第 9 步的数据库部分：把审核完成的草稿写成 TestResult、撤销入库。纯逻辑在 store.py。"""
from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Optional

from sqlalchemy.orm.attributes import flag_modified
from sqlmodel import Session, select

from app.enums import ReportStatus
from app.models import FamilyMember, ItemAlias, ItemCategory, ItemCategoryLink, Report, TestItemMaster, TestResult
from app.models._common import utcnow
from app.services import body, imaging_db, pipeline
from app.services import review as rv
from app.services import store
from app.services.text_norm import normalize_alias

log = logging.getLogger(__name__)


@dataclass
class Prepared:
    rows: list[store.ResultRow]
    dups: list[store.Duplicate]
    sampled_at: datetime
    reuse: dict[str, str]            # new:<名称> → 已有的同名自定义项目编码

    @property
    def conflicts(self) -> list[store.Duplicate]:
        return [d for d in self.dups if d.kind == "conflict"]

    @property
    def same(self) -> list[store.Duplicate]:
        return [d for d in self.dups if d.kind == "same"]

    @property
    def all_same(self) -> bool:
        return bool(self.rows) and len(self.same) == len(self.rows)


def _custom_items(session: Session, user_id: int) -> dict[str, TestItemMaster]:
    """该用户建过的自定义项目：new:<归一化名称> → 项目。"""
    rows = session.exec(select(TestItemMaster).where(TestItemMaster.is_custom == True,  # noqa: E712
                                                     TestItemMaster.created_by_user_id == user_id)).all()
    return {store.NEW_PREFIX + normalize_alias(it.name_cn): it for it in rows}


def std_units(session: Session, user_id: int, ctx) -> dict[str, Optional[str]]:
    out: dict[str, Optional[str]] = {c: (i.std_unit or None) for c, i in ctx.items.items()}
    out.update({k: it.std_unit for k, it in _custom_items(session, user_id).items()})
    return out


def auto_new_units(session: Session, user_id: int, draft: dict[str, Any], ctx=None) -> dict[str, Any]:
    """store.auto_new_units：换算不了的单位按报告上的写法自动新建（返回新草稿）。"""
    ctx = ctx or pipeline.load_verify_context(session, user_id)
    names = {c: i.name_cn for c, i in ctx.items.items()}
    items = store.auto_new_units(draft.get("items", []), std_units(session, user_id, ctx), ctx.conversions, names)
    return {**draft, "items": items}


def prepare(session: Session, user_id: int, report: Report) -> Prepared:
    draft = report.draft_json
    ctx = pipeline.load_verify_context(session, user_id)
    units = std_units(session, user_id, ctx)
    custom = _custom_items(session, user_id)
    reuse = {k: it.code for k, it in custom.items()}
    rows = store.build_rows(draft.get("items", []), units, {c: i.high_is_normal for c, i in ctx.items.items()},
                            ctx.conversions)
    for r in rows:
        r.item_code = reuse.get(r.item_code, r.item_code)
    meta = rv.effective_meta(draft)
    sampled_at = datetime.fromisoformat(meta["sampled_at"])
    codes = {r.item_code for r in rows}
    q = (select(TestResult, TestItemMaster.code).join(TestItemMaster, TestResult.item_id == TestItemMaster.id)
         .where(TestResult.member_id == report.member_id, TestResult.sampled_at == sampled_at,
                TestResult.report_id != report.id))
    existing = [store.Existing(t.id, t.report_id, code, t.result_type.value, t.value_num,
                               t.comparator.value if t.comparator else None, t.value_text, t.value_std, t.unit_std,
                               t.raw_value, t.unit_raw)
                for t, code in session.exec(q).all() if code in codes]
    return Prepared(rows, store.find_duplicates(rows, existing), sampled_at, reuse)


def _snapshot(r: TestResult) -> dict[str, Any]:
    return r.model_dump(mode="json")


def _restore(data: dict[str, Any]) -> TestResult:
    d = {k: v for k, v in data.items() if k != "id"}
    d["sampled_at"] = datetime.fromisoformat(d["sampled_at"])
    d["created_at"] = datetime.fromisoformat(d["created_at"])
    return TestResult(**d)


def _set_categories(session: Session, item_id: int, category_ids: list[int]) -> None:
    for link in session.exec(select(ItemCategoryLink).where(ItemCategoryLink.item_id == item_id)).all():
        session.delete(link)
    session.flush()
    for cid in dict.fromkeys(category_ids):
        session.add(ItemCategoryLink(item_id=item_id, category_id=cid))


def write(session: Session, user_id: int, report: Report, decisions: dict[int, str]) -> dict[str, Any]:
    """入库。decisions：冲突项的选择（draft_item_id → keep/replace/skip）。返回入库摘要（也存进 draft["stored"]）。
    出错时回滚，不留半份数据。"""
    try:
        return _write(session, user_id, report, decisions)
    except Exception:
        session.rollback()
        raise


def _write(session: Session, user_id: int, report: Report, decisions: dict[int, str]) -> dict[str, Any]:
    prep = prepare(session, user_id, report)
    draft = dict(report.draft_json)
    items = [dict(it) for it in draft.get("items", [])]
    meta = rv.effective_meta(draft)

    # 1. 新建项目（同一账号已有同名的自定义项目就直接用）
    codes = dict(prep.reuse)
    new_items = []
    cat_ids = {c.code: c.id for c in session.exec(select(ItemCategory)).all()}
    for spec in store.new_item_specs(items):
        if spec.key in codes:
            if spec.category in cat_ids:  # 已有的同名自建项目：这次选了类别就改成它
                old = pipeline.find_item(session, codes[spec.key], user_id)
                if old is not None:
                    _set_categories(session, old.id, [cat_ids[spec.category]])
            continue
        base = pipeline.find_item(session, spec.base_code, user_id) if spec.base_code else None
        it = TestItemMaster(code=f"{store.CUSTOM_PREFIX}tmp_{uuid.uuid4().hex}", name_cn=spec.name[:64],
                            std_unit=spec.std_unit, default_result_type=spec.result_type, context=spec.context,
                            is_custom=True, created_by_user_id=user_id, sort_order=10000,
                            base_item_id=base.id if base else None, ref_text=(spec.ref_text or "")[:128] or None)
        session.add(it)
        session.flush()
        it.code = f"{store.CUSTOM_PREFIX}{it.id}"
        session.add(it)
        codes[spec.key] = it.code
        # 指标类别：用户选的；新单位沿用字典项目的；都没有 → 入库后由本地模型挑（item_ai），挑不出归“其他”
        if spec.category in cat_ids:
            _set_categories(session, it.id, [cat_ids[spec.category]])
        elif base is not None:
            _set_categories(session, it.id, [c.id for c in base.categories])
        if not spec.base_code:  # 新增单位不算新建项目（页面上仍是原来的字典项目）
            new_items.append({"code": it.code, "name": it.name_cn})
    for r in prep.rows:
        r.item_code = codes.get(r.item_code, r.item_code)
    by_code = {it.code: it for it in pipeline.visible_items(session, user_id)}

    # 2. 别名（已属于别的项目时不覆盖，只提示）
    ctx = pipeline.load_verify_context(session, user_id)
    contexts = {c: it.context for c, it in by_code.items()}
    alias_notes, aliases_added = [], []
    for a in store.alias_plan(items, ctx.index, contexts):
        code = codes.get(a.item_code, a.item_code)
        if a.conflict_with == code:  # 已有的同名自定义项目，别名早就有了
            continue
        if a.conflict_with:
            other = by_code.get(a.conflict_with)
            alias_notes.append(f"“{a.alias}”已经对应{other.name_cn if other else a.conflict_with}，没有改动")
            continue
        session.add(ItemAlias(item_id=by_code[code].id, alias=a.alias, alias_norm=a.alias_norm, context=a.context,
                              hospital_name=(meta.get("hospital_name") or None), source=a.source,
                              user_id=user_id))
        aliases_added.append(a.alias)

    # 3. 去重后写入
    plan = store.plan_store(prep.rows, prep.dups, decisions)
    replaced = []
    for rid in plan.delete_ids:
        old = session.get(TestResult, rid)
        if old is not None and old.member_id == report.member_id:
            replaced.append(_snapshot(old))
            session.delete(old)
    for r in plan.insert:
        session.add(TestResult(report_id=report.id, member_id=report.member_id, item_id=by_code[r.item_code].id,
                               sampled_at=prep.sampled_at, **r.db_fields()))

    # 4. 草稿里的新建项目改成指向真正的项目（撤销入库后再确认不会重复新建）
    for it in items:
        key = store.item_key(it)
        if key and key.startswith(store.NEW_PREFIX) and key in codes:
            it.update(item_code=codes[key], user_item_code=codes[key], new_item=None)
    member_body = _update_member_body(session, report)
    imaging_summary = imaging_db.write(session, report, draft.get("imaging") or [], prep.sampled_at,
                                       meta.get("hospital_name"))
    summary = {
        "stored_at": utcnow().isoformat(), "inserted": len(plan.insert), "member_body": member_body,
        "skipped_same": [{"item_id": d.row.draft_item_id, "name": d.row.item_name, "value": d.row.raw_value,
                          "report_ids": sorted({e.report_id for e in d.existing})} for d in plan.skipped_same],
        "skipped_user": [{"item_id": r.draft_item_id, "name": r.item_name, "value": r.raw_value}
                         for r in plan.skipped_user],
        "replaced": replaced, "new_items": new_items, "aliases": aliases_added, "alias_notes": alias_notes,
        "imaging": imaging_summary,
    }
    draft.update(items=items, stored=summary)
    report.draft_json = draft
    flag_modified(report, "draft_json")
    report.status = ReportStatus.confirmed
    report.confirmed_at = utcnow()
    report.sampled_at = prep.sampled_at
    report.hospital_name = meta.get("hospital_name") or None
    session.add(report)
    session.commit()
    log.info("报告 %s 入库 %d 项（相同跳过 %d，用户跳过 %d，替换 %d）", report.id, len(plan.insert),
             len(plan.skipped_same), len(plan.skipped_user), len(replaced))
    return summary


def _update_member_body(session: Session, report: Report) -> dict[str, float]:
    """这份检查单有身高 / 体重，并且是这位成员最新的一次（按采样日期）→ 更新成员资料（BMI 由它们算出）。
    返回更新了的 {"height_cm": …, "weight_kg": …}。"""
    session.flush()
    member = session.get(FamilyMember, report.member_id)
    if member is None:
        return {}
    changed = {}
    for code, attr in ((body.HEIGHT_CODE, "height_cm"), (body.WEIGHT_CODE, "weight_kg")):
        latest = session.exec(select(TestResult).join(TestItemMaster, TestResult.item_id == TestItemMaster.id)
                              .where(TestResult.member_id == member.id, TestItemMaster.code == code)
                              .order_by(TestResult.sampled_at.desc(), TestResult.id.desc())).first()
        if latest is None or latest.report_id != report.id or latest.value_std is None:
            continue
        v = round(latest.value_std, 1)
        if getattr(member, attr) != v:
            setattr(member, attr, v)
            changed[attr] = v
    if changed:
        session.add(member)
    return changed


def remove_results(session: Session, report: Report) -> int:
    """删除这份报告入库的结果；它“替换”掉的其他报告的结果，如果那份报告还是已入库状态，就恢复回去。不提交。"""
    rows = session.exec(select(TestResult).where(TestResult.report_id == report.id)).all()
    for r in rows:
        session.delete(r)
    imaging_db.remove(session, report)
    for snap in ((report.draft_json or {}).get("stored") or {}).get("replaced", []):
        other = session.get(Report, snap.get("report_id"))
        if other is not None and other.status == ReportStatus.confirmed:
            session.add(_restore(snap))
    return len(rows)


def unstore(session: Session, report: Report) -> int:
    """撤销入库：删掉结果，回到待确认，草稿保留（可再修改、再确认）。"""
    n = remove_results(session, report)
    draft = dict(report.draft_json or {})
    draft.pop("stored", None)
    review = dict(draft.get("review") or {})
    review.pop("reviewed_at", None)
    draft["review"] = review
    report.draft_json = draft
    flag_modified(report, "draft_json")
    report.status = ReportStatus.pending_review
    report.confirmed_at = None
    session.add(report)
    session.commit()
    return n
