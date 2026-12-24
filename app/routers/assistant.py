"""健康助手：本地模型（Ollama）回答健康问题，可以用“＋”带入一位家人的已确认结果。"""
import json
import logging
import threading
import time
from typing import Optional
from datetime import date

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, StreamingResponse
from sqlmodel import Session, func, select

from app.config import settings
from app.db import engine, get_session
from app.deps import list_members, pick_current_member, render, require_user
from app.models import AssistantChat, AssistantMessage, TestResult, User
from app.models import Feedback, FamilyMember, HealthEvent, Medication
from app.services import assistant as asv
from app.services import assistant_actions as acts
from app.services import assistant_edits as edits
from app.services import feedback as fsvc
from app.services import imaging_db, meds, meds_db
from app.services.accounts import holder_name, parse_member_form
from app.services import assistant_db as adb
from app.services import assistant_llm, pipeline
from app.services import llm
from app.services.llm import LlmError

router = APIRouter(prefix="/assistant", tags=["健康助手"])
log = logging.getLogger(__name__)

ERROR_MARK = "\x1e"       # 流里出现它，后面是错误信息（页面显示成提示，不当回答）
ACTION_MARK = "\x1d"      # 流的最后出现它，后面是 JSON：{id, action}（代用户操作的待确认卡片）
CODE_MODEL = "code"       # 不经过模型、由代码写的回答（对话里确认/取消卡片）：不加“AI 生成”的提示
_replying_lock = threading.Lock()   # 保护 _runs（正在生成的回答，见 _Run）


def _is_replying(chat_id: int) -> bool:
    return chat_id in _runs


def _alerts(items) -> list[dict]:
    return [{"title": a.title, "text": a.text} for a in items]


def _page(request: Request, session: Session, user: User, chat=None, embed: bool = False):
    members = list_members(session, user)
    counts = dict(session.exec(select(TestResult.member_id, func.count())
                               .where(TestResult.member_id.in_([m.id for m in members]))
                               .group_by(TestResult.member_id)).all()) if members else {}
    for m in members:  # 只有影像检查（B 超、CT…）的成员也算有结果
        counts[m.id] = counts.get(m.id, 0) + imaging_db.count_for_member(session, m.id)
    current = pick_current_member(request, members)
    msgs = adb.messages(session, chat.id) if chat else []
    links: dict[str, str] = {}
    member_of_link: dict[str, int] = {}
    for m in msgs:
        if m.attach:
            for name, code in (m.attach.get("links") or {}).items():
                links[name] = code
                member_of_link[name] = m.attach.get("member_id")
    return render(request, "assistant.html", session, user, chat=chat, chat_messages=msgs,
                  chats=adb.list_chats(session, user),
                  pick_members=[{"id": m.id, "name": m.name, "count": counts.get(m.id, 0)} for m in members],
                  default_member=current.id if current else None, scopes=asv.SCOPES,
                  # 放进 <script type="application/json">：把 "</" 转义，名称里有 </script> 也不会断开
                  links_json=json.dumps({n: [c, member_of_link.get(n)] for n, c in links.items()},
                                        ensure_ascii=False).replace("</", "<\\/"),
                  pending=bool(msgs) and msgs[-1].role == "user", model=assistant_llm.model_name(),
                  max_question=asv.MAX_QUESTION, relations=acts.RELATION_CHOICES,
                  embed=embed)  # embed：其他页面右下角小窗里的版本（iframe，没有页头页脚）


@router.get("")
def assistant_home(request: Request, embed: str = "", user: User = Depends(require_user),
                   session: Session = Depends(get_session)):
    return _page(request, session, user, embed=embed == "1")


@router.get("/c/{chat_id}")
def assistant_chat(chat_id: int, request: Request, embed: str = "", user: User = Depends(require_user),
                   session: Session = Depends(get_session)):
    chat = adb.owned_chat(session, user, chat_id)
    if chat is None:
        raise HTTPException(status_code=404, detail="对话不存在")
    return _page(request, session, user, chat, embed=embed == "1")


