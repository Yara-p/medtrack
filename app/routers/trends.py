"""指标追踪：当前成员做过的全部指标，按分类分组（可以只看异常过的）；展开一个指标时载入它的趋势图和历次结果表。"""
from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from sqlmodel import Session

from app.db import get_session
from app.deps import render, require_user
from app.models import User
from app.services import favorites, favorites_db, imaging_db, meds, meds_db, pipeline, trends, trends_db

router = APIRouter(tags=["趋势"])


@router.get("/trends", response_class=HTMLResponse)
def trends_page(request: Request, abnormal: str = Query(""), fav: str = Query(""),
                member: Optional[str] = Query(None),
                session: Session = Depends(get_session), user: User = Depends(require_user)):
    m = trends_db.pick_member(request, session, user, member)
    only_abnormal = abnormal == "1"
    by_item, metas = trends_db.member_rows(session, m.id) if m else ({}, {})
    fav_codes = favorites_db.codes(session, m.id if m else None)
    only_fav = favorites.show_only_favorites(fav)
    groups = trends.overview(by_item, metas, only_abnormal, fav_codes if only_fav else None)
    # 收藏了但还没有已入库结果的指标：在“只看收藏”下列出，链接到说明页
    fav_waiting = [it for it in favorites_db.items(session, m.id) if it.code not in by_item] if m and only_fav else []
    return render(request, "trends.html", session, user, trend_member=m, groups=groups,
                  total=len(by_item), only_abnormal=only_abnormal, only_fav=only_fav, fav_codes=fav_codes,
                  fav_count=len(fav_codes), fav_waiting=fav_waiting,
                  ongoing_meds=meds.ongoing(meds_db.member_meds(session, m.id)) if m else [],
                  imaging_total=imaging_db.count_for_member(session, m.id if m else None))


@router.get("/trends/item/{code}", response_class=HTMLResponse)
def trend_item(code: str, request: Request, member: Optional[str] = Query(None),
               session: Session = Depends(get_session), user: User = Depends(require_user)):
    """指标追踪页展开一个指标时由 HTMX 载入：趋势图 + 历次结果表。"""
    item = pipeline.find_item(session, code, user.id)
    m = trends_db.pick_member(request, session, user, member)
    trend = trends_db.item_trend(session, m, item) if item and m else None
    if trend is None:
        raise HTTPException(status_code=404, detail="没有这个指标的结果")
    return render(request, "_trend_item.html", session, user, item=item, trend=trend, trend_member=m, compact=True)


@router.get("/trends/share", response_class=HTMLResponse)
def share_page(request: Request, abnormal: str = Query(""), fav: str = Query(""),
               member: Optional[str] = Query(None),
               session: Session = Depends(get_session), user: User = Depends(require_user)):
    """分享 PDF：当前账号的一位成员、按指标追踪页的筛选，全部指标的趋势图 + 历次结果 + 用药；
    页面上可以勾掉姓名等个人信息，PDF 在浏览器里生成（static/share.js），不经过服务器。"""
    m = trends_db.pick_member(request, session, user, member)  # 只会是本账号的成员
    if m is None:
        raise HTTPException(status_code=404, detail="还没有家庭成员")
    only_abnormal, only_fav = abnormal == "1", favorites.show_only_favorites(fav)
    by_item, metas = trends_db.member_rows(session, m.id)
    fav_codes = favorites_db.codes(session, m.id) if only_fav else None
    groups = trends.overview(by_item, metas, only_abnormal, fav_codes)
    med_list, events = meds_db.member_meds(session, m.id), meds_db.member_events(session, m.id)
    sections = []
    for name, rows in groups:
        entries = []
        for s in rows:
            data = trends.item_trend_data(by_item[s.code], metas[s.code].std_unit)
            if data["chart"]:
                data["chart"].update(meds.chart_marks(med_list, events, data["chart"]["xmin"], data["chart"]["xmax"]))
            entries.append((s, data))
        sections.append((name, entries))
    since = trends.first_day(by_item, [s.code for _, rows in groups for s in rows])
    return render(request, "share.html", session, user, trend_member=m, sections=sections,
                  filter_label=trends.share_filter_label(only_abnormal, only_fav),
                  share_meds=meds.share_meds(med_list, since), filename=trends.share_filename(date.today()),
                  back="/trends?member=" + str(m.id) + ("&abnormal=1" if only_abnormal else "") + ("&fav=1" if only_fav else ""))
