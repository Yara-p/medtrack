"""首页和欢迎页。"""
from typing import Optional

from fastapi import APIRouter, Depends, Request
from sqlmodel import Session, func, select

from app.db import get_session
from app.deps import get_optional_user, list_members, pick_current_member, render
from app.models import Report, TestResult, User

router = APIRouter()


@router.get("/welcome")
def welcome(request: Request, user: Optional[User] = Depends(get_optional_user), session: Session = Depends(get_session)):
    """欢迎页：建站初衷和用法。没登录的人打开首页看到它；新注册的账户先来这里。"""
    return render(request, "welcome.html", session, user)


@router.get("/")
def index(request: Request, user: Optional[User] = Depends(get_optional_user), session: Session = Depends(get_session)):
    if user is None:
        return welcome(request, None, session)
    n_reports = session.exec(select(func.count()).select_from(Report).where(Report.user_id == user.id)).one()
    # 已识别指标：当前成员已确认入库的结果里出现过的不同项目数
    member = pick_current_member(request, list_members(session, user))
    n_items = session.exec(select(func.count(func.distinct(TestResult.item_id)))
                           .where(TestResult.member_id == member.id)).one() if member else 0
    return render(request, "index.html", session, user, report_count=n_reports, item_count=n_items)