@router.get("/attach")
def attach_preview(member: str = "", scope: str = "latest", abnormal: str = "", user: User = Depends(require_user),
                   session: Session = Depends(get_session)):
    """“＋”里选好后先看一眼：带入几项、有没有问题。不保存。"""
    m = adb.owned_member(session, user, member)
    if m is None:
        return JSONResponse({"ok": False, "error": "请选择家庭成员"})
    att = adb.attachment(session, m, scope, abnormal == "1", date.today())
    if att.error:
        return JSONResponse({"ok": False, "error": att.error})
    return {"ok": True, "label": asv.attach_label(m.name, scope, att.n_items, abnormal == "1", att.n_imaging),
            "n_items": att.n_items, "n_abnormal": att.n_abnormal,
            "n_meds": att.n_meds, "n_imaging": att.n_imaging}


@router.post("/send")
async def send(request: Request, user: User = Depends(require_user), session: Session = Depends(get_session)):
    try:
        data = await request.json()
    except ValueError:
        data = {}
    question = str(data.get("text") or "").strip()
    if not question:
        return JSONResponse({"error": "请输入问题"}, status_code=400)
    if len(question) > asv.MAX_QUESTION:
        return JSONResponse({"error": f"问题太长了（最多 {asv.MAX_QUESTION} 字）"}, status_code=400)

    chat = None
    if data.get("chat_id"):
        try:
            chat = adb.owned_chat(session, user, int(data["chat_id"]))
        except (TypeError, ValueError):
            chat = None
        if chat is None:
            return JSONResponse({"error": "对话不存在，请刷新页面"}, status_code=404)
        if _is_replying(chat.id):
            return JSONResponse({"error": "上一个问题还在回答中，请稍等"}, status_code=409)

    attach = context = None
    alerts = asv.symptom_alerts(question)
    att_req = data.get("attach") or None
    if att_req:
        m = adb.owned_member(session, user, att_req.get("member"))
        if m is None:
            return JSONResponse({"error": "请重新选择家庭成员"}, status_code=400)
        scope, only_bad = str(att_req.get("scope") or ""), bool(att_req.get("abnormal"))
        att = adb.attachment(session, m, scope, only_bad, date.today())
        if att.error:
            return JSONResponse({"error": att.error}, status_code=400)
        context = att.text
        links = adb.links(att.lines)
        attach = {"member_id": m.id, "scope": scope, "only_abnormal": only_bad, "links": links,
                  "label": asv.attach_label(m.name, scope, att.n_items, only_bad, att.n_imaging)}
        alerts = asv.value_alerts(att.lines, adb.std_units(session, sorted({r.code for r in att.lines}))) + alerts

    prior = adb.turns(adb.messages(session, chat.id)) if chat else []
    if asv.chat_chars(prior) + len(question) + len(context or "") > settings.assistant_max_chat_chars:
        return JSONResponse({"error": "这个对话已经很长了，本机模型记不住这么多内容，请点“新对话”重新开始"},
                            status_code=400)

    if chat is None:
        chat = AssistantChat(user_id=user.id, title=asv.chat_title(question))
        session.add(chat)
        session.flush()
    adb.touch(chat)
    msg = AssistantMessage(chat_id=chat.id, role="user", content=question, attach=attach, context_text=context,
                           alerts=_alerts(alerts) or None)
    session.add(msg)
    session.commit()
    return {"chat_id": chat.id, "url": f"/assistant/c/{chat.id}", "alerts": _alerts(alerts),
            "attach_label": attach["label"] if attach else None,
            "links": {n: [c, attach["member_id"]] for n, c in attach["links"].items()} if attach else {}}


def _member_infos(s: Session, user_id: int) -> list[acts.MemberInfo]:
    rows = s.exec(select(FamilyMember).where(FamilyMember.user_id == user_id).order_by(FamilyMember.id)).all()
    return [acts.MemberInfo(m.id, m.name, m.gender.value if m.gender else None, m.relation) for m in rows]


