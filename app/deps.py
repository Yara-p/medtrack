"""请求依赖：当前登录用户、当前查看的家庭成员，以及带页头信息的页面渲染。"""
from datetime import date
from typing import Optional

from fastapi import Depends, Request
from sqlmodel import Session, select

from app.db import get_session
from app.models import FamilyMember, User
from app.security import MEMBER_COOKIE, SESSION_COOKIE, read_session_token
from app.templating import templates


class LoginRequired(Exception):
    def __init__(self, next_url: str):
        self.next_url = next_url


def get_optional_user(request: Request, session: Session = Depends(get_session)) -> Optional[User]:
    token = request.cookies.get(SESSION_COOKIE)
    user_id = read_session_token(token) if token else None
    return session.get(User, user_id) if user_id is not None else None


def require_user(request: Request, user: Optional[User] = Depends(get_optional_user)) -> User:
    if user is None:
        raise LoginRequired(request.url.path)
    return user


def list_members(session: Session, user: User) -> list[FamilyMember]:
    return list(session.exec(
        select(FamilyMember).where(FamilyMember.user_id == user.id).order_by(FamilyMember.id)).all())


def pick_current_member(request: Request, members: list[FamilyMember]) -> Optional[FamilyMember]:
    """Cookie 里记录的成员；无效或未设置时取第一位。"""
    raw = request.cookies.get(MEMBER_COOKIE, "")
    for m in members:
        if str(m.id) == raw:
            return m
    return members[0] if members else None


def render(request: Request, name: str, session: Session, user: Optional[User],
           status_code: int = 200, **ctx):
    members = list_members(session, user) if user else []
    ctx.update(current_user=user, members=members,
               current_member=pick_current_member(request, members), today=date.today())
    return templates.TemplateResponse(request, name, ctx, status_code=status_code)
