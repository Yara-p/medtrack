"""第 8 步确认页的纯函数：套用用户的修改、名称推荐、成员匹配、能否确认。不依赖数据库。

用户的修改都存在 draft_json 里：
- 项目：改过的项标 edited，第一次修改前的值存在 original；user_item_code = 用户选定的标准项目，
  new_item = 用户要新建的项目 {name, unit}（第 9 步入库时才真正建进字典，程序从不自动新建）；
  checked = 用户打开“修改”并保存过（看过原图，红色提示不再拦着确认）；删除的项移到 draft["removed"]。
- 报告信息：draft["review"]["meta"] 里的 sampled_at / hospital_name 覆盖识别结果（单页重新提取不会冲掉）；
  家庭成员存在 Report.member_id。
- 审核完成：draft["review"]["reviewed_at"]；随后拆分写入 TestResult（第 9 步，store.py / store_db.py）。
"""
from __future__ import annotations

import copy
import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Callable, Iterable, Optional

from rapidfuzz import fuzz, process

from app.services.extraction import issue, parse_result, resolve_reference
from app.services.text_norm import normalize_alias
from app.services.verify import display_unit

NEW_ITEM = "__new__"   # 标准项目下拉框里的“新建项目”
SUGGEST_MIN_SCORE = 50
EDITABLE = ("raw_name", "raw_value", "unit_raw", "ref_text", "sample_type", "item_code")


# —— 报告信息 ——
def effective_meta(draft: dict[str, Any]) -> dict[str, Any]:
    """识别出的报告信息 + 用户在确认页上的修改。"""
    meta = dict(draft.get("meta") or {})
    if meta.get("sampled_at"):  # 只要日期；之前识别的草稿可能还带着时间
        meta["sampled_at"] = meta["sampled_at"][:10] + "T00:00:00"
    user = ((draft.get("review") or {}).get("meta")) or {}
    if user.get("sampled_at"):
        meta.update(sampled_at=user["sampled_at"], sampled_at_issue=None, sampled_at_label="采样日期",
                    sampled_at_user=True)
    if "hospital_name" in user:
        meta["hospital_name"] = user["hospital_name"] or None
    return meta


def parse_sampled_input(text: str) -> Optional[str]:
    """<input type="date"> 的值（2026-01-19）→ 当天 00:00 的 ISO；只要日期。不合法返回 None。"""
    try:
        return datetime.combine(date.fromisoformat(text.strip()[:10]), datetime.min.time()).isoformat() if text.strip() else None
    except ValueError:
        return None


@dataclass(frozen=True)
class MemberInfo:
    id: int
    name: str
    gender: str              # male / female
    birth_date: Optional[date] = None


def match_member(meta: dict[str, Any], members: Iterable[MemberInfo]) -> Optional[int]:
    """按报告上的姓名（+ 性别）自动匹配；只有唯一一个吻合时才算，否则让用户选。"""
    name = normalize_alias(meta.get("patient_name") or "")
    if not name:
        return None
    sex = meta.get("patient_sex")
    hits = [m.id for m in members if normalize_alias(m.name) == name and (sex is None or m.gender == sex)]
    return hits[0] if len(hits) == 1 else None


@dataclass(frozen=True)
class MemberPick:
    member_id: Optional[int]
    missing_name: Optional[str] = None   # 报告上的姓名在本账号里没有对应的成员 → 提示“是否新建”
    missing_sex: Optional[str] = None


def pick_member(meta: dict[str, Any], members: list[MemberInfo], report_member_id: Optional[int],
                fixed: bool) -> MemberPick:
    """核对页的“患者姓名”默认选谁。
    fixed（手动录入，或用户在核对页保存过）→ 就用已保存的；否则报告上的姓名 + 性别唯一匹配到成员 → 用它；
    匹配不上 → 用上传时选的人，并且报告上有姓名而本账号没有同名（同性别）的成员时提示新建。"""
    if fixed:
        return MemberPick(report_member_id)
    matched = match_member(meta, members)
    if matched is not None:
        return MemberPick(matched)
    name = (meta.get("patient_name") or "").strip()
    sex = meta.get("patient_sex")
    key = normalize_alias(name)
    exists = any(normalize_alias(m.name) == key and (sex is None or m.gender == sex) for m in members)
    if not key or exists:
        return MemberPick(report_member_id)
    if not re.search(r"[一-鿿]", name):  # 英文报告（MyChart）的英文名：家人多半存的是中文名，用上传时选的人，不提示新建
        return MemberPick(report_member_id)
    return MemberPick(report_member_id, name, sex)