def _f(v) -> str:
    return "" if v is None else (v.isoformat() if hasattr(v, "isoformat") else f"{v:g}" if isinstance(v, float) else str(v))


def _member_rec(m: FamilyMember) -> edits.MemberRec:
    return edits.MemberRec(m.id, m.name, m.gender.value if m.gender else "", _f(m.birth_date), m.relation or "",
                           _f(m.height_cm), _f(m.weight_kg))


def _med_rec(x: Medication) -> edits.MedRec:
    return edits.MedRec(x.id, x.member_id, x.name, _f(x.dose), x.dose_unit or "", _f(x.start_date), _f(x.end_date),
                        x.stop_reason or "")


def _event_rec(e: HealthEvent) -> edits.EventRec:
    return edits.EventRec(e.id, e.member_id, e.title, e.kind, _f(e.event_date), e.note or "")


def _records(s: Session, user_id: int) -> edits.Records:
    """修改类卡片要在账户现有的记录里找改哪一条（“改前”也取自这里）。"""
    return edits.Records(
        members=[_member_rec(m) for m in s.exec(select(FamilyMember).where(FamilyMember.user_id == user_id)
                                                .order_by(FamilyMember.id)).all()],
        meds=[_med_rec(x) for x in s.exec(select(Medication).where(Medication.user_id == user_id)
                                          .order_by(Medication.start_date.desc())).all()],
        events=[_event_rec(e) for e in s.exec(select(HealthEvent).where(HealthEvent.user_id == user_id)
                                              .order_by(HealthEvent.event_date.desc())).all()])


def _save_reply(chat_id: int, text: str, error: Optional[str], action: Optional[dict], started: float,
                model: Optional[str] = None) -> Optional[int]:
    with Session(engine) as s:
        chat = s.get(AssistantChat, chat_id)
        if chat is None:
            return None
        if action:   # 新卡片出来后，这个对话里还没确认的旧卡片作废（用户补充信息后模型会重新生成完整的一张）
            for old in adb.messages(s, chat_id):
                if old.action and old.action.get("status") == "draft":
                    old.action = {**old.action, "status": "replaced"}
                    s.add(old)
        msg = AssistantMessage(chat_id=chat_id, role="assistant", content=text if not error else error,
                               error=bool(error), action=action, model=model or assistant_llm.model_name(),
                               seconds=round(time.monotonic() - started, 1))
        s.add(msg)
        adb.touch(chat)
        s.add(chat)
        s.commit()
        return msg.id


# —— 回答在后台线程里生成，不跟着网页连接走（2026-11-26）：小窗换页面时 iframe 会重新加载，
#    新页面接上同一个回答从头显示，回答不会被截断。服务器重启时只能保存已经写出的部分。——
class _Run:
    def __init__(self) -> None:
        self.parts: list[str] = []
        self.done = False
        self.cond = threading.Condition()
        self.started = time.monotonic()
        self.busy = pipeline._lock.locked()

    def put(self, piece: str) -> None:
        with self.cond:
            self.parts.append(piece)
            self.cond.notify_all()

    def finish(self) -> None:
        with self.cond:
            self.done = True
            self.cond.notify_all()

    def follow(self):
        """从头逐段返回（后来接上的页面也能看到前面已经写出的部分）。"""
        i = 0
        while True:
            with self.cond:
                while i >= len(self.parts) and not self.done:
                    self.cond.wait(timeout=1)
                chunk, i, done = "".join(self.parts[i:]), len(self.parts), self.done
            if chunk:
                yield chunk
            if done and i >= len(self.parts):
                return


_runs: dict[int, _Run] = {}


def _code_reply(run: _Run, chat_id: int, text: str, update: Optional[dict] = None) -> None:
    """不经过模型的回答（对话里确认 / 取消卡片）：一句话 + 更新了的卡片。"""
    msg_id = _save_reply(chat_id, text, None, None, run.started, model=CODE_MODEL)
    run.put(text)
    run.put(ACTION_MARK + json.dumps({"id": msg_id, "code": True, "update": update}, ensure_ascii=False))


