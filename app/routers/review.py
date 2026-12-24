"""第 8 步：确认页。左边原图（点一行框出位置），右边提取结果；每项可修改、删除、标记已核对，可添加漏掉的项目。
修改保存在 Report.draft_json（见 services/review.py），每次修改后整份重新核对（verify_draft）。
“确认提交”记录审核完成并拆分写入 TestResult（第 9 步，services/store.py、store_db.py）；
同一天已有不同结果时先到“入库前检查”页让用户选择；已入库的报告可以撤销入库。
"""
import json
from datetime import date, datetime, timezone
from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, BackgroundTasks, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.orm.attributes import flag_modified
from sqlmodel import Session, select

from app.db import get_session
from app.deps import list_members, render, require_user
from app.enums import ReportStatus
from app.models import FamilyMember, ItemCategory, Report, UnitConversion, User
from app.routers.reports import img_url
from app.services import custom_items_db as cdb
from app.services import imaging_db
from app.services import item_ai
from app.services import pipeline
from app.services import review as rv
from app.services import store
from app.services import store_db
from app.services.extraction import DRAFT_VERSION
from app.routers.manual import _catalog
from app.services.manual import SAMPLE_TYPES, is_manual, search_catalog
from app.services.units import normalize_unit, spellings
from app.services.ocr_layout import group_rows
from app.services.uploads import sorted_pages
from app.services.verify import VERIFY_VERSION, allowed_units, verify_draft

router = APIRouter(tags=["确认"])

MESSAGES = {
    "saved": "报告信息已保存",
    "unstored": "可以修改了。改好后点“确认提交”重新上传，在这之前这份检查单的结果不会出现在指标追踪里。",
}


# —— 工具 ——
def _owned(session: Session, user: User, report_id: int) -> Report:
    r = session.get(Report, report_id)
    if r is None or r.user_id != user.id:
        raise HTTPException(status_code=404, detail="没有这份检查单")
    return r


def _editable(report: Report) -> bool:
    return report.status == ReportStatus.pending_review and (report.draft_json or {}).get("version") == DRAFT_VERSION


