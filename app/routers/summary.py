"""健康总结 /summary：一位成员在一段时间里哪些指标改善、待改善、持续异常、保持正常，附指标说明和改善建议。
分类由 services/summary.py 的规则算出（不交给模型）；“让医迹AI写一段总结”按钮才调用本地模型，结果不保存。"""
import json
from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, StreamingResponse
from sqlmodel import Session, select

from app.db import get_session
from app.deps import render, require_user
from app.models import FamilyMember, TestItemMaster, User
from app.services import assistant as asv
from app.services import assistant_llm, guidance, pipeline, trends_db
from app.services import summary as sm
from app.services.llm import LlmError

router = APIRouter(tags=["健康总结"])

ERROR_MARK = "\x1e"   # 流里出现它，后面是错误信息
CHECK_MARK = "\x1d"   # 回答结束后，后面是 JSON：{"unknown": [数据里没有的数字]}


def _build(session: Session, member: FamilyMember, period_key: Optional[str], start: Optional[str],
           end: Optional[str]):
    by_item, metas = trends_db.member_rows(session, member.id)
    period, error = sm.resolve_period(period_key, start, end, date.today())
    items = {it.code: it for it in session.exec(select(TestItemMaster).where(TestItemMaster.code.in_(list(by_item)))).all()} \
        if by_item else {}
    hin = {c for c, it in items.items() if it.high_is_normal}
    summary = sm.build_summary(by_item, metas, period, hin)
    notes = {}   # code → (含义, [建议])：只给需要关注的指标和异常的单次结果
    for c in summary.attention:
        it = items.get(c.code)
        if it is None:
            continue
        g = guidance.get(pipeline.DATA_DIR, c.code)
        steps = sm.pick_steps(g.steps, c.direction) if g else []
        notes[c.code] = {"meaning": sm.meaning(c.direction, it.high_meaning, it.low_meaning),
                         "steps": steps, "ai": it.explanation_source == "ai"}
    return by_item, period, error, summary, notes


@router.get("/summary", response_class=HTMLResponse)
def summary_page(request: Request, member: Optional[str] = Query(None), period: Optional[str] = Query(None),
                 start: Optional[str] = Query(None), end: Optional[str] = Query(None),
                 session: Session = Depends(get_session), user: User = Depends(require_user)):
    m = trends_db.pick_member(request, session, user, member)
    if m is None:
        return render(request, "summary.html", session, user, sum_member=None)
    by_item, per, error, summary, notes = _build(session, m, period, start, end)
    return render(request, "summary.html", session, user, sum_member=m, per=per, period_error=error,
                  summary=summary, notes=notes, kinds=sm.KINDS, years=sm.years_with_data(by_item),
                  has_data=bool(by_item), custom_start=start or per.start.isoformat(),
                  custom_end=end or per.end.isoformat())


@router.post("/summary/ai")
def summary_ai(request: Request, member: str = Form(""), period: str = Form(""), start: str = Form(""),
               end: str = Form(""), session: Session = Depends(get_session), user: User = Depends(require_user)):
    """让本地模型把代码算好的总结写成一段话（流式返回，不保存）。"""
    m = trends_db.pick_member(request, session, user, member)
    if m is None or str(m.id) != member.strip():
        raise HTTPException(status_code=404, detail="没有这个家庭成员")
    _, per, error, summary, notes = _build(session, m, period, start, end)
    if error or not any(summary.groups[k] for k in sm.SHOWN):
        raise HTTPException(status_code=400, detail="这段时间没有可以总结的结果")
    ctx = sm.ai_context(summary, asv.sex_age_text(m.gender.value, m.age_at(per.end)),
                        {c: (n["meaning"], [s.text for s in n["steps"]]) for c, n in notes.items()})
    msgs = sm.ai_messages(asv.SYSTEM_PROMPT, ctx, date.today())

    def stream():
        parts = []
        try:
            for piece in assistant_llm.stream_chat(msgs):
                if isinstance(piece, str):
                    parts.append(piece)
                    yield piece
        except LlmError as e:
            yield ERROR_MARK + str(e)
            return
        yield CHECK_MARK + json.dumps({"unknown": sm.unknown_numbers("".join(parts), ctx)}, ensure_ascii=False)

    headers = {"Cache-Control": "no-store", "X-Accel-Buffering": "no",
               "X-Busy": "1" if pipeline._lock.locked() else "0"}
    return StreamingResponse(stream(), media_type="text/plain; charset=utf-8", headers=headers)