def _card_said(msgs: list[AssistantMessage]) -> tuple[Optional[AssistantMessage], list[str]]:
    """还在等确认的最近一张卡片（消息），以及它之后用户说的话。"""
    for i in range(len(msgs) - 1, -1, -1):
        m = msgs[i]
        if m.role == "assistant" and not m.error and m.action:
            if m.action.get("status") != "draft":
                return None, []
            return m, [x.content for x in msgs[i + 1:] if x.role == "user"]
    return None, []


def _work(chat_id: int, user_id: int, username: str, run: _Run) -> None:
    """生成一条回答。顺序：
    1. 有卡片在等确认：对话里说“确认/好的” → 直接按确认处理；“取消” → 取消；其他话先用结构化输出更新卡片。
    2. 用户明确要求添加/修改（detect_kind）→ 直接用结构化输出生成卡片，不先流式回答。
    3. 其他：流式回答（模型可以调用工具出卡片）。"""
    parts: list[str] = []
    error = None
    saved = False
    today = date.today()
    try:
        with Session(engine) as s:
            msgs = adb.messages(s, chat_id)
            turns = adb.turns(msgs)
            members = _member_infos(s, user_id)
            records = _records(s, user_id)
            card_msg, said = _card_said(msgs)
            user = s.get(User, user_id)
            holder = _holder(members, username)
            records.holder = holder
            last = turns[-1].content if turns and turns[-1].role == "user" else ""
            if card_msg is not None and said and (acts.is_confirm(last) or acts.is_cancel(last)):
                act = dict(card_msg.action)
                if act.get("dup") and not acts.is_cancel(last):
                    # 重名卡片上说“要 / 好的 / 编辑”：变成修改这位家人的卡片（和点“编辑”一样）
                    new = acts.dup_to_edit(act, records, today)
                    if new is not None:
                        card_msg.action = new
                        s.add(card_msg)
                        s.commit()
                        _code_reply(run, chat_id, "好的，修改这位家人的信息：", {"id": card_msg.id, "action": new})
                        saved = True
                        return
                if acts.is_cancel(last):
                    act["status"] = "cancelled"
                    err = None
                else:
                    err = _do_confirm(s, user, act)
                if err:
                    s.rollback()
                    _code_reply(run, chat_id, "还不能保存：" + err, {"id": card_msg.id, "action": card_msg.action,
                                                                   "error": err})
                else:
                    card_msg.action = act
                    s.add(card_msg)
                    s.commit()
                    _code_reply(run, chat_id, _done_text(act), {"id": card_msg.id, "action": act})
                saved = True
                return
        members_text = acts.members_prompt(members, holder)
        # 添加家人时不给模型看已有成员名单：实测它会把已有成员和账户主人当成新家人填进卡片
        no_list = lambda kind: "" if kind == "members" else members_text   # noqa: E731
        user_text = "\n".join(t.content for t in turns if t.role == "user")
        action = None
        if card_msg is not None and said:
            draft = card_msg.action
            try:
                out = llm.chat_json(*acts.update_request(draft, said, no_list(draft.get("type")), today), **_llm_opts())
                out = acts.keep_target(draft, out, said, records)   # 修改卡片：不让模型换要改的人 / 药 / 事件
                new = acts.guard_update(acts.build_action(acts.tool_name(draft), out, members, today, records, holder,
                                                          "\n".join(said)), draft, said)
                new = acts.only_said_members(new, user_text, today)
                action = None if acts.same_card(new, draft) else new
            except LlmError:
                action = None
        # 用户说了要添加/修改（可能是前几句说的，信息分几句才说完）→ 把这几句合起来直接取卡片
        kind, intent_said = acts.pending_intent(turns) if last and action is None else (None, [])
        if kind:
            joined = "\n".join(intent_said)
            try:
                out = llm.chat_json(*acts.extract_request(kind, joined, no_list(kind), today), **_llm_opts())
                action = acts.build_action(acts.tool_name({"type": kind}), out, members, today, records, holder, joined)
                # 修改卡片找不到要改的记录时不显示（多半是普通问题里碰巧有“改成”这类词）
                if action and action["type"] in ("edit_member", "edit_med", "edit_event") and not action.get("target_id"):
                    action = None
            except LlmError:
                action = None
            action = acts.only_said_members(action, user_text, today)
            if action is None and kind in ("members", "meds", "events") and len(intent_said) == 1:
                # 刚说要添加、还没说是谁 / 什么药：代码直接问（之后几句会和这句合起来出卡片）
                _code_reply(run, chat_id, acts.ask_first(kind, holder))
                saved = True
                return
        if action is None:
            calls: list[assistant_llm.ToolCall] = []
            msgs_llm = asv.build_messages(turns, today, members_text)
            try:
                for piece in assistant_llm.stream_chat(msgs_llm, tools=acts.TOOLS):
                    if isinstance(piece, assistant_llm.ToolCall):
                        calls.append(piece)
                        continue
                    parts.append(piece)
                    run.put(piece)
            except LlmError as e:
                error = str(e)
                run.put(ERROR_MARK + error)
            if not error and calls:
                # 一次只处理最后一个能用的工具调用（模型偶尔重复调用同一个）
                pending = card_msg.action if card_msg is not None else {}
                action = next((a for a in (acts.build_action(
                    c.name, acts.keep_target(pending, c.args, said, records) if acts.TOOL_TYPES.get(c.name) == pending.get("type")
                    else c.args, members, today, records, holder, last) for c in reversed(calls)) if a), None)
            if not error and not acts.only_said_members(action, user_text, today) and acts.claims_saved("".join(parts)):
                # 模型说“已添加/已保存”，其实这一轮什么都没写（实测）：后面补一句提示
                parts.append(acts.CLAIM_NOTE)
                run.put(acts.CLAIM_NOTE)
        action = acts.mark_duplicates(acts.only_said_members(action, user_text, today), records)
        keep_text = False
        if not action and not error and card_msg is not None and (card_msg.action or {}).get("status") == "draft":
            # 还有卡片在等确认、这次只用文字回答：回答后面再带上这张卡片（2026-11-26 用户要求：必要信息给了以后，
            # 每次回答都有“确认提交”按钮）。旧的那张随之隐藏（_save_reply 标成 replaced）
            action = acts.mark_duplicates(json.loads(json.dumps(card_msg.action)), records)
            keep_text = True
        if action:
            # 新出卡片时不保存（页面也不再显示）模型自己写的那段话：它常把卡片内容再写一遍甚至写成表格；
            # 重新带上旧卡片时文字照常保留
            text = "".join(parts).strip() if keep_text else ""
            msg_id = _save_reply(chat_id, text, None, action, run.started)
            saved = True
            run.put(ACTION_MARK + json.dumps({"id": msg_id, "action": action, "keep": keep_text}, ensure_ascii=False))
    except Exception as e:   # 不让后台线程悄悄死掉：页面显示错误，问题也不会一直挂着
        log.exception("健康助手回答失败")
        if not saved and error is None:
            error = "回答失败，请重试"
            run.put(ERROR_MARK + error)
    finally:
        text = "".join(parts).strip()
        if not saved and (text or error):
            _save_reply(chat_id, text, error, None, run.started)
        with _replying_lock:
            _runs.pop(chat_id, None)
        run.finish()