NEW_MEMBER = "new"   # “姓名”下拉框里的“新建：X”


def new_member_spec(meta: dict[str, Any], gender_input: str) -> tuple[Optional[str], Optional[str], str]:
    """确认时自动新建家庭成员：(姓名, 性别, 错误)。姓名取自报告；性别用页面上选的（默认是报告上印的）。"""
    name = "".join((meta.get("patient_name") or "").split())[:64]  # 去掉识别带进来的空格
    if not name:
        return None, None, "报告上没有识别到姓名，请选择家庭成员"
    gender = gender_input if gender_input in ("male", "female") else meta.get("patient_sex")
    if gender is None:
        return None, None, f"请选择“{name}”的性别，才能新建家庭成员"
    return name, gender, ""


# —— 名称推荐 ——
def suggest_items(raw_name: str, index: dict[tuple[str, str], str], names: dict[str, str],
                  limit: int = 3) -> list[tuple[str, str, int]]:
    """字典里没有的名称：按别名模糊匹配，返回最接近的几个标准项目 [(code, 标准名称, 分数)]。"""
    from app.services.verify import name_variants

    # 先去掉医院标记、括号里的方法、末尾的“测定”；用整体相似度（ratio）：WRatio 的部分匹配会被
    # 共同前缀带偏（实测“红细胞比积测定”推荐成红细胞计数，而不是红细胞压积）
    queries = list(dict.fromkeys(q for v in name_variants(raw_name or "") if (q := normalize_alias(v))))
    best: dict[str, float] = {}
    choices = {key: key[0] for key in index}
    for q in queries:
        for _, score, key in process.extract(q, choices, scorer=fuzz.ratio, limit=40):
            code = index[key]
            best[code] = max(best.get(code, 0), score)
    ranked = sorted(best.items(), key=lambda kv: (-kv[1], kv[0]))
    return [(c, names.get(c, c), round(s)) for c, s in ranked if s >= SUGGEST_MIN_SCORE][:limit]


# —— 修改项目 ——
@dataclass
class ItemEdit:
    item_code: str = ""        # 标准项目代码；NEW_ITEM = 新建；"" = 不指定（按名称自动匹配）
    new_name: str = ""
    new_unit: str = ""
    raw_name: str = ""
    raw_value: str = ""
    unit: str = ""
    ref_text: str = ""
    ref_option: str = ""       # 分段参考范围选第几段（"0"、"1"…）；"none" = 不用分段；"" = 默认
    sample_type: str = "blood"
    base_code: str = ""        # 自己新增的单位所属的字典项目（新建单位，或选了以前新增的单位）：页面上仍显示这个项目的名称
    category: str = ""         # 新建项目时用户选的指标类别编码；"" = 自动（入库后由本地模型挑，挑不出归“其他”）


def validate_edit(e: ItemEdit, known_codes: set[str]) -> dict[str, str]:
    errors = {}
    if not e.raw_name and e.item_code not in known_codes:
        errors["raw_name"] = "请填写项目名称"
    if not e.raw_value:
        errors["raw_value"] = "请填写结果"
    if e.item_code == NEW_ITEM and not e.new_name:
        errors["new_name"] = "请填写新项目的名称"
    if e.item_code not in ("", NEW_ITEM) and e.item_code not in known_codes:
        errors["item_code"] = "请重新选择标准项目"
    return errors


