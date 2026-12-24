"""手动录入化验数据 → 草稿（与识别流程相同的 draft_json 第 1 版结构）。纯函数，不依赖数据库。

手动录入没有图片：项目的 image_id / page_no / bbox 为空，line_ids 为空列表，草稿带 "source": "manual"。
之后照常调用 verify.verify_draft（没有行可复核，只做字典匹配和单位核对），进入“待确认”。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time
from typing import Any, Optional

from app.enums import ResultType
from app.services.extraction import DRAFT_VERSION, issue, parse_result, resolve_reference

SOURCE = "manual"
SAMPLE_TYPES = {"blood": "血液", "urine": "尿液", "stool": "粪便", "other": "其他"}
MAX_ROWS = 200
MAX_LEN = {"name": 64, "value": 32, "unit": 32, "ref": 64, "hospital": 128}


@dataclass
class ManualRow:
    name: str = ""
    value: str = ""
    unit: str = ""
    ref: str = ""
    sample_type: str = "blood"

    @property
    def empty(self) -> bool:
        return not (self.name or self.value or self.unit or self.ref)


@dataclass
class ManualForm:
    hospital: str = ""
    sampled_date: str = ""  # YYYY-MM-DD（<input type="date">）；只要日期，不录时间
    member_id: str = ""
    rows: list[ManualRow] = field(default_factory=list)


def _clean(s: Optional[str]) -> str:
    return " ".join((s or "").split())


def make_rows(names, values, units, refs, sample_types) -> list[ManualRow]:
    """把表单里同名字段的列表按位置配成行（每行的输入框都会提交，列表长度一致）。"""
    n = max(len(names), len(values), len(units), len(refs), len(sample_types), 0)

    def at(xs, i, default=""):
        return xs[i] if i < len(xs) else default

    return [ManualRow(_clean(at(names, i)), _clean(at(values, i)), _clean(at(units, i)), _clean(at(refs, i)),
                      at(sample_types, i, "blood") if at(sample_types, i, "blood") in SAMPLE_TYPES else "blood")
            for i in range(n)]


def parse_sampled_at(d: str, today: date) -> tuple[Optional[datetime], Optional[str]]:
    """返回（采样日期, 错误）。只要日期，存成当天 00:00。"""
    if not d:
        return None, "请填写采样日期"
    try:
        day = date.fromisoformat(d)
    except ValueError:
        return None, "采样日期格式不对"
    if day > today:
        return None, "采样日期不能晚于今天"
    if day.year < 1900:
        return None, "采样日期不对"
    return datetime.combine(day, time()), None


def validate(form: ManualForm, today: date) -> tuple[dict[str, Any], list[ManualRow]]:
    """返回（错误, 要保存的行）。错误：{"sampled_at": 文字, "hospital": 文字, "rows": {行下标: 文字}, "form": 文字}。"""
    errors: dict[str, Any] = {}
    _, err = parse_sampled_at(form.sampled_date, today)
    if err:
        errors["sampled_at"] = err
    if len(form.hospital) > MAX_LEN["hospital"]:
        errors["hospital"] = f"医院名称最多 {MAX_LEN['hospital']} 个字"
    row_errors: dict[int, str] = {}
    kept = []
    for i, r in enumerate(form.rows):
        if r.empty:
            continue
        if not r.name:
            row_errors[i] = "请填写项目名称"
        elif not r.value:
            row_errors[i] = "请填写结果"
        elif any(len(getattr(r, k)) > n for k, n in MAX_LEN.items() if k != "hospital"):
            row_errors[i] = "内容太长"
        else:
            kept.append(r)
    if row_errors:
        errors["rows"] = row_errors
    if not kept and not row_errors:
        errors["form"] = "请至少录入一个项目"
    elif len(kept) > MAX_ROWS:
        errors["form"] = f"一次最多录入 {MAX_ROWS} 个项目"
    return errors, kept


def age_on(birth: Optional[date], day: date) -> Optional[int]:
    if birth is None:
        return None
    return day.year - birth.year - ((day.month, day.day) < (birth.month, birth.day))


def build_item(n: int, r: ManualRow, age: Optional[int] = None, sex: Optional[str] = None) -> dict[str, Any]:
    """age / sex：所选家庭成员在采样日的年龄、性别，只用来给分段的参考范围（男/女、≥60岁、健康人）选默认一段。"""
    res = parse_result(r.value)
    ref, ref_options, options_issue = resolve_reference(r.ref or None, age, sex)
    issues = [options_issue] if options_issue else []
    if res.result_type is ResultType.text:
        issues.append(issue("result_unparsed", "yellow", f"结果“{r.value}”不是常见格式，请核对"))
    if r.ref and not ref.parsed:
        issues.append(issue("ref_unparsed", "yellow", f"参考范围“{r.ref}”无法解析，请核对"))
    return {
        "id": n, "image_id": None, "page_no": None, "row": n,
        "raw_name": r.name, "raw_code": None, "raw_value": r.value,
        "unit_raw": r.unit or None, "ref_text": r.ref or None, "ref_options": ref_options,
        "flag_raw": res.flag or ref.flag, "sample_type": r.sample_type,
        "result_type": res.result_type.value, "value_num": res.value_num,
        "comparator": res.comparator.value if res.comparator else None, "value_text": res.value_text,
        "ref_low": ref.low, "ref_high": ref.high,
        "line_ids": [], "bbox": None, "issues": issues,
    }


def build_manual_draft(form: ManualForm, today: date, birth_date: Optional[date] = None,
                       sex: Optional[str] = None) -> tuple[Optional[dict[str, Any]], dict[str, Any]]:
    """返回（草稿, 错误）。有错误时草稿为 None。草稿还没经过 verify_draft。
    birth_date / sex：所选家庭成员的资料（没选成员就是 None）。"""
    errors, rows = validate(form, today)
    if errors:
        return None, errors
    sampled_at, _ = parse_sampled_at(form.sampled_date, today)
    raw = form.sampled_date
    meta = {
        "sampled_at": sampled_at.isoformat(), "sampled_at_raw": raw, "sampled_at_label": "采样日期",
        "sampled_at_line_id": None, "sampled_at_candidates": [sampled_at.isoformat()],
        "sampled_at_issue": None,
        "hospital_name": form.hospital or None, "hospital_line_id": None,
        "patient_name": None, "patient_sex": None,
    }
    draft = {"version": DRAFT_VERSION, "source": SOURCE, "model": None, "extracted": [],
             "meta": meta,
             "items": [build_item(n, r, age_on(birth_date, sampled_at.date()), sex) for n, r in enumerate(rows, 1)]}
    return draft, {}


def is_manual(draft: Optional[dict]) -> bool:
    return bool(draft) and draft.get("source") == SOURCE


def form_from_draft(draft: dict[str, Any], member_id: Optional[int]) -> ManualForm:
    """修改已录入的数据：用用户原来填的内容（核对前的单位、参考范围）预填表单。"""
    meta = draft.get("meta") or {}
    d = datetime.fromisoformat(meta["sampled_at"]).date().isoformat() if meta.get("sampled_at") else ""
    rows = []
    for it in draft.get("items", []):
        orig = it.get("llm_raw") or it
        rows.append(ManualRow(it.get("raw_name") or "", it.get("raw_value") or "", orig.get("unit_raw") or "",
                              orig.get("ref_text") or "", it.get("sample_type") or "blood"))
    return ManualForm(meta.get("hospital_name") or "", d, str(member_id or ""), rows)


# —— 录入时的项目提示（名称、别名、缩写、类别都能搜，选中后带出默认单位和标本）——
# 页面把 build_catalog 的结果当 JSON 带上，搜索在浏览器里做（manual.html）；search_catalog 是同样规则的
# Python 版，供测试用。改规则时两边一起改。
CATEGORY_KEYWORDS = {
    "blood_routine": ["血常规", "血象"], "urine_routine": ["尿常规"], "stool_routine": ["便常规", "大便常规", "粪便常规"],
    "liver": ["肝功", "肝功能"], "kidney": ["肾功", "肾功能"], "lipid": ["血脂", "血脂四项"],
    "glucose": ["血糖", "糖代谢"], "electrolyte": ["电解质"], "thyroid": ["甲功", "甲状腺功能", "甲状腺"],
    "coagulation": ["凝血", "凝血功能"], "cardiac": ["心肌酶", "心肌标志物"], "inflammation": ["炎症"],
    "tumor_marker": ["肿瘤标志物", "肿标"], "infection": ["乙肝五项", "两对半", "感染筛查"],
    "hormone": ["激素", "性激素"], "vitamin_mineral": ["维生素", "微量元素"],
}
CONTEXT_SAMPLE = {"urine": "urine", "stool": "stool"}  # 其余为血液


@dataclass
class CatalogSource:
    code: str
    name: str
    abbr: str = ""
    unit: str = ""
    context: str = ""
    categories: list[tuple[str, str]] = field(default_factory=list)  # [(code, 中文名)]
    aliases: list[str] = field(default_factory=list)
    sort: int = 0
    typical: str = ""  # 常用参考范围（标准单位），见 typical_text


# 只用来核对数量级、不适合当“常用范围”给人看的项目（随机血糖 3.9–11.1 不是参考范围）
TYPICAL_HINT_SKIP = {"GLU_RANDOM"}


def _fmt(x: float) -> str:
    return f"{x:g}"


def typical_text(code: str, low: Optional[float], high: Optional[float]) -> str:
    """data/typical_ranges.csv 的范围写成提示文字（标准单位）：3.9-6.1、<7.8（下限为 0 或空）、≥90（只有下限）。
    只作提示，不填进参考范围框 —— 化验单上印的范围才是依据。"""
    if code in TYPICAL_HINT_SKIP:
        return ""
    if high is not None and low:
        return f"{_fmt(low)}-{_fmt(high)}"
    if high is not None:
        return f"<{_fmt(high)}"
    if low:
        return f"≥{_fmt(low)}"
    return ""


def build_catalog(sources: list[CatalogSource]) -> list[dict[str, Any]]:
    """[{code, name, unit, sample, typical, keys: [[归一化写法, 原文]], cats: [[归一化关键词, 类别名]]}]，按字典顺序。"""
    from app.services.text_norm import normalize_alias

    out = []
    for s in sorted(sources, key=lambda s: (s.sort, s.code)):
        texts = [s.name, s.abbr, *s.aliases]
        keys = list({normalize_alias(t): t for t in texts if t and normalize_alias(t)}.items())
        cats = []
        for code, cname in s.categories:
            for kw in [cname, *CATEGORY_KEYWORDS.get(code, [])]:
                cats.append([normalize_alias(kw), cname])
        out.append({"code": s.code, "name": s.name, "unit": s.unit or "", "sample": CONTEXT_SAMPLE.get(s.context, "blood"),
                    "typical": s.typical, "cat": s.categories[0][1] if s.categories else "",  # 核对页显示所属类别
                    "keys": [list(k) for k in keys], "cats": cats})
    return out


def search_catalog(catalog: list[dict[str, Any]], query: str, limit: int = 8) -> list[dict[str, Any]]:
    """名称/别名/缩写：完全一致 > 开头一致 > 包含；之后是类别关键词（“血脂”列出血脂类的项目）。
    显示：名称本身不含所输入的字时，带上包含它的最长别名（输入“血糖” → “葡萄糖（空腹血糖）”）。"""
    from app.services.text_norm import normalize_alias

    q = normalize_alias(query or "")
    if not q:
        return []
    hits = []
    for order, it in enumerate(catalog):
        rank, label = None, ""
        matched = [(k, t) for k, t in it["keys"] if q in k]
        if matched:
            rank = min(0 if k == q else 1 if k.startswith(q) else 2 for k, _ in matched)
            if q not in normalize_alias(it["name"]):
                label = max((t for _, t in matched), key=len)
        else:
            cat = next((c for k, c in it["cats"] if q in k or (len(k) >= 2 and k in q)), None)
            if cat:
                rank, label = 3, f"类别：{cat}"
        if rank is not None:
            hits.append((rank, order, {**it, "label": label}))
    return [h for _, _, h in sorted(hits, key=lambda h: (h[0], h[1]))][:limit]