def _llm_opts() -> dict:
    # 和流式回答用同样的 num_ctx 和模型：Ollama 换一次 num_ctx 就重新加载模型（实测每次约 8 秒）
    return {"num_ctx": settings.assistant_num_ctx, "model": assistant_llm.model_name()}


def _holder(members: list[acts.MemberInfo], username: str) -> str:
    return holder_name([(m.name, m.relation) for m in members], username)


def _done_text(act: dict) -> str:
    if act.get("status") == "cancelled":
        return "好的，已取消，没有保存。"
    names = "、".join(d.get("label", "") for d in act.get("done") or [] if d.get("label"))
    if act.get("done_text"):
        return (act["done_text"].rstrip("：:") + (f"：{names}" if names else "") + "。").replace("！。", "！")
    head = "已添加到家庭成员" if act["type"] == "members" else "已记录"
    return f"好的，{head}：{names}。" if names else f"好的，{head}。"


@router.post("/c/{chat_id}/reply")
def reply(chat_id: int, user: User = Depends(require_user), session: Session = Depends(get_session)):
    """开始回答，或接上正在进行的回答（换页面后小窗重新加载时）。"""
    chat = adb.owned_chat(session, user, chat_id)
    if chat is None:
        raise HTTPException(status_code=404, detail="对话不存在")
    with _replying_lock:
        run = _runs.get(chat_id)
        if run is None:
            msgs = adb.messages(session, chat_id)
            if not msgs or msgs[-1].role != "user":
                # 页面打开时还在回答、现在已经答完：让页面刷新显示
                return JSONResponse({"error": "没有需要回答的问题", "answered": True}, status_code=409)
            run = _runs[chat_id] = _Run()
            threading.Thread(target=_work, args=(chat_id, user.id, user.username, run), daemon=True,
                             name=f"assistant-{chat_id}").start()
    headers = {"Cache-Control": "no-store", "X-Accel-Buffering": "no",
               "X-Busy": "1" if run.busy else "0"}  # 正在识别检查单：回答会更慢
    return StreamingResponse(run.follow(), media_type="text/plain; charset=utf-8", headers=headers)