def apply_edit(item: dict[str, Any], e: ItemEdit, age: Optional[int] = None, sex: Optional[str] = None,
               names: Optional[dict[str, str]] = None) -> dict[str, Any]:
    """按用户填写的内容重建这一项（解析结果、参考范围），返回新项目。图片位置（line_ids、bbox）保留；
    第一次修改前的值存到 original；核对提示从头算（之后由 verify_draft 补上字典、单位、合理性检查）。"""
    out = copy.deepcopy(item)
    if "original" not in out and not out.get("added"):
        out["original"] = {k: item.get(k) for k in EDITABLE}
        out["original_item"] = copy.deepcopy(item)  # 整项快照：“撤销修改”恢复成识别结果
    res = parse_result(e.raw_value)
    ref, options, options_issue = resolve_reference(e.ref_text or None, age, sex)
    issues = []
    if options and e.ref_option == "none":
        ref = ref.__class__(flag=ref.flag, parsed=True)
        options = [{**o, "default": False} for o in options]
    elif options and e.ref_option.isdigit() and int(e.ref_option) < len(options):
        k = int(e.ref_option)
        options = [{**o, "default": i == k} for i, o in enumerate(options)]
        ref = ref.__class__(options[k]["low"], options[k]["high"], ref.flag, True)
    elif options_issue:
        issues.append(options_issue)
    if res.result_type.value == "text":
        issues.append(issue("result_unparsed", "yellow", f"结果“{e.raw_value}”不是常见格式，请核对"))
    if e.ref_text and not ref.parsed:
        issues.append(issue("ref_unparsed", "yellow", f"参考范围“{e.ref_text}”无法解析，请核对"))
    code = e.item_code if e.item_code not in ("", NEW_ITEM) else None
    out.update({
        "raw_name": e.raw_name or (names or {}).get(code or "", ""), "raw_value": e.raw_value,
        "unit_raw": e.unit or None, "ref_text": e.ref_text or None, "ref_options": options, "ref_rows": [],
        "sample_type": e.sample_type, "flag_raw": res.flag or ref.flag,
        "result_type": res.result_type.value, "value_num": res.value_num,
        "comparator": res.comparator.value if res.comparator else None, "value_text": res.value_text,
        "ref_low": ref.low, "ref_high": ref.high, "issues": issues,
        "edited": True, "checked": True, "user_item_code": code,  # 保存修改 = 核对过
        "new_item": ({"name": e.new_name, "unit": e.new_unit or None, "base": e.base_code or None,
                      "category": (e.category or None) if not e.base_code else None}
                     if e.item_code == NEW_ITEM else None),
        "base_code": e.base_code or None, "base_name": (names or {}).get(e.base_code) if e.base_code else None,
    })
    out.pop("llm_raw", None)  # verify 会按修改后的值重新记录
    return out


def new_item(e: ItemEdit, items: list[dict[str, Any]], age: Optional[int] = None, sex: Optional[str] = None,
             names: Optional[dict[str, str]] = None) -> dict[str, Any]:
    """“添加漏掉的项目”：没有图片位置，排在最后。"""
    base = {"id": max((it.get("id") or 0 for it in items), default=0) + 1, "image_id": None, "page_no": None,
            "row": None, "raw_code": None, "line_ids": [], "bbox": None, "section": None, "section_row": None,
            "added": True}
    return apply_edit(base, e, age, sex, names)


def form_of(item: dict[str, Any]) -> ItemEdit:
    """编辑表单的初始值。"""
    default = next((str(i) for i, o in enumerate(item.get("ref_options") or []) if o.get("default")), "")
    code = item.get("user_item_code") or item.get("item_code") or (NEW_ITEM if item.get("new_item") else "")
    new = item.get("new_item") or {}
    return ItemEdit(code, new.get("name") or "", new.get("unit") or "", item.get("raw_name") or "",
                    item.get("raw_value") or "", display_unit(item),
                    item.get("ref_text") or "", default, item.get("sample_type") or "blood",
                    category=new.get("category") or "")