def _redirect(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


def _members(session: Session, user: User) -> list[rv.MemberInfo]:
    return [rv.MemberInfo(m.id, m.name, m.gender.value, m.birth_date) for m in list_members(session, user)]


def _age_sex(session: Session, report: Report) -> tuple[Optional[int], Optional[str]]:
    """分段参考范围选默认段用：有家庭成员按成员资料（采样日年龄），否则按报告上印的。"""
    meta = rv.effective_meta(report.draft_json)
    m = session.get(FamilyMember, report.member_id) if report.member_id else None
    if m is None:
        return meta.get("patient_age"), meta.get("patient_sex")
    day = datetime.fromisoformat(meta["sampled_at"]).date() if meta.get("sampled_at") else date.today()
    return m.age_at(day), m.gender.value


def _ctx_rows(session: Session, report: Report):
    pages = sorted_pages(report)
    rows = {p.id: group_rows(p.ocr_json) for p in pages if p.ocr_json}
    conf = {ln["line_id"]: ln["confidence"] for p in pages for ln in (p.ocr_json or [])}
    return pipeline.load_verify_context(session, report.user_id), rows, conf


def _save(session: Session, report: Report, draft: dict) -> dict:
    """整份重新核对后保存。"""
    ctx, rows, conf = _ctx_rows(session, report)
    draft = verify_draft(draft, rows, ctx, conf)
    report.draft_json = draft
    flag_modified(report, "draft_json")
    session.add(report)
    session.commit()
    return draft


def _boxes(report: Report) -> dict[int, list[list[int]]]:
    """每项在原图上的框：各个 OCR 段的框（参考范围跨行时每行一个）。"""
    by_line = {ln["line_id"]: ln["bbox"] for p in report.images for ln in (p.ocr_json or [])}
    return {it["id"]: [by_line[i] for i in it.get("line_ids") or [] if i in by_line]
            for it in report.draft_json.get("items", [])}


def _body_ctx(session: Session, report: Report) -> dict:
    draft = report.draft_json
    ctx = pipeline.load_verify_context(session, report.user_id)
    items = draft.get("items", [])
    names = {c: i.name_cn for c, i in ctx.items.items()}
    return dict(report=report, draft_rows=items, boxes=_boxes(report),
                blocking=rv.blocking_reasons(draft, report.member_id),
                removed=len(draft.get("removed", [])),
                reviewed=(draft.get("review") or {}).get("reviewed_at"),
                abnormal_rows=[it for it in items if (it.get("abnormal") or {}).get("is_abnormal")],
                page_nos={p.id: p.page_no for p in report.images}, item_names=names, editable=_editable(report),
                truncated=draft.get("truncated") or {},
                has_imaging=any(not e.get("removed") for e in draft.get("imaging") or []))


def _body(request, session, user, report, focus: Optional[int] = None):
    """重新渲染整块表格；focus = 刚改过的那一行：页面换完内容后滚回这一行并闪一下（review.html 的 rv-saved）。"""
    resp = render(request, "_review_body.html", session, user, **_body_ctx(session, report))
    if focus:
        resp.headers["HX-Trigger-After-Settle"] = json.dumps({"rv-saved": {"id": focus}})
    return resp


def _edit_ctx(session: Session, report: Report, item: dict, form: rv.ItemEdit, errors: dict,
              target: str = "", target_code: str = "", hits: Optional[list] = None, new_unit_name: str = "") -> dict:
    """“修改”框：当前项目 + 修改为（名称提示用页面上的 item-catalog）+ 结果、单位（下拉）、参考范围。"""
    ctx = pipeline.load_verify_context(session, report.user_id)
    own = cdb.own_units(session, report.user_id)
    code = form.item_code if form.item_code in ctx.items else item.get("item_code")
    selected_own, local_unit, local_name = "", "", ""
    new = item.get("new_item") or {}
    if code in own and own[code].base_code in ctx.items:  # 当前是自己新增的单位：下拉框按原来的字典项目列
        selected_own, code = code, own[code].base_code
    elif new.get("base") in ctx.items and new.get("unit"):  # 这次新建、还没入库的单位
        code, local_unit, local_name = new["base"], new["unit"], new.get("name") or ""
    if new_unit_name and form.unit:  # 新建单位后保存出错，回到修改框
        local_unit, local_name = form.unit, new_unit_name
    std = ctx.items[code].std_unit if code else None
    allowed = sorted(allowed_units(code, ctx), key=str.lower) if std else []
    units = rv.unit_choices("" if selected_own else form.unit, item.get("unit_candidates") or [], allowed,
                            _common_units(session, report.user_id))
    own_options = sorted((u for u in own.values() if code and u.base_code == code), key=lambda u: u.item.name_cn)
    units = [u for u in units if u not in {o.item.std_unit for o in own_options} | {local_unit}]
    unmatched = bool(item.get("raw_name")) and not item.get("item_code") and not item.get("new_item") and not item.get("added")
    near = rv.suggest_items(item.get("raw_name") or "", ctx.index, {c: i.name_cn for c, i in ctx.items.items()}) if unmatched else []
    # 指标类别：已有指标（含自己新增单位所属的字典项目）只显示它的类别；新指标可以选
    fixed = code if (code and (form.item_code != rv.NEW_ITEM or local_unit)) else None
    fixed_item = pipeline.find_item(session, fixed, report.user_id) if fixed else None
    fixed_cat = (min(fixed_item.categories, key=lambda c: c.sort_order).name_cn
                 if fixed_item and fixed_item.categories else "其他") if fixed_item else ""
    return dict(report=report, d=item, f=form, errors=errors, unit_options=units, std_unit=std or "", near=near,
                categories=_categories(session), fixed_cat=fixed_cat,
                std_name=ctx.items[code].name_cn if code else "", own_options=own_options, selected_own=selected_own,
                local_unit=local_unit, local_name=local_name,
                same_units=spellings([*units, std or ""]),  # 新建单位时提示“和已有单位是同一个”
                target=target, target_code=target_code, hits=hits or [], new_unit_name=new_unit_name)


def _categories(session: Session) -> list[tuple[str, str]]:
    """“指标类别”下拉框：已有类别按顺序，“其他”在最后。"""
    return [(c.code, c.name_cn) for c in session.exec(select(ItemCategory).order_by(ItemCategory.sort_order)).all()]


def _common_units(session: Session, user_id: int) -> list[str]:
    """没有标准单位的项目（新建项目等）：单位下拉框里列字典里出现过的全部单位（自己新增的单位另列一组）。"""
    units = {it.std_unit for it in pipeline.visible_items(session, user_id) if it.std_unit and not it.is_custom}
    units |= {c.from_unit for c in session.exec(select(UnitConversion)).all()}
    return sorted(units, key=str.lower)


def _read_edit(f: dict, item: dict, ctx, own: dict,
               cat_codes: set[str] = frozenset()) -> tuple[rv.ItemEdit, str, str, str, bool]:
    def one(k):  # 用户填的内容去掉所有空格
        return "".join(str(f.get(k, "")).split())
    st = one("sample_type")
    target, target_code, new_unit_name = one("target"), one("target_code"), one("new_unit_name")
    unit = one("unit")
    if unit == rv.NEW_UNIT:
        unit = ""
    # 自己新增的单位（值为 own:<编码>）= 改成那个自建项目；当前是自建单位、又选回字典单位 = 改回原来的字典项目
    # 当前这一项用的是自己新增的单位（已入库的自建项目，或这次新建还没入库的）时，它所属的字典项目
    eff_target, eff_code, own_base = target, target_code, ""
    cur = item.get("user_item_code") or item.get("item_code")
    cur_base = own[cur].base_code if cur in own else (item.get("new_item") or {}).get("base")
    if unit.startswith(rv.OWN_UNIT):
        u = own.get(unit[len(rv.OWN_UNIT):])
        unit = (u.item.std_unit or "") if u else ""
        if u and not target and u.item.code in ctx.items:
            eff_target, eff_code, own_base = u.item.name_cn, u.item.code, u.base_code or ""
    elif not target and cur_base in ctx.items:
        eff_target, eff_code = ctx.items[cur_base].name_cn, cur_base

    def unit_ok(code: str, u: str) -> bool:
        return not ctx.items[code].std_unit or normalize_unit(u) in allowed_units(code, ctx)

    names = {c: i.name_cn for c, i in ctx.items.items()}
    e = rv.edit_from_form(item, eff_target, eff_code, one("raw_value"), unit, one("ref_text"),
                          one("ref_option"), st if st in SAMPLE_TYPES else "blood", set(ctx.items),
                          new_unit_name, unit_ok, names, one("category") if one("category") in cat_codes else "")
    if own_base and not e.base_code:
        e.base_code = own_base
    return e, target, target_code, new_unit_name, one("confirm_new") == "1"


def _item_or_404(report: Report, item_id: int) -> dict:
    i = rv.find(report.draft_json, item_id)
    if i is None:
        raise HTTPException(status_code=404, detail="没有这一项")
    return report.draft_json["items"][i]


# —— 页面 ——
@router.get("/reports/{report_id}/review")
def review_page(report_id: int, request: Request, msg: str = "", error: str = "",
                user: User = Depends(require_user), session: Session = Depends(get_session)):
    report = _owned(session, user, report_id)
    if not _editable(report):
        return _redirect(f"/reports/{report.id}")
    draft = report.draft_json
    if draft.get("verified") != VERIFY_VERSION:  # 旧版本核对过的草稿：按新规则重新核对并保存（核对可重复运行）
        draft = _save(session, report, draft)
    meta = rv.effective_meta(draft)
    members = _members(session, user)
    fixed = is_manual(draft) or bool((draft.get("review") or {}).get("member_by_user"))
    pick = rv.pick_member(meta, members, report.member_id, fixed)
    skipped = {int(k) for k, v in (draft.get("pages") or {}).items() if not v.get("extract", True)}
    im = imaging_db.review_ctx(report)
    im_pages = {i for e in im["exams"] for i in e.get("image_ids") or []}  # 影像报告页没送去抽检验表格，但要对照原图
    pages = [p for p in sorted_pages(report) if p.ocr_json is not None and (p.id not in skipped or p.id in im_pages)]
    return render(request, "review.html", session, user, meta=meta, member_choices=members, **im,
                  suggested_member=pick.member_id, missing_name=pick.missing_name, missing_sex=pick.missing_sex,
                  review_pages=pages, img_url=img_url, manual=is_manual(draft), catalog=_catalog(session, report.user_id),
                  message=MESSAGES.get(msg, ""), error=error, **_body_ctx(session, report))


@router.post("/reports/{report_id}/review/meta")
def save_meta(report_id: int, sampled_at: str = Form(""), hospital_name: str = Form(""), member_id: str = Form(""),
              new_gender: str = Form(""),
              user: User = Depends(require_user), session: Session = Depends(get_session)):
    report = _owned(session, user, report_id)
    if not _editable(report):
        return _redirect(f"/reports/{report.id}")
    err = _apply_meta(session, user, report, sampled_at, hospital_name, member_id, new_gender)
    return _redirect(f"/reports/{report.id}/review" + (f"?error={quote(err)}" if err else "?msg=saved"))


def _apply_meta(session, user, report, sampled_at, hospital_name, member_id, new_gender="") -> str:
    draft = dict(report.draft_json)
    review = dict(draft.get("review") or {})
    user_meta = dict(review.get("meta") or {})
    if sampled_at.strip():
        iso = rv.parse_sampled_input(sampled_at)
        if iso is None:
            return "采样日期格式不对"
        if datetime.fromisoformat(iso).date() > date.today():
            return "采样日期不能晚于今天"
        user_meta["sampled_at"] = iso
    user_meta["hospital_name"] = " ".join(hospital_name.split())[:128]
    review["meta"] = user_meta
    draft["review"] = review
    report.member_id = None
    if member_id == rv.NEW_MEMBER:  # 报告上的姓名不在家庭成员里：按报告上的姓名和性别新建（出生日期、关系留空）
        name, gender, err = rv.new_member_spec(rv.effective_meta(draft), new_gender)
        if err:
            return err
        # 同名就是同一位家人（2026-11-26 用户决定，不管性别），不会再建一个同名的
        m = next((m for m in list_members(session, user) if m.name == name), None)
        if m is None:
            m = FamilyMember(user_id=user.id, name=name, gender=gender)
            session.add(m)
            session.flush()
        report.member_id = m.id
        review["member_by_user"] = True
    elif member_id.isdigit():
        m = session.get(FamilyMember, int(member_id))
        if m is None or m.user_id != user.id:
            return "请重新选择家庭成员"
        report.member_id = m.id
        review["member_by_user"] = True   # 用户确定过患者，之后不再按报告上的姓名改
    report.draft_json = draft
    flag_modified(report, "draft_json")
    session.add(report)
    session.commit()
    return ""


def _describe_new(background: BackgroundTasks, summary: dict) -> None:
    """入库时新建的指标：后台让本地模型补充说明和分类（item_ai.py）。"""
    codes = [n["code"] for n in (summary or {}).get("new_items") or []]
    if codes:
        background.add_task(item_ai.describe_new_items, codes)


@router.post("/reports/{report_id}/review/confirm")
def confirm(report_id: int, background: BackgroundTasks, sampled_at: str = Form(""), hospital_name: str = Form(""),
            member_id: str = Form(""), new_gender: str = Form(""),
            user: User = Depends(require_user), session: Session = Depends(get_session)):
    report = _owned(session, user, report_id)
    if not _editable(report):
        return _redirect(f"/reports/{report.id}")
    err = _apply_meta(session, user, report, sampled_at, hospital_name, member_id, new_gender)
    if err:
        return _redirect(f"/reports/{report.id}/review?error={quote(err)}")
    _save(session, report, dict(report.draft_json))  # 按当前字典重新核对一遍再判断能否确认
    # 没有对应指标、也没有相近指标的项目自动作为新指标；只有能提交时才保存这个改动
    ctx = pipeline.load_verify_context(session, user.id)
    names = {c: i.name_cn for c, i in ctx.items.items()}
    tentative, _ = rv.auto_new_items(report.draft_json, lambda n: rv.suggest_items(n, ctx.index, names))
    tentative = store_db.auto_new_units(session, user.id, tentative, ctx)  # 换算不了的单位：自动新建
    reasons = rv.blocking_reasons(tentative, report.member_id)
    if reasons:
        return _redirect(f"/reports/{report.id}/review?error=" + quote("；".join(reasons)))
    if tentative != report.draft_json:
        _save(session, report, tentative)
    draft = dict(report.draft_json)
    draft["review"] = {**(draft.get("review") or {}), "reviewed_at": datetime.now(timezone.utc).isoformat()}
    report.draft_json = draft
    flag_modified(report, "draft_json")
    session.add(report)
    session.commit()
    prep = store_db.prepare(session, user.id, report)
    if prep.conflicts or prep.all_same:
        return _redirect(f"/reports/{report.id}/review/store")
    _describe_new(background, store_db.write(session, user.id, report, {}))
    return _redirect(f"/reports/{report.id}?msg=stored")


# —— 入库前检查（同一天已有结果）——
def _reviewed(report: Report) -> bool:
    return _editable(report) and bool((report.draft_json.get("review") or {}).get("reviewed_at"))


@router.get("/reports/{report_id}/review/store")
def store_check(report_id: int, request: Request, user: User = Depends(require_user),
                session: Session = Depends(get_session)):
    report = _owned(session, user, report_id)
    if not _reviewed(report):
        return _redirect(f"/reports/{report.id}" if report.status == ReportStatus.confirmed
                         else f"/reports/{report.id}/review")
    prep = store_db.prepare(session, user.id, report)
    return render(request, "review_store.html", session, user, report=report, prep=prep,
                  member=session.get(FamilyMember, report.member_id), keep=store.KEEP, replace=store.REPLACE,
                  skip=store.SKIP)


@router.post("/reports/{report_id}/review/store")
async def store_submit(report_id: int, request: Request, background: BackgroundTasks, user: User = Depends(require_user),
                       session: Session = Depends(get_session)):
    report = _owned(session, user, report_id)
    if not _reviewed(report):
        return _redirect(f"/reports/{report.id}")
    form = await request.form()
    decisions = {int(k[2:]): str(v) for k, v in form.items()
                 if k.startswith("c_") and k[2:].isdigit() and v in (store.KEEP, store.REPLACE, store.SKIP)}
    reasons = rv.blocking_reasons(report.draft_json, report.member_id)
    if reasons:
        return _redirect(f"/reports/{report.id}/review?error=" + quote("；".join(reasons)))
    _describe_new(background, store_db.write(session, user.id, report, decisions))
    return _redirect(f"/reports/{report.id}?msg=stored")


@router.post("/reports/{report_id}/unstore")
def unstore(report_id: int, user: User = Depends(require_user), session: Session = Depends(get_session)):
    report = _owned(session, user, report_id)
    if report.status != ReportStatus.confirmed:
        return _redirect(f"/reports/{report.id}")
    store_db.unstore(session, report)
    return _redirect(f"/reports/{report.id}/review?msg=unstored")


# —— 单项（HTMX）——
@router.get("/reports/{report_id}/review/items/new")
def new_item_form(report_id: int, request: Request, user: User = Depends(require_user),
                  session: Session = Depends(get_session)):
    report = _owned(session, user, report_id)
    if not _editable(report):
        raise HTTPException(status_code=409)
    blank = {"id": 0, "raw_name": "", "added": True}
    return render(request, "_review_edit.html", session, user, **_edit_ctx(session, report, blank, rv.ItemEdit(), {}))


@router.get("/reports/{report_id}/review/items/{item_id}/edit")
def edit_form(report_id: int, item_id: int, request: Request, user: User = Depends(require_user),
              session: Session = Depends(get_session)):
    report = _owned(session, user, report_id)
    if not _editable(report):
        raise HTTPException(status_code=409)
    item = _item_or_404(report, item_id)
    return render(request, "_review_edit.html", session, user, **_edit_ctx(session, report, item, rv.form_of(item), {}))


@router.get("/reports/{report_id}/review/items/{item_id}/row")
def item_row(report_id: int, item_id: int, request: Request, user: User = Depends(require_user),
             session: Session = Depends(get_session)):
    report = _owned(session, user, report_id)
    if item_id == 0:  # 取消“添加”
        return Response("")
    item = _item_or_404(report, item_id)
    c = _body_ctx(session, report)
    return render(request, "_review_row.html", session, user, d=item, report=report, boxes=c["boxes"],
                  page_nos=c["page_nos"], editable=_editable(report))


@router.post("/reports/{report_id}/review/items/{item_id}")
async def save_item(report_id: int, item_id: int, request: Request, user: User = Depends(require_user),
                    session: Session = Depends(get_session)):
    report = _owned(session, user, report_id)
    if not _editable(report):
        raise HTTPException(status_code=409)
    ctx = pipeline.load_verify_context(session, report.user_id)
    names = {c: i.name_cn for c, i in ctx.items.items()}
    item = {"id": 0, "raw_name": "", "added": True} if item_id == 0 else _item_or_404(report, item_id)
    form, target, target_code, new_unit_name, confirmed_new = _read_edit(dict(await request.form()), item, ctx,
                                                                            cdb.own_units(session, report.user_id),
                                                                            {c for c, _ in _categories(session)})
    errors = rv.validate_edit(form, set(ctx.items))
    hits = [] if errors else rv.english_hits(target, target_code, confirmed_new, _catalog(session, report.user_id), search_catalog)
    if errors or hits:  # 出错，或带英文的新名称在字典里找到了相近的项目 → 回到修改框让用户选
        resp = render(request, "_review_edit.html", session, user,
                      **_edit_ctx(session, report, item, form, errors, target, target_code, hits, new_unit_name))
        resp.headers["HX-Retarget"] = f"#item-{item_id}"
        resp.headers["HX-Reswap"] = "outerHTML"
        return resp
    age, sex = _age_sex(session, report)
    draft = dict(report.draft_json)
    items = list(draft.get("items", []))
    if item_id == 0:
        items.append(rv.new_item(form, items, age, sex, names))
    else:
        items[rv.find(draft, item_id)] = rv.apply_edit(item, form, age, sex, names)
    draft["items"] = items
    _save(session, report, draft)
    return _body(request, session, user, report, items[-1]["id"] if item_id == 0 else item_id)


@router.post("/reports/{report_id}/review/items/{item_id}/delete")
def delete_item(report_id: int, item_id: int, request: Request, user: User = Depends(require_user),
                session: Session = Depends(get_session)):
    report = _owned(session, user, report_id)
    if not _editable(report):
        raise HTTPException(status_code=409)
    _item_or_404(report, item_id)
    ids = [it.get("id") for it in report.draft_json.get("items", [])]
    i = ids.index(item_id)
    nearby = ids[i + 1] if i + 1 < len(ids) else (ids[i - 1] if i else None)  # 删掉后停在下一行（最后一行则上一行）
    _save(session, report, rv.remove_item(report.draft_json, item_id))
    return _body(request, session, user, report, nearby)


@router.post("/reports/{report_id}/review/restore")
def restore_item(report_id: int, request: Request, user: User = Depends(require_user),
                 session: Session = Depends(get_session)):
    """撤销删除：恢复最近删掉的一项。"""
    report = _owned(session, user, report_id)
    if not _editable(report):
        raise HTTPException(status_code=409)
    draft, restored = rv.restore_removed(report.draft_json)
    if restored is not None:
        _save(session, report, draft)
    return _body(request, session, user, report, restored)


@router.post("/reports/{report_id}/review/items/{item_id}/undo")
def undo_item(report_id: int, item_id: int, request: Request, user: User = Depends(require_user),
              session: Session = Depends(get_session)):
    report = _owned(session, user, report_id)
    if not _editable(report):
        raise HTTPException(status_code=409)
    _item_or_404(report, item_id)
    _save(session, report, rv.undo_edit(report.draft_json, item_id))
    return _body(request, session, user, report, item_id)


@router.post("/reports/{report_id}/review/items/{item_id}/check")
def check_item(report_id: int, item_id: int, request: Request, checked: str = Form("1"),
               user: User = Depends(require_user), session: Session = Depends(get_session)):
    report = _owned(session, user, report_id)
    if not _editable(report):
        raise HTTPException(status_code=409)
    _item_or_404(report, item_id)
    report.draft_json = rv.set_checked(report.draft_json, item_id, checked == "1")
    flag_modified(report, "draft_json")
    session.add(report)
    session.commit()
    return _body(request, session, user, report, item_id)