def _owned_card(session: Session, user: User, msg_id: int) -> AssistantMessage:
    msg = session.get(AssistantMessage, msg_id)
    if msg is None or not msg.action or adb.owned_chat(session, user, msg.chat_id) is None:
        raise HTTPException(status_code=404, detail="卡片不存在")
    return msg


@router.post("/m/{msg_id}/set")
async def set_field(msg_id: int, request: Request, user: User = Depends(require_user),
                    session: Session = Depends(get_session)):
    """卡片上的按钮 / 下拉 / 日期框：改一个字段，不经过模型；仍要点“确认”才保存。"""
    msg = _owned_card(session, user, msg_id)
    try:
        data = await request.json()
    except ValueError:
        data = {}
    act = json.loads(json.dumps(msg.action))   # 深拷贝：JSON 列要整体换掉才会保存
    try:
        index = int(data.get("index") or 0)
    except (TypeError, ValueError):
        index = -1
    err = acts.set_field(act, index, str(data.get("field") or ""), str(data.get("value") or ""), date.today())
    if not err:   # 改了家人或日期后重新查一次重复（_records 里是账户现有的记录）
        records = _records(session, user.id)
        records.holder = act.get("holder") or "你"
        acts.mark_duplicates(act, records)
    if err:
        return JSONResponse({"ok": False, "error": err, "action": msg.action}, status_code=400)
    msg.action = act
    session.add(msg)
    session.commit()
    return {"ok": True, "action": act}


@router.post("/m/{msg_id}/action")
async def action(msg_id: int, request: Request, user: User = Depends(require_user),
                 session: Session = Depends(get_session)):
    """卡片上的“确认”/“取消”。确认时用网页表单相同的校验，通过才写入；有错就把错误还给卡片。"""
    msg = _owned_card(session, user, msg_id)
    act = dict(msg.action)
    if act.get("status") != "draft":
        return JSONResponse({"ok": False, "error": "这张卡片已经处理过了", "action": act}, status_code=409)
    try:
        data = await request.json()
    except ValueError:
        data = {}
    if data.get("op") == "cancel":
        act["status"] = "cancelled"
    elif act.get("dup"):   # 重名卡片的“编辑”：变成修改这位家人的卡片（还没写入，修改卡片上再确认）
        records = _records(session, user.id)
        records.holder = act.get("holder") or "你"
        new = acts.dup_to_edit(act, records, date.today())
        if new is None:
            return JSONResponse({"ok": False, "error": "没有找到这位家人", "action": act}, status_code=400)
        act = new
    else:
        error = _do_confirm(session, user, act)
        if error:
            session.rollback()
            return JSONResponse({"ok": False, "error": error, "action": msg.action}, status_code=400)
    msg.action = act
    session.add(msg)
    session.commit()
    return {"ok": True, "action": act}


