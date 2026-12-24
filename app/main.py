"""应用入口。

开发启动：uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
"""
from contextlib import asynccontextmanager
from urllib.parse import quote

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

from app.config import BASE_DIR, settings
from app.db import get_session, init_db
from app.deps import LoginRequired
from app.routers import (
    assistant, auth, bench, custom_items, favorites, feedback, home, imaging,
    items, manual, meds, members, pwa, reports, review, summary, trends,
)
from app.security import secret_key_problem, security_headers
from app.services.pipeline import recover_interrupted


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    if settings.public_mode:
        print("外网模式：" + ("注册需要邀请码" if settings.invite_code.strip() else "没有设 INVITE_CODE，不开放注册"))
        if settings.bench_mode:
            print("警告：外网模式下不应该开 BENCH_MODE")
    problem = secret_key_problem(settings.secret_key)
    if problem:
        print(f"警告：.env 里的{problem}，请改成一串随机字符（换了之后大家要重新登录一次）")
    n = recover_interrupted()
    if n:
        print(f"提示：{n} 份检查单的处理被服务重启中断，已标记为失败，可在页面上重新处理")
    yield


app = FastAPI(title=settings.app_name, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=BASE_DIR / "app" / "static"), name="static")
app.include_router(home.router)
app.include_router(pwa.router)
app.include_router(auth.router)
app.include_router(members.router)
app.include_router(meds.router)
app.include_router(custom_items.router)
app.include_router(items.router)
app.include_router(manual.router)  # 必须在 reports 之前：/reports/manual
app.include_router(reports.router)
app.include_router(review.router)
app.include_router(imaging.router)
app.include_router(trends.router)
app.include_router(summary.router)
app.include_router(favorites.router)
app.include_router(feedback.router)
app.include_router(assistant.router)
app.include_router(bench.router)  # 只在测试环境（BENCH_MODE=1）可用，否则 404


@app.middleware("http")
async def _security_headers(request: Request, call_next):
    resp = await call_next(request)
    for k, v in security_headers(settings.cookie_secure).items():
        resp.headers.setdefault(k, v)
    return resp


@app.exception_handler(LoginRequired)
async def _to_login(_request: Request, exc: LoginRequired):
    return RedirectResponse(f"/login?next={quote(exc.next_url)}", status_code=303)


@app.get("/healthz")
def healthz():
    return {"status": "ok"}
