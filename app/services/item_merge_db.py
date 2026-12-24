"""手动“合并到其他指标”的数据库部分：读出双方和结果，交给 item_merge.py 判断；确认后移动结果、记住写法。"""
from typing import Optional

from sqlmodel import Session, select

from app.models import FamilyMember, ItemAlias, Report, TestItemMaster, TestResult
from app.services import custom_items_db as cdb
from app.services import item_merge as im
from app.services import pipeline
from app.services.dictionary import AMBIGUOUS_ALIASES
from app.services.text_norm import normalize_alias
from app.services.typical import load_typical_ranges


def mergeable(it: Optional[TestItemMaster], user_id: int) -> bool:
    """只有本账户自动新建的指标（含“自己新增的单位”）可以被并掉；字典指标所有账户共用，不能。"""
    return bool(it and it.is_custom and it.created_by_user_id == user_id)


def _results(session: Session, user_id: int, item_ids: list[int]) -> dict[int, list[tuple[TestResult, Optional[str]]]]:
    members = [m.id for m in session.exec(select(FamilyMember).where(FamilyMember.user_id == user_id)).all()]
    out: dict[int, list] = {}
    if not members or not item_ids:
        return out
    q = (select(TestResult, Report.hospital_name).join(Report, TestResult.report_id == Report.id)
         .where(TestResult.item_id.in_(item_ids), TestResult.member_id.in_(members)))
    for r, h in session.exec(q).all():
        out.setdefault(r.item_id, []).append((r, h))
    return out


def _result(r: TestResult, hospital: Optional[str]) -> im.Result:
    return im.Result(r.id, r.member_id, r.sampled_at.date(), r.result_type.value, r.raw_value or "", r.value_num,
                     r.unit_std or r.unit_raw or "", r.ref_low, r.ref_high, r.ref_text, (hospital or "").strip())


def _side(it: TestItemMaster, names: list[str]) -> im.Side:
    return im.Side(it.code, it.name_cn, it.std_unit or "", it.context or "", it.default_result_type.value,
                   tuple(dict.fromkeys(n for n in names if n)))


def _target_results(it: TestItemMaster, rows: list[tuple[TestResult, Optional[str]]]) -> list[im.Result]:
    """目标已有的结果；比参考范围时只用已换算到目标标准单位的（按原样存的那些单位不一定对得上）。"""
    out = []
    for r, h in rows:
        res = _result(r, h)
        if it.std_unit and r.unit_std != it.std_unit:
            res = im.Result(res.result_id, res.member_id, res.day, res.result_type, res.raw_value, res.value_num,
                            res.unit, None, None, res.ref_text, res.hospital)
        out.append(res)
    return out


class Context:
    """一次合并判断要用的全部数据（同一个请求里算候选和预览共用）。"""

    def __init__(self, session: Session, user_id: int, src: TestItemMaster):
        self.session, self.user_id, self.item = session, user_id, src
        vctx = pipeline.load_verify_context(session, user_id)
        self.conversions = vctx.conversions
        self.typical = load_typical_ranges(pipeline.DATA_DIR)
        visible = [it for it in pipeline.visible_items(session, user_id) if not it.base_item_id and it.id != src.id]
        self.targets = {it.code: it for it in visible}
        aliases: dict[int, list[str]] = {}
        for a in pipeline.visible_aliases(session, user_id):
            aliases.setdefault(a.item_id, []).append(a.alias)
        self.aliases = aliases
        rows = _results(session, user_id, [src.id] + [it.id for it in visible])
        self.src_rows = rows.get(src.id, [])
        self.rows = rows
        raw = sorted({r.raw_name for r, _ in self.src_rows if r.raw_name})
        self.raw_names = raw
        self.src = _side(src, raw)
        self.src_results = [_result(r, h) for r, h in self.src_rows]

    def side(self, it: TestItemMaster) -> im.Side:
        return _side(it, [it.abbr or ""] + self.aliases.get(it.id, []))

    def check(self, target: TestItemMaster) -> im.Check:
        return im.check(self.src, self.src_results, self.side(target), self.conversions, self.typical,
                        _target_results(target, self.rows.get(target.id, [])))

    def candidates(self) -> list[tuple[TestItemMaster, im.Check]]:
        pairs = [(self.side(it), _target_results(it, self.rows.get(it.id, []))) for it in self.targets.values()]
        return [(self.targets[s.code], c) for s, c in im.candidates(self.src, self.src_results, pairs,
                                                                     self.conversions, self.typical)]


def alias_plan(ctx: Context, target: TestItemMaster) -> tuple[list[ItemAlias], list[str]]:
    """合并后要记住的写法：自建指标的名称 + 结果在报告上印的原名 → 目标指标（本账户）。
    已被别的指标占用的写法不动；自建指标自己的写法改指向目标（避免唯一约束冲突）。→（要改指向的别名, 要新加的写法）"""
    index = pipeline.load_verify_context(ctx.session, ctx.user_id).index
    context = target.context or ""
    own = {(a.alias_norm, a.context): a for a in ctx.session.exec(select(ItemAlias).where(
        ItemAlias.item_id == ctx.item.id, ItemAlias.user_id == ctx.user_id)).all()}
    repoint, add, seen = [], [], set()
    # “自己新增的单位”的名称里带着单位（“血小板计数（Thousand/uL）”），不当写法记
    names = ([] if ctx.item.base_item_id else [ctx.item.name_cn]) + ctx.raw_names
    for name in names:
        n = normalize_alias(name or "")
        key = (n, context)
        if not n or n in AMBIGUOUS_ALIASES or key in seen or len(name) > 64:
            continue
        seen.add(key)
        hit = index.get(key) or (index.get((n, "")) if context else None)
        if hit == target.code:
            continue
        if key in own:
            repoint.append(own[key])
        elif hit is None or hit == ctx.item.code:
            add.append(name)
    return repoint, add


def merge(ctx: Context, target: TestItemMaster, chk: im.Check) -> int:
    """确认后执行（chk 必须是刚算出来、ok 的）。返回移动的结果条数。一个事务：cdb.merge 最后提交。"""
    if not chk.ok:
        raise ValueError("这次合并没有通过检查")
    by_id = {r.id: r for r, _ in ctx.src_rows}
    repoint, add = alias_plan(ctx, target)
    for a in repoint:
        a.item_id, a.source = target.id, "user"
        ctx.session.add(a)
    for name in add:
        ctx.session.add(ItemAlias(item_id=target.id, alias=name, alias_norm=normalize_alias(name),
                                  context=target.context or "", source="user", user_id=ctx.user_id))
    plan = cdb.MergePlan(ctx.item, target, [(by_id[ln.result.result_id], (ln.value, ln.ref_low, ln.ref_high))
                                            for ln in chk.lines])
    cdb.merge(ctx.session, ctx.user_id, plan)
    return len(plan.results)