def _do_confirm(session: Session, user: User, act: dict) -> Optional[str]:
    """确认一张卡片（按钮或对话里说“确认”）：用网页表单相同的校验，通过才加进 session（调用方提交）。
    成功时把 act 改成 done 并返回 None；有错返回一句话（act 的内容不变）。"""
    if act["type"] in edits.EDIT_TYPES:
        return _confirm_edit(session, user, act)
    # 卡片上的内容（模型填的 + 按钮选的 + 对话里补充的）就是要确认的内容
    items = [dict(x) for x in (act.get("items") or []) if isinstance(x, dict)][:acts.MAX_ITEMS]
    if not items:
        return "卡片里没有内容"
    member = None
    if act["type"] != "members":
        member = adb.owned_member(session, user, act.get("member_id"))
    today = date.today()
    # 和已有记录重复的不写入（2026-11-26 用户要求：家人同名就算重复，不论性别），请用户在对话里改
    check = acts.duplicate_lines({**act, "items": items, "member_id": member.id if member else None},
                                 _records(session, user.id))
    if check:
        return "；".join(check) + "，不能重复添加。请在对话里告诉我要改成什么。"
    parsed, errors = acts.validate(act["type"], items, member.id if member else None, today)
    if any(errors):
        return acts.error_text(act["type"], items, errors)
    done = []
    if act["type"] == "members":
        for f in parsed:
            session.add(FamilyMember(user_id=user.id, name=f.name, gender=f.gender, birth_date=f.birth_date,
                                     relation=f.relation or None, height_cm=f.height_cm, weight_kg=f.weight_kg))
            done.append({"label": f.name, "href": "/members"})
    elif act["type"] == "meds":
        for f in parsed:
            session.add(Medication(user_id=user.id, member_id=member.id, name=f.name, dose=f.dose,
                                   dose_unit=f.dose_unit if f.dose is not None else None,
                                   start_date=f.start_date, end_date=f.end_date))
            done.append({"label": f.name, "href": f"/meds?member={member.id}"})
    else:
        for f in parsed:
            session.add(HealthEvent(user_id=user.id, member_id=member.id, event_date=f.event_date, kind=f.kind,
                                    title=f.title, note=f.note or None))
            done.append({"label": f.title, "href": f"/meds?member={member.id}"})
    act["items"] = items
    act["member_id"] = member.id if member else None
    act["status"] = "done"
    act["done"] = done
    return None


_EDIT_LABEL = {"name": "姓名", "gender": "性别", "birth_date": "出生日期", "relation": "关系", "height": "身高",
               "weight": "体重", "dose": "用量", "start": "日期", "end": "停药日期", "stop_reason": "停药原因",
               "title": "名称", "date": "日期", "note": "备注", "form": ""}


def _edit_error(errors: dict) -> str:
    parts = [f"{_EDIT_LABEL.get(k, '')}{'：' if _EDIT_LABEL.get(k) else ''}{v}" for k, v in errors.items()]
    return "；".join(parts) + "。直接在对话里告诉我就行。"