def edit_from_form(item: dict[str, Any], target: str, target_code: str, raw_value: str, unit: str,
                   ref_text: str, ref_option: str, sample_type: str, known_codes: set[str],
                   new_unit_name: str = "", unit_ok: Optional[Callable[[str, str], bool]] = None,
                   names: Optional[dict[str, str]] = None, category: str = "") -> ItemEdit:
    """核对页“修改”框 → ItemEdit。
    category：“指标类别”下拉框（已核对过是已有类别编码）；只对新建项目有效（已有指标用它自己的类别）。
    “修改为”留空 = 保持当前项目；选中字典项目（target_code）= 改成那个项目；
    写了字典里没有的名称 = 新建项目（名称就是所写的，单位用“单位”框）。名称原文保持报告上的写法。
    “手动创建新单位”（new_unit_name = 那里填的项目名称）：单位不能换算到该字典项目的标准单位（unit_ok 为假）时，
    这一项作为单独的新建项目记录，名称与字典项目同名时加上单位：“葡萄糖（mg/L）”。"""
    base = form_of(item)
    code, new_name = base.item_code, base.new_name
    base_code = ""
    if target:
        if target_code in known_codes:
            code, new_name = target_code, ""
        else:
            code, new_name = NEW_ITEM, target
    elif not code and _clean_name(base.raw_name):  # 没有对应指标、“修改为”留空直接保存 = 确认是新指标
        code, new_name = NEW_ITEM, ai_new_name(item) or _clean_name(base.raw_name)  # 有 AI 中文名就用它
    if new_unit_name and unit and code in known_codes and unit_ok is not None and not unit_ok(code, unit):
        std_name = (names or {}).get(code, "")
        same = normalize_alias(new_unit_name) == normalize_alias(std_name)
        base_code = code
        code, new_name = NEW_ITEM, f"{new_unit_name}（{unit}）" if same else new_unit_name
    raw_name = base.raw_name or target
    new_unit = unit if code == NEW_ITEM else ""
    cat = category if code == NEW_ITEM and not base_code else ""
    return ItemEdit(code, new_name, new_unit, raw_name, raw_value, unit, ref_text, ref_option, sample_type, base_code, cat)


