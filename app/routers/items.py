"""指标说明：按分类浏览全部标准项目，点击查看解释。"""
from typing import Optional

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlmodel import Session, select

from app.db import get_session
from app.deps import get_optional_user, render, require_user
from app.enums import ResultType
from app.models import ItemCategory, TestItemMaster, User
from app.services import favorites_db, guidance, item_merge_db, pipeline, trends_db

router = APIRouter(prefix="/items", tags=["指标说明"])


@router.get("", response_class=HTMLResponse)
def item_index(request: Request, session: Session = Depends(get_session),
               user: Optional[User] = Depends(get_optional_user)):
    cats = session.exec(select(ItemCategory).order_by(ItemCategory.sort_order)).all()
    groups = [(c, sorted(c.items, key=lambda i: i.sort_order)) for c in cats if c.items]
    return render(request, "items.html", session, user, groups=groups)


@router.get("/{code}", response_class=HTMLResponse)
def item_detail(code: str, request: Request, member: Optional[str] = Query(None),
                session: Session = Depends(get_session), user: Optional[User] = Depends(get_optional_user)):
    item = pipeline.find_item(session, code, user.id if user else None)
    if item is None:
        raise HTTPException(status_code=404, detail="没有这个指标")
    qualitative = item.default_result_type == ResultType.qualitative
    labels = ("阳性意味着", "阴性意味着") if qualitative else ("偏高意味着", "偏低意味着")
    own = user.id if user else None
    aliases = sorted({a.alias for a in item.aliases if a.user_id in (None, own)} - {item.name_cn, item.abbr or ""})
    guide = guidance.get(pipeline.DATA_DIR, item.code)
    names = {it.code: it.name_cn for it in pipeline.visible_items(session, own)} if guide else {}
    related = [(r.code, names[r.code], r.note) for r in (guide.related if guide else []) if r.code in names]
    return render(request, "item_detail.html", session, user,
                  item=item, can_merge=bool(user) and item_merge_db.mergeable(item, user.id),
                  msg=request.query_params.get("msg", ""), labels=labels, aliases=aliases, guide_steps=guide.steps if guide else [],
                  related=related, **_trend(request, session, user, item, member),
                  categories=sorted(item.categories, key=lambda c: c.sort_order))


@router.get("/{code}/merge", response_class=HTMLResponse)
def merge_page(code: str, request: Request, to: str = Query(""), member: Optional[str] = Query(None),
               session: Session = Depends(get_session), user: User = Depends(require_user)):
    """合并到其他指标：不带 to = 选目标（只列能安全合并的）；带 to = 预览（逐条换算结果和检查结论），还不改数据。"""
    item = pipeline.find_item(session, code, user.id)
    if not item_merge_db.mergeable(item, user.id):
        raise HTTPException(status_code=404, detail="只有自动新建的指标可以合并")
    ctx = item_merge_db.Context(session, user.id, item)
    target = ctx.targets.get(to.strip()) if to.strip() else None
    return render(request, "item_merge.html", session, user, item=item, raw_names=ctx.raw_names,
                  count=len(ctx.src_results), member=member or "", target=target,
                  chk=ctx.check(target) if target else None,
                  cands=[] if target else ctx.candidates(),
                  all_targets=sorted(ctx.targets.values(), key=lambda it: it.name_cn),
                  bad_to=bool(to.strip()) and target is None)


@router.post("/{code}/merge")
def merge_do(code: str, to: str = Form(""), member: str = Form(""),
             session: Session = Depends(get_session), user: User = Depends(require_user)):
    """确认合并：重新检查一遍（不信页面上的结果），通过才合并。"""
    item = pipeline.find_item(session, code, user.id)
    if not item_merge_db.mergeable(item, user.id):
        raise HTTPException(status_code=404, detail="只有自动新建的指标可以合并")
    ctx = item_merge_db.Context(session, user.id, item)
    target = ctx.targets.get(to.strip())
    if target is None:
        raise HTTPException(status_code=404, detail="没有这个目标指标")
    chk = ctx.check(target)
    if not chk.ok:
        return RedirectResponse(f"/items/{item.code}/merge?to={target.code}", status_code=303)
    item_merge_db.merge(ctx, target, chk)
    q = f"?msg=merged&member={member}" if member.isdigit() else "?msg=merged"
    return RedirectResponse(f"/items/{target.code}{q}", status_code=303)


def _trend(request: Request, session: Session, user: Optional[User], item: TestItemMaster,
           member_param: Optional[str]) -> dict:
    """说明页上的趋势：当前成员（或 ?member= 指定的、属于本账号的成员）已入库的结果。"""
    m = trends_db.pick_member(request, session, user, member_param)
    return {"trend_member": m, "trend": trends_db.item_trend(session, m, item) if m else None,
            "fav_on": item.code in favorites_db.codes(session, m.id) if m else False}