def _confirm_edit(session: Session, user: User, act: dict) -> Optional[str]:
    """修改 / 反馈卡片的“确认”：重新读数据库里的记录，合并卡片里的修改，用网页表单相同的校验。返回错误（或 None）。"""
    kind, ch, today = act["type"], act.get("changes") or {}, date.today()
    if not act.get("ready", True):
        return "这张卡片还缺信息，请先在对话里补充。"
    if kind == "feedback":
        form, errors = fsvc.parse_feedback(ch.get("favorites") or [], ch.get("improvements") or [], ch.get("message") or "")
        if errors:
            return _edit_error(errors)
        session.add(Feedback(user_id=user.id, favorites=form.favorites, improvements=form.improvements,
                             message=form.message))
        act["done"], act["done_text"] = [], "已提交意见反馈，谢谢你！"
    elif kind == "edit_member":
        m = adb.owned_member(session, user, act.get("target_id"))
        if m is None:
            return "没有找到这位家人，可能已经被删除了。"
        v = edits.merged_member(_member_rec(m), ch)
        form, errors = parse_member_form(v["name"], v["gender"], v["birth_date"], v["relation"], today=today,
                                         height=v["height"], weight=v["weight"])
        if not errors and session.exec(select(FamilyMember).where(
                FamilyMember.user_id == user.id, FamilyMember.name == form.name,
                FamilyMember.id != m.id)).first():
            errors["name"] = "已有同名的家庭成员"
        if errors:
            return _edit_error(errors)
        m.name, m.gender, m.birth_date, m.relation = form.name, form.gender, form.birth_date, form.relation or None
        m.height_cm, m.weight_kg = form.height_cm, form.weight_kg
        session.add(m)
        act["done"], act["done_text"] = [{"label": m.name, "href": "/members"}], "已修改："
    elif kind == "edit_med":
        x = meds_db.owned_med(session, user, act.get("target_id"))
        if x is None:
            return "没有找到这条用药记录，可能已经被删除了。"
        op = act.get("op", "edit")
        if op == "stop":
            end, reason, err = meds.parse_stop(ch.get("end") or "", ch.get("stop_reason") or "", x.start_date, today)
            if err:
                return err + "。直接在对话里告诉我就行。"
            x.end_date, x.stop_reason = end, reason or None
            session.add(x)
            done_text = "已停药："
        elif op == "adjust":
            form, errors = meds.parse_med_form(x.name, ch.get("dose") or "", ch.get("dose_unit") or "",
                                               ch.get("start") or "", "", "", x.note or "", today)
            errors = meds_db.adjust_errors(x, form, errors)
            if errors:
                return _edit_error(errors)
            meds_db.apply_adjust(session, x, form)
            done_text = "已调整剂量："
        else:
            v = edits.merged_med(_med_rec(x), ch)
            form, errors = meds.parse_med_form(v["name"], v["dose"], v["dose_unit"], v["start"], v["end"],
                                               v["stop_reason"], x.note or "", today)
            if errors:
                return _edit_error(errors)
            x.name, x.dose = form.name, form.dose
            x.dose_unit = form.dose_unit if form.dose is not None else None
            x.start_date, x.end_date = form.start_date, form.end_date
            x.stop_reason = (form.stop_reason or None) if form.end_date else None
            session.add(x)
            done_text = "已修改："
        act["done"], act["done_text"] = [{"label": x.name, "href": f"/meds?member={x.member_id}"}], done_text
    else:
        e = meds_db.owned_event(session, user, act.get("target_id"))
        if e is None:
            return "没有找到这件事的记录，可能已经被删除了。"
        v = edits.merged_event(_event_rec(e), ch)
        form, errors = meds.parse_event_form(v["kind"], v["title"], v["date"], v["note"], today)
        if errors:
            return _edit_error(errors)
        e.kind, e.title, e.event_date, e.note = form.kind, form.title, form.event_date, form.note or None
        session.add(e)
        act["done"], act["done_text"] = [{"label": e.title, "href": f"/meds?member={e.member_id}"}], "已修改："
    act["status"] = "done"
    return None


@router.post("/c/{chat_id}/delete")
def delete(chat_id: int, embed: str = Form(""), user: User = Depends(require_user),
           session: Session = Depends(get_session)):
    q = "?embed=1" if embed == "1" else ""
    chat = adb.owned_chat(session, user, chat_id)
    if chat is None:
        raise HTTPException(status_code=404, detail="对话不存在")
    if _is_replying(chat_id):
        return RedirectResponse(f"/assistant/c/{chat_id}{q}", status_code=303)
    adb.delete_chat(session, chat)
    return RedirectResponse(f"/assistant{q}", status_code=303)