def english_hits(target: str, target_code: str, confirmed_new: bool, catalog: list[dict[str, Any]],
                 search: Callable[..., list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """“修改为”写了带英文的名称、没有选字典项目、也没有确认要新建：先在字典里找（缩写、别名），
    找到就问“是不是这个”。search = manual.search_catalog。"""
    if not target or target_code or confirmed_new or not re.search(r"[A-Za-z]", target):
        return []
    return search(catalog, target, 3)


NEW_UNIT = "__new_unit__"   # 单位下拉框里的“手动创建新单位…”
OWN_UNIT = "own:"           # 单位下拉框里自己以前新增的单位：own:<自建项目编码>


def unit_choices(current: str, candidates: list[str], allowed: list[str], common: list[str]) -> list[str]:
    """“单位”下拉框：当前的、识别出的候选在前，然后是这个项目能用的单位（没有标准单位的项目用常见单位）。"""
    out = [u for u in [current, *candidates, *(allowed or common)] if u]
    return list(dict.fromkeys(out))


def find(draft: dict[str, Any], item_id: int) -> Optional[int]:
    return next((i for i, it in enumerate(draft.get("items", [])) if it.get("id") == item_id), None)


FOCUS_CONFIDENCE = 0.8   # 同 verify.LOW_CONFIDENCE


def focus_reason(item: dict[str, Any]) -> str:
    """核对页这一行要不要“重点核对”（黄色高亮）：靠用户以前保存的写法匹配、名称不完整只靠缩写匹配，
    或识别把握低。字典别名/缩写自动匹配上的（ALT、BMI）不提示；只靠缩写、名称和缩写冲突本来就有黄色提示。
    已核对（含修改过）的不再提示。返回提示文字，不需要返回空串。"""
    if item.get("checked"):
        return ""
    reasons = []
    shown = item.get("base_name") if item.get("base_code") else item.get("item_name")
    raw = re.sub(r"[★☆*※]", "", item.get("raw_name") or "").strip()
    src = item.get("match_source")
    if shown and raw and src == "user_alias":
        reasons.append(f"以前核对时，“{raw}”对应到了「{shown}」，这次照此匹配")
    elif shown and raw and src == "code_truncated":
        reasons.append(f"报告上的名称“{raw}”不完整，按缩写匹配为“{shown}”")
    conf = item.get("value_confidence")
    if (conf is not None and conf < FOCUS_CONFIDENCE) or any(
            i.get("code") == "low_confidence" for i in item.get("issues") or []):
        reasons.append("识别把握较低")
    return "，".join(reasons) + "，请重点核对" if reasons else ""


# 核对页项目名下面的简短原因（手机上看不到悬停提示）。issue code → 短原因
SHORT_REASONS = {
    "user_alias": "按你以前的选择", "duplicate": "重复项", "code_truncated": "名称不全", "low_confidence": "识别不清",
    "unmatched": "没找到指标", "llm_match": "AI翻译名", "llm_new": "AI翻译名", "name_misread": "名称可能有误", "unit_sibling": "按单位对应", "name_code_mismatch": "名称缩写不符",
    "name_from_row": "名称已修正", "field_not_in_row": "原图对不上", "value_fuzzy": "结果需核对",
    "not_located": "结果需核对", "row_invalid": "结果需核对", "result_unparsed": "结果格式少见",
    "result_is_range": "名称结果粘连", "ref_unparsed": "范围看不懂", "ref_rows_unverified": "范围对不上",
    "ref_suspect": "范围可疑", "ref_options": "范围分段", "ref_missing": "范围已补", "ref_misplaced": "范围已补",
    "ref_arrow": "范围去掉箭头", "ref_reocr": "范围已重识别", "unit_guessed": "单位是推断的",
    "unit_ambiguous": "单位不确定", "unit_unknown": "单位不认识", "unit_inferred": "原图没单位",
    "unit_magnitude": "单位可疑", "unit_missing": "单位已补", "unit_misplaced": "单位已补",
    "formula_mismatch": "计算对不上", "magnitude": "数值可疑", "flag_conflict": "箭头不一致",
}


def _reason_code(i: dict[str, Any]) -> Optional[str]:
    """红/黄提示里需要高亮的原因；只是修了单位写法（umo1/L → umol/L）的不算，按数量级挑的单位算 unit_guessed。"""
    if i.get("level") not in ("red", "yellow"):
        return None
    if i.get("code") == "unit_corrected":
        return "unit_guessed" if i.get("by_magnitude") else None
    return i.get("code")


def row_reasons(item: dict[str, Any]) -> list[dict[str, str]]:
    """核对页这一行为什么黄色高亮：[{code, short, full}]，空 = 不高亮。已核对（含修改过）的不高亮。"""
    if item.get("checked"):
        return []
    out = []
    focus = focus_reason(item)
    src = item.get("match_source")
    if focus and src in ("user_alias", "code_truncated"):
        out.append({"code": src, "full": focus})
    if item.get("status") in ("red", "yellow"):
        out += [{"code": c, "full": i.get("message") or ""} for i in item.get("issues") or [] if (c := _reason_code(i))]
    if "识别把握较低" in focus and not any(r["code"] == "low_confidence" for r in out):
        out.append({"code": "low_confidence", "full": "识别把握较低，请重点核对"})
    for r in out:
        r["short"] = SHORT_REASONS.get(r["code"], "需要核对")
    return out


def can_undo(item: dict[str, Any]) -> bool:
    return bool(item.get("edited") and (item.get("original_item") or item.get("original")))


def _rebuild_original(item: dict[str, Any]) -> dict[str, Any]:
    """早期修改过的项目只存了 original（几个字段）：按这些字段重建识别结果（整份重新核对会补上其余检查）。"""
    o = item["original"]
    e = ItemEdit(item_code=o.get("item_code") or "", raw_name=o.get("raw_name") or "", raw_value=o.get("raw_value") or "",
                 unit=o.get("unit_raw") or "", ref_text=o.get("ref_text") or "", sample_type=o.get("sample_type") or "blood")
    out = apply_edit(item, e)
    for k in ("edited", "checked", "user_item_code", "original", "original_item", "new_item", "base_code", "base_name"):
        out.pop(k, None)
    out["item_code"] = o.get("item_code")
    return out


def undo_edit(draft: dict[str, Any], item_id: int) -> dict[str, Any]:
    """撤销对这一项的所有修改：恢复成第一次修改前（识别出来）的样子。之后由调用方整份重新核对。"""
    out = copy.deepcopy(draft)
    i = find(out, item_id)
    if i is not None and can_undo(out["items"][i]):
        it = out["items"][i]
        out["items"][i] = copy.deepcopy(it["original_item"]) if it.get("original_item") else _rebuild_original(it)
    return out


def remove_item(draft: dict[str, Any], item_id: int) -> dict[str, Any]:
    out = copy.deepcopy(draft)
    i = find(out, item_id)
    if i is not None:
        it = out["items"].pop(i)
        it["removed_index"] = i  # “撤销删除”时放回原来的位置
        out.setdefault("removed", []).append(it)
    return out


def restore_removed(draft: dict[str, Any]) -> tuple[dict[str, Any], Optional[int]]:
    """“撤销删除”：把最近删掉的一项放回原来的位置。返回 (新草稿, 恢复的项目 id)；没有可恢复的返回 (原样, None)。"""
    out = copy.deepcopy(draft)
    removed = out.get("removed") or []
    if not removed:
        return out, None
    it = removed.pop()
    i = it.pop("removed_index", None)
    items = out.setdefault("items", [])
    items.insert(min(i, len(items)) if isinstance(i, int) else len(items), it)
    return out, it.get("id")


def set_checked(draft: dict[str, Any], item_id: int, checked: bool) -> dict[str, Any]:
    out = copy.deepcopy(draft)
    i = find(out, item_id)
    if i is not None:
        out["items"][i]["checked"] = checked
    return out


# —— 没有对应指标的项目 ——
AUTO_NEW_MAX_SCORE = 85   # 最接近的已有指标相似度达到这个值：可能是名称识别错了字，仍请用户选


def _clean_name(name: Optional[str]) -> str:
    return re.sub(r"^[*☆★※#]+", "", (name or "").strip()).strip()


def unmatched_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """没有对应指标、也没决定新建的项目。"""
    return [it for it in items if not it.get("item_code") and not it.get("new_item")]


def ai_new_name(item: dict[str, Any]) -> str:
    """verify 标了 llm_new 的项目：模型给的中文名（确认时按它新建）。"""
    if item.get("match_source") != "llm_new":
        return ""
    return ((item.get("llm_match") or {}).get("name_cn") or "").strip()


def auto_new_items(draft: dict[str, Any],
                   suggest: Callable[[str], list[tuple[str, str, int]]]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """“确认提交”时：没有对应指标的项目自动作为新指标（第 9 步入库时建在本账户下，并让本地模型补充说明）。
    有 AI 中文名用它，否则用报告上的名称。2026-11-21 起和已有指标很接近的也直接新建（用户决定：黄色不拦）；
    suggest 保留参数，不再使用。返回 (新草稿, 仍需用户处理的项目 = 没有名称的)。"""
    out = copy.deepcopy(draft)
    ask = []
    for it in unmatched_items(out.get("items", [])):
        ai_name = ai_new_name(it)
        if ai_name:  # 本地模型已按含义判断过指标库里没有，并给了中文名（name_match.py）：按它新建
            it["new_item"] = {"name": ai_name, "unit": it.get("unit") or it.get("unit_raw") or None, "base": None}
            it["auto_new"] = True
            continue
        name = _clean_name(it.get("raw_name"))
        if not name:
            ask.append(it)
            continue
        it["new_item"] = {"name": name, "unit": it.get("unit") or it.get("unit_raw") or None, "base": None}
        it["auto_new"] = True
    return out, ask


# —— 能否确认 ——
def needs_review(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """“需要核对”区：红色在前，然后黄色；已核对的不列。"""
    rank = {"red": 0, "yellow": 1}
    hits = [it for it in items if it.get("status") in rank and not it.get("checked")]
    return sorted(hits, key=lambda it: rank[it["status"]])


def blocking_reasons(draft: dict[str, Any], member_id: Optional[int]) -> list[str]:
    """确认前必须解决的问题；空列表 = 可以确认。2026-11-22 起（用户决定）只拦采样日期和家庭成员：
    红色、黄色、单位不确定、没有项目都不拦——没有对应指标的确认时自动新建，单位换算不了的照原样入库（不画进趋势图）。"""
    meta = effective_meta(draft)
    out = []
    if not meta.get("sampled_at"):
        out.append("请填写采样日期")
    elif (meta.get("sampled_at_issue") or {}).get("level") == "red":
        out.append("请确认采样日期")
    if member_id is None:
        out.append("请选择家庭成员")
    return out
