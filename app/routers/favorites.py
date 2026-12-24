"""收藏指标：点星标切换（HTMX 换掉星标本身；没有 JS 时普通表单提交后回到原页面）。"""
import json

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlmodel import Session

from app.db import get_session
from app.deps import render, require_user
from app.models import FamilyMember, User
from app.security import safe_next
from app.services import favorites_db, pipeline

router = APIRouter(prefix="/favorites", tags=["收藏的指标"])


@router.post("/toggle")
def toggle(request: Request, code: str = Form(""), member: str = Form(""), next: str = Form("/trends"),
           text: str = Form(""), user: User = Depends(require_user), session: Session = Depends(get_session)):
    m = session.get(FamilyMember, int(member)) if member.strip().isdigit() else None
    item = pipeline.find_item(session, code.strip(), user.id)
    if m is None or m.user_id != user.id or item is None:
        raise HTTPException(status_code=404, detail="没有这个指标或成员")
    on = favorites_db.toggle(session, user.id, m.id, item.id)
    if request.headers.get("HX-Request") != "true":
        return RedirectResponse(safe_next(next), status_code=303)
    resp = render(request, "_fav_star.html", session, user, fav_code=item.code, fav_name=item.name_cn,
                  fav_member=m.id, fav_on=on, fav_text=text == "1", fav_next=next)
    # 同一页上同一指标的其他星标（例如异常小结和全部指标表）由 favorite.js 跟着改
    resp.headers["HX-Trigger"] = json.dumps({"fav:changed": {"code": item.code, "on": on}})
    return resp
