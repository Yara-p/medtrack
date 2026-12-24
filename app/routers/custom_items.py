"""核对页“修改”框里改、删自己新增的单位（自建项目）。字典单位不能改。返回 JSON，页面上的脚本更新下拉框。"""
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlmodel import Session

from app.db import get_session
from app.deps import require_user
from app.models import User
from app.services import custom_items_db as cdb

router = APIRouter(prefix="/my-units", tags=["我新增的单位"])


def _owned(session: Session, user: User, code: str):
    it = cdb.owned(session, user.id, code)
    if it is None:
        raise HTTPException(status_code=404)
    return it


@router.post("/{code}/edit")
async def edit_unit(code: str, request: Request, user: User = Depends(require_user),
                    session: Session = Depends(get_session)):
    it = _owned(session, user, code)
    f = await request.form()
    name, unit, ref = ("".join(str(f.get(k, "")).split()) for k in ("name", "unit", "ref"))
    error = cdb.update(session, user.id, it, name, unit, ref)
    if error:
        return JSONResponse({"error": error}, status_code=422)
    session.refresh(it)
    u = cdb.own_units(session, user.id)[code]
    return {"name": it.name_cn, "unit": it.std_unit, "ref": it.ref_text or "", "confirm": u.confirm}


@router.post("/{code}/delete")
def delete_unit(code: str, user: User = Depends(require_user), session: Session = Depends(get_session)):
    cdb.delete(session, user.id, _owned(session, user, code))
    return {"ok": True}
