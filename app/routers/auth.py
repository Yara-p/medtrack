"""注册、登录、退出。"""
from typing import Optional

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlmodel import Session, select

from app.db import get_session
from app.deps import get_optional_user, render
from app.models import User
from app.security import (MEMBER_COOKIE, cookie_opts, SESSION_COOKIE, SESSION_MAX_AGE, hash_password,
                          make_session_token, safe_next, verify_password)
from app.config import settings
from app.services.accounts import invite_ok, registration_mode, validate_registration
from app.services.ratelimit import FailureLimiter, wait_text

router = APIRouter(tags=["账户"])


# 外网访问时防猜密码：同一 IP 或同一用户名 15 分钟内失败 8 次就暂时锁住；邀请码同一 IP 错 5 次锁住
login_limiter = FailureLimiter(max_failures=8)
invite_limiter = FailureLimiter(max_failures=5)


def _ip(request: Request) -> str:
    # 外网模式下 uvicorn 带 --proxy-headers，这里就是 Tailscale 转发来的真实访客 IP
    return "ip:" + (request.client.host if request.client else "?")


def _reg_mode() -> str:
    return registration_mode(settings.invite_code, settings.public_mode)


WELCOME_COOKIE = "mt_welcome"  # 登录 / 注册后下一页播放一次欢迎特效（static/welcome.js 读到后马上删掉）


def _login_response(user: User, next_url: str, welcome: str = "back") -> RedirectResponse:
    resp = RedirectResponse(safe_next(next_url), status_code=303)
    resp.set_cookie(SESSION_COOKIE, make_session_token(user.id), max_age=SESSION_MAX_AGE,
                    **cookie_opts())
    resp.set_cookie(WELCOME_COOKIE, welcome, max_age=60, **cookie_opts(httponly=False))  # 只是“播不播特效”，不含任何个人信息
    return resp


@router.get("/login")
def login_page(request: Request, next: str = "/", session: Session = Depends(get_session),
               user: Optional[User] = Depends(get_optional_user)):
    if user:
        return RedirectResponse(safe_next(next), status_code=303)
    return render(request, "login.html", session, None, next=next, username="", error="")


@router.post("/login")
def login(request: Request, username: str = Form(""), password: str = Form(""),
          next: str = Form("/"), session: Session = Depends(get_session)):
    keys = (_ip(request), "user:" + username.strip())
    wait = login_limiter.wait_seconds(*keys)
    if wait:
        return render(request, "login.html", session, None, status_code=429,
                      next=next, username=username, error=wait_text(wait))
    user = session.exec(select(User).where(User.username == username.strip())).first()
    if user is None or not verify_password(password, user.password_hash):
        login_limiter.fail(*keys)
        return render(request, "login.html", session, None, status_code=400,
                      next=next, username=username, error="用户名或密码不正确")
    login_limiter.reset("user:" + username.strip())
    return _login_response(user, next)


@router.get("/register")
def register_page(request: Request, session: Session = Depends(get_session),
                  user: Optional[User] = Depends(get_optional_user)):
    if user:
        return RedirectResponse("/", status_code=303)
    return render(request, "register.html", session, None, username="", errors={}, reg_mode=_reg_mode())


@router.post("/register")
def register(request: Request, username: str = Form(""), password: str = Form(""),
             confirm: str = Form(""), invite: str = Form(""), session: Session = Depends(get_session)):
    mode = _reg_mode()
    if mode == "closed":
        return render(request, "register.html", session, None, status_code=403,
                      username=username, errors={}, reg_mode=mode)
    if mode == "invite":
        wait = invite_limiter.wait_seconds(_ip(request))
        if wait:
            return render(request, "register.html", session, None, status_code=429,
                          username=username, errors={"invite": wait_text(wait)}, reg_mode=mode)
        if not invite_ok(invite, settings.invite_code):
            invite_limiter.fail(_ip(request))
            return render(request, "register.html", session, None, status_code=400,
                          username=username, errors={"invite": "邀请码不对，请向家人要一下"}, reg_mode=mode)
    errors = validate_registration(username, password, confirm)
    name = username.strip()
    if not errors and session.exec(select(User).where(User.username == name)).first():
        errors["username"] = "这个用户名已被使用"
    if errors:
        return render(request, "register.html", session, None, status_code=400,
                      username=username, errors=errors, reg_mode=mode)
    user = User(username=name, password_hash=hash_password(password))
    session.add(user)
    session.commit()
    session.refresh(user)
    return _login_response(user, "/welcome", welcome="new")


@router.post("/logout")
def logout():
    resp = RedirectResponse("/login", status_code=303)
    resp.delete_cookie(SESSION_COOKIE)
    resp.delete_cookie(MEMBER_COOKIE)
    return resp
