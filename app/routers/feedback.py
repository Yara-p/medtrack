"""意见反馈：普通用户只看到留言表单；作者（.env 的 AUTHOR_USERNAME）打开同一页面看到统计图和全部留言。"""
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlmodel import Session, select

from app.config import settings
from app.db import get_session
from app.deps import render, require_user
from app.models import Feedback, User
from app.services import feedback as fsvc

router = APIRouter(prefix="/feedback", tags=["意见反馈"])


def _page(request, session, user, form, errors, sent=False, status_code=200):
    return render(request, "feedback.html", session, user, status_code=status_code, form=form, errors=errors,
                  sent=sent, features=fsvc.FEATURES, improve_options={**fsvc.FEATURES, **fsvc.IMPROVE_EXTRA},
                  max_message=fsvc.MAX_MESSAGE)


def _author_page(request, session, user):
    rows = session.exec(select(Feedback, User).join(User, Feedback.user_id == User.id)
                        .order_by(Feedback.created_at.desc())).all()
    entries = [{"fb": fb, "username": u.username, "favorites": fsvc.labels(fb.favorites),
                "improvements": fsvc.labels(fb.improvements)} for fb, u in rows]
    fav, imp = fsvc.tally([(fb.favorites, fb.improvements) for fb, _ in rows])
    return render(request, "feedback_all.html", session, user, entries=entries, fav_rows=fav, imp_rows=imp)


@router.get("")
def feedback_form(request: Request, msg: str = "", user: User = Depends(require_user),
                  session: Session = Depends(get_session)):
    if fsvc.is_author(user.username, settings.author_username):
        return _author_page(request, session, user)
    return _page(request, session, user, fsvc.FeedbackForm(), {}, sent=msg == "sent")


@router.post("")
async def feedback_submit(request: Request, user: User = Depends(require_user),
                          session: Session = Depends(get_session)):
    f = await request.form()
    strs = lambda k: [v for v in f.getlist(k) if isinstance(v, str)]  # noqa: E731
    msg = f.get("message", "")
    form, errors = fsvc.parse_feedback(strs("favorites"), strs("improvements"), msg if isinstance(msg, str) else "")
    if errors:
        return _page(request, session, user, form, errors, status_code=400)
    session.add(Feedback(user_id=user.id, favorites=form.favorites, improvements=form.improvements,
                         message=form.message))
    session.commit()
    return RedirectResponse("/feedback?msg=sent", status_code=303)


@router.get("/all")
def feedback_all(user: User = Depends(require_user)):
    """旧地址：作者转到 /feedback，其他人 404。"""
    if not fsvc.is_author(user.username, settings.author_username):
        raise HTTPException(status_code=404, detail="页面不存在")
    return RedirectResponse("/feedback", status_code=303)
