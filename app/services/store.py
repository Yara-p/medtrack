"""第 9 步：确认后拆分入库的纯函数（不依赖数据库）。

- 标准化：每项 → 标准项目（item_code / user_item_code / new_item），结果和参考范围换算到标准单位，
  按印的参考范围（分段时用选定的那一段，已在 ref_low/ref_high）判断异常。
- 去重：键 = 成员 + 标准项目 + 采样日期 + 结果。完全相同 → 跳过；同一天结果不同 → 让用户选（都保留 / 替换 / 不入库）。
- 别名：用户手动选的标准项目、名称原文本来匹配不到时，保存为别名（source="user"）；新建指标的名称和原文也存为别名（source="new_item"，核对页不当作“你以前的选择”）；
  (alias_norm, context) 已属于别的项目时不覆盖。
数据库读写在 routers/review.py。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Optional

from app.enums import FlagDirection, ResultType, ValidationStatus
from app.services.abnormal import classify_qualitative, judge
from app.services.dictionary import AMBIGUOUS_ALIASES
from app.services.text_norm import normalize_alias
from app.services.units import Conversion, convert, normalize_unit

NEW_PREFIX = "new:"          # 待新建项目的临时键（入库时换成真正的项目编码）
CUSTOM_PREFIX = "CUSTOM_"    # 用户新建项目的编码前缀（init_db 永远不会用到）
_CONTEXT = {"urine": "urine", "stool": "stool"}
KEEP, REPLACE, SKIP = "keep", "replace", "skip"


def context_of(it: dict[str, Any]) -> str:
    return _CONTEXT.get(it.get("sample_type") or "", "")


def item_key(it: dict[str, Any]) -> Optional[str]:
    """项目对应的标准项目编码；要新建的项目用 new:<归一化名称>；都没有返回 None。"""
    if it.get("item_code"):
        return it["item_code"]
    new = it.get("new_item") or {}
    if new.get("name"):
        return NEW_PREFIX + normalize_alias(new["name"])
    return None


# —— 新建项目 ——
@dataclass
class NewItemSpec:
    key: str                 # new:<归一化名称>
    name: str
    std_unit: Optional[str]
    result_type: str
    context: str
    base_code: Optional[str] = None   # 从哪个字典项目“手动创建新单位和范围”来的
    ref_text: Optional[str] = None    # 那时填的参考范围，以后选这个单位时自动填入
    category: Optional[str] = None    # 用户在修改框选的指标类别编码；None = 自动（新单位沿用字典项目的类别）


def new_item_specs(items: list[dict[str, Any]]) -> list[NewItemSpec]:
    """要新建的项目（同名只建一个）。"""
    out: dict[str, NewItemSpec] = {}
    for it in items:
        key = item_key(it)
        if not key or not key.startswith(NEW_PREFIX):
            continue
        new = it["new_item"]
        if key in out:  # 同名的只建一个；其中一行选了类别就用它
            if new.get("category") and not out[key].category:
                out[key].category = new["category"]
            continue
        unit = normalize_unit(new.get("unit") or it.get("unit") or it.get("unit_raw")) or None
        rt = it.get("result_type") or ResultType.numeric.value
        out[key] = NewItemSpec(key, new["name"].strip(), unit,
                               rt if rt != ResultType.range.value else ResultType.numeric.value, context_of(it),
                               new.get("base") or None, (it.get("ref_text") or None) if new.get("base") else None,
                               None if new.get("base") else (new.get("category") or None))
    return list(out.values())


# —— 单位换算 ——
@dataclass
class Standardized:
    value_std: Optional[float]
    unit_std: Optional[str]
    ref_low: Optional[float]
    ref_high: Optional[float]
    problem: Optional[str] = None   # 换算不了：不能入库


def _unit_of(it: dict[str, Any]) -> str:
    """第 7 步确定的单位；未匹配字典的项目（新建）用原文的标准写法。"""
    if it.get("unit"):
        return it["unit"]
    return normalize_unit(it.get("unit_raw")) if not it.get("item_code") else ""


def standardize(it: dict[str, Any], code: str, std_unit: Optional[str],
                conversions: list[Conversion]) -> Standardized:
    v, lo, hi = it.get("value_num"), it.get("ref_low"), it.get("ref_high")
    numeric = it.get("result_type") in (ResultType.numeric.value, ResultType.range.value) and v is not None
    if not std_unit:  # 比值、定性等没有标准单位的项目：原样保存
        return Standardized(v if numeric else None, None, lo, hi)
    unit = _unit_of(it)
    name = it.get("item_name") or it.get("raw_name") or ""
    if not unit:
        if numeric:
            return Standardized(None, None, None, None, f"{name}：单位不确定，请点“修改”选择单位")
        return Standardized(None, None, None, None)  # 定性结果不需要单位；参考范围不是数字

    def conv(x: Optional[float]) -> Optional[float]:
        return None if x is None else convert(x, unit, std_unit, code, conversions)

    if numeric:
        vs = conv(v)
        if vs is None:
            return Standardized(None, None, None, None, f"{name}：单位 {unit} 无法换算到 {std_unit}，请点“修改”选择单位")
        return Standardized(vs, std_unit, conv(lo), conv(hi))
    return Standardized(None, None, conv(lo), conv(hi))


def unit_problems(items: list[dict[str, Any]], std_units: dict[str, Optional[str]],
                  conversions: list[Conversion]) -> list[str]:
    """确认前要拦下的单位问题（每项一句）。std_units：项目编码 → 标准单位
    （已存在的同名自定义项目可用 new:<名称> 作键，按它的标准单位换算）。"""
    out = []
    for it in items:
        key = item_key(it)
        if not key:
            continue
        if key in std_units:
            std = std_units[key]
        else:
            std = new_item_specs([it])[0].std_unit if key.startswith(NEW_PREFIX) else None
        p = standardize(it, key, std, conversions).problem
        if p:
            out.append(p)
    return out


def auto_new_units(items: list[dict[str, Any]], std_units: dict[str, Optional[str]],
                   conversions: list[Conversion], names: dict[str, str]) -> list[dict[str, Any]]:
    """“确认提交”时（2026-11-21，用户决定：黄色不拦）：已对应指标、但单位换算不到它的标准单位（或没认出来）的数值项目，
    按报告上印的单位自动“新建单位”——和核对页“手动创建新单位”一样：单独的自建项目“名称（单位）”，
    base = 原指标，页面上仍显示原指标名。报告上没印单位的不动（仍请用户选，不替用户猜单位）。返回新列表。"""
    out = []
    for it in items:
        key = item_key(it)
        if key and not key.startswith(NEW_PREFIX) and not it.get("base_code"):
            unit = normalize_unit(it.get("unit") or it.get("unit_raw")) or ""
            if unit and standardize(it, key, std_units.get(key), conversions).problem:
                name = names.get(key, key)
                it = {**it, "new_item": {"name": f"{name}（{unit}）"[:64], "unit": unit, "base": key},
                      "item_code": None, "user_item_code": None, "base_code": key, "base_name": name,
                      "auto_unit": True}
        out.append(it)
    return out


# —— 拆成入库行 ——
@dataclass
class ResultRow:
    draft_item_id: int
    item_code: str           # 或 new:<名称>
    raw_name: str
    raw_code: Optional[str]
    raw_value: str
    result_type: str
    value_num: Optional[float]
    comparator: Optional[str]
    value_text: Optional[str]
    unit_raw: Optional[str]
    value_std: Optional[float]
    unit_std: Optional[str]
    ref_low: Optional[float]
    ref_high: Optional[float]
    ref_text: Optional[str]
    flag_raw: Optional[str]
    flag: str
    is_abnormal: bool
    ocr_line_ids: list[int]
    bbox: Optional[list]
    validation_status: str
    was_edited: bool
    item_name: str = ""

    def db_fields(self) -> dict[str, Any]:
        """TestResult 的列（不含 report_id、member_id、item_id、sampled_at）。"""
        d = {k: getattr(self, k) for k in (
            "raw_name", "raw_code", "raw_value", "result_type", "value_num", "comparator", "value_text", "unit_raw",
            "value_std", "unit_std", "ref_low", "ref_high", "ref_text", "flag_raw", "flag", "is_abnormal",
            "ocr_line_ids", "bbox", "validation_status", "was_edited")}
        d["ocr_line_ids"] = d["ocr_line_ids"] or None
        return d


def _validation(it: dict[str, Any]) -> str:
    codes = {i.get("code") for i in it.get("issues") or []}
    if "not_located" in codes:
        return ValidationStatus.not_found.value
    if "low_confidence" in codes:
        return ValidationStatus.low_confidence.value
    return ValidationStatus.ok.value


def build_rows(items: list[dict[str, Any]], std_units: dict[str, Optional[str]], high_is_normal: dict[str, bool],
               conversions: list[Conversion]) -> list[ResultRow]:
    """草稿项目 → 入库行。单位没认出来 / 换算不了的（2026-11-22 起不拦确认）：value_std、unit_std 和换算后的
    参考范围为空，原值和原单位照存（趋势表里列出，不画进图）。连名称都没有、建不了指标的项目跳过。"""
    specs = {s.key: s for s in new_item_specs(items)}
    out = []
    for it in items:
        key = item_key(it)
        if key is None:
            continue
        std = std_units[key] if key in std_units else (specs[key].std_unit if key in specs else None)
        st = standardize(it, key, std, conversions)
        rt = it.get("result_type") or ResultType.text.value
        try:
            j = judge(rt, value_num=it.get("value_num"), comparator=it.get("comparator"),
                      value_text=it.get("value_text"), ref_low=it.get("ref_low"), ref_high=it.get("ref_high"),
                      ref_text=it.get("ref_text"), flag_raw=it.get("flag_raw"),
                      high_is_normal=high_is_normal.get(key, False))
            flag, abnormal = j.direction.value, j.is_abnormal
        except ValueError:
            flag, abnormal = FlagDirection.none.value, False
        out.append(ResultRow(
            draft_item_id=it["id"], item_code=key, raw_name=it.get("raw_name") or it.get("item_name") or "",
            raw_code=it.get("raw_code"), raw_value=it.get("raw_value") or "", result_type=rt,
            value_num=it.get("value_num"), comparator=it.get("comparator"), value_text=it.get("value_text"),
            unit_raw=it.get("unit_raw"), value_std=st.value_std, unit_std=st.unit_std,
            ref_low=st.ref_low, ref_high=st.ref_high, ref_text=it.get("ref_text"), flag_raw=it.get("flag_raw"),
            flag=flag, is_abnormal=abnormal, ocr_line_ids=list(it.get("line_ids") or []), bbox=it.get("bbox"),
            validation_status=_validation(it), was_edited=bool(it.get("edited") or it.get("added")),
            item_name=it.get("item_name") or (it.get("new_item") or {}).get("name") or it.get("raw_name") or ""))
    return out


# —— 去重 ——
@dataclass(frozen=True)
class Existing:
    """已入库的一条结果（同成员、同采样日期）。"""
    id: int
    report_id: int
    item_code: str
    result_type: str
    value_num: Optional[float]
    comparator: Optional[str]
    value_text: Optional[str]
    value_std: Optional[float]
    unit_std: Optional[str]
    raw_value: str
    unit_raw: Optional[str] = None


def _cmp_value(r) -> tuple:
    """用于比较的结果：数值按标准单位；定性按 阴性/阳性/弱阳性 归类；文本原样。"""
    rt = r.result_type
    if rt in (ResultType.numeric.value, ResultType.range.value) and r.value_num is not None:
        if r.value_std is not None:
            return ("num", r.comparator or "", r.unit_std or "", r.value_std)
        return ("num", r.comparator or "", normalize_unit(r.unit_raw), r.value_num)
    if rt == ResultType.qualitative.value:
        cls = classify_qualitative(r.value_text or r.raw_value)
        if cls != "unknown":
            return ("qual", cls)
    return ("text", normalize_alias(r.value_text or r.raw_value or ""))


def same_value(a, b) -> bool:
    x, y = _cmp_value(a), _cmp_value(b)
    if x[0] == "num" and y[0] == "num":
        return x[1:3] == y[1:3] and math.isclose(x[3], y[3], rel_tol=1e-6, abs_tol=1e-9)
    return x == y


@dataclass
class Duplicate:
    row: ResultRow
    kind: str                                   # same / conflict
    existing: list[Existing] = field(default_factory=list)      # 已入库的（其他报告）
    earlier: list[ResultRow] = field(default_factory=list)      # 本报告前面的同一项目

    @property
    def can_replace(self) -> bool:
        return bool(self.existing)


def find_duplicates(rows: list[ResultRow], existing: list[Existing]) -> list[Duplicate]:
    """rows 按顺序与已入库的结果、以及本报告前面的行比较。同值 → same（跳过）；只有不同值 → conflict。"""
    out = []
    seen: list[ResultRow] = []
    for r in rows:
        ex = [e for e in existing if e.item_code == r.item_code]
        before = [s for s in seen if s.item_code == r.item_code]
        seen.append(r)
        if any(same_value(r, e) for e in ex) or any(same_value(r, s) for s in before):
            out.append(Duplicate(r, "same", [e for e in ex if same_value(r, e)], [s for s in before if same_value(r, s)]))
        elif ex or before:
            out.append(Duplicate(r, "conflict", ex, before))
    return out


@dataclass
class StorePlan:
    insert: list[ResultRow]
    delete_ids: list[int]          # 被“替换”的已入库结果
    skipped_same: list[Duplicate]
    skipped_user: list[ResultRow]


def plan_store(rows: list[ResultRow], dups: list[Duplicate], decisions: dict[int, str]) -> StorePlan:
    """decisions：draft_item_id → keep / replace / skip（冲突项；没给的按 keep）。"""
    by_id = {d.row.draft_item_id: d for d in dups}
    insert, delete, same, user_skip = [], [], [], []
    for r in rows:
        d = by_id.get(r.draft_item_id)
        if d is None:
            insert.append(r)
        elif d.kind == "same":
            same.append(d)
        else:
            choice = decisions.get(r.draft_item_id, KEEP)
            if choice == SKIP:
                user_skip.append(r)
                continue
            if choice == REPLACE and d.can_replace:
                delete += [e.id for e in d.existing]
            insert.append(r)
    return StorePlan(insert, list(dict.fromkeys(delete)), same, user_skip)


# —— 别名 ——
@dataclass
class AliasAction:
    alias: str
    alias_norm: str
    context: str
    item_code: str                 # 或 new:<名称>
    conflict_with: Optional[str] = None   # 已属于的其他项目（不覆盖）
    source: str = "user"           # user = 用户在“修改”里选的；new_item = 新建指标时存的名称/原文


# ItemAlias.source：用户选的标准项目 / 新建指标（含 AI 译名）时自动存的名称和原文
ALIAS_SOURCE_USER = "user"
ALIAS_SOURCE_NEW = "new_item"
LEGACY_NEW_SECONDS = 60  # 旧数据（都记为 user）：和自建指标同一次入库建的别名 = 新建指标时存的


def is_user_choice(source: str, item_is_custom: bool, alias_created: Any = None, item_created: Any = None) -> bool:
    """这条账户别名是不是用户自己选的对应关系（核对页“按你以前的选择”重点核对）。
    新建指标时自动存的名称/原文不算：以后遇到同样的名称就像字典写法一样直接匹配，不标黄。"""
    if source != ALIAS_SOURCE_USER:
        return False
    if item_is_custom and alias_created is not None and item_created is not None:
        try:
            if abs((alias_created - item_created).total_seconds()) <= LEGACY_NEW_SECONDS:
                return False
        except TypeError:  # 一个带时区一个不带
            a, b = alias_created.replace(tzinfo=None), item_created.replace(tzinfo=None)
            if abs((a - b).total_seconds()) <= LEGACY_NEW_SECONDS:
                return False
    return True


def _strip_markers(name: str) -> str:
    from app.services.verify import _MARKERS
    import unicodedata
    return _MARKERS.sub("", unicodedata.normalize("NFKC", name or "")).strip()


def alias_plan(items: list[dict[str, Any]], index: dict[tuple[str, str], str],
               item_contexts: dict[str, str]) -> list[AliasAction]:
    """要保存的用户别名。index：(alias_norm, context) → 项目编码（含已有用户别名）。
    item_contexts：项目编码 → 该项目的样本语境。返回的动作里 conflict_with 不为空的不保存，只提示。"""
    from app.services.verify import _find, name_variants

    out: dict[tuple[str, str], AliasAction] = {}

    def add(name: str, code: str, context: str, source: str = ALIAS_SOURCE_USER) -> None:
        alias = _strip_markers(name)
        n = normalize_alias(alias)
        if not n or n in AMBIGUOUS_ALIASES or (n, context) in out:
            return
        owner = index.get((n, context))
        if owner == code:
            return
        out[(n, context)] = AliasAction(alias[:64], n, context, code, owner, source)

    for it in items:
        key = item_key(it)
        raw = it.get("raw_name") or ""
        if it.get("base_code") or (it.get("new_item") or {}).get("base"):
            continue  # 用了自己新增的单位：名称还是原来字典项目的，不存别名（否则会把字典项目的名称抢走）
        if key and key.startswith(NEW_PREFIX):
            ctx = context_of(it)
            add(it["new_item"]["name"], key, ctx, ALIAS_SOURCE_NEW)
            if raw:
                add(raw, key, ctx, ALIAS_SOURCE_NEW)
        elif key and it.get("user_item_code") == key and raw:
            ctx = item_contexts.get(key, "")
            # 名称原文（去标记、括号、“测定”等变体）本来就能查到这个项目：不用存
            if _find(index, name_variants(raw), context_of(it)) == key:
                continue
            add(raw, key, ctx)
    return list(out.values())
