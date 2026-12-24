"""准确率统计（只在测试环境 BENCH_MODE=1 里用，页面 /bench）。纯函数，不依赖数据库。

标准答案 = 用户在核对页上改好、确认过的结果；系统输出 = 修改前的识别结果。核对页本来就记着两者：
- 改过的项：item["original_item"] = 第一次修改前的整项快照（识别结果），item 本身 = 改好的；
- 删掉的项：在 draft["removed"]（系统多识别的）；
- 补上的项：item["added"]（系统漏识别的）；
- 没改的项：识别结果就是对的（所以确认前要把每一行都看过）；
- 报告信息：draft["meta"] = 识别结果，review.effective_meta(draft) = 改好的。
只点“修改”保存、内容没变的，不算错（比较的是规范化后的值）。
"""
from __future__ import annotations

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Optional

from app.services.abnormal import classify_qualitative
from app.services.review import effective_meta, row_reasons
from app.services.units import normalize_unit

FIELDS = ("item", "result", "unit", "ref")
FIELD_LABELS = {"item": "指标", "result": "结果", "unit": "单位", "ref": "参考范围"}
NEW = "new"   # 没有对应指标（新建的项目，或识别时没找到）

# 核对页提示的原因（issue code → 页面上显示的说明）
REASON_LABELS = {
    "user_alias": "按用户以前的选择匹配（重点核对）",
    "duplicate": "同一份检查单里重复",
    "code_truncated": "名称不完整，按缩写匹配（重点核对）",
    "low_confidence": "识别把握较低",
    "unmatched": "没有找到对应指标",
    "llm_match": "本地模型按名称含义对应",
    "unit_sibling": "百分比/绝对值按单位改对",
    "llm_new": "指标库里没有，按本地模型的中文名新建",
    "name_misread": "名称可能识别错",
    "name_code_mismatch": "名称和缩写指向不同指标",
    "name_from_row": "名称取自本行",
    "field_not_in_row": "字段在这一行里找不到",
    "value_fuzzy": "结果只近似找到",
    "not_located": "结果在原图里找不到",
    "row_invalid": "行号不存在",
    "result_unparsed": "结果格式少见",
    "result_is_range": "名称和结果可能粘在一起",
    "ref_unparsed": "参考范围无法解析",
    "ref_misplaced": "参考范围位置不对",
    "ref_missing": "参考范围是补上的",
    "ref_options": "参考范围分段",
    "ref_rows_unverified": "跨行参考范围对不上",
    "ref_arrow": "参考范围里的箭头已去掉",
    "ref_reocr": "参考范围已重新识别",
    "ref_suspect": "参考范围可疑",
    "unit_guessed": "单位按数值大小推断",
    "unit_ambiguous": "单位不确定",
    "unit_unknown": "单位不认识",
    "unit_inferred": "原图没有单位",
    "unit_magnitude": "单位和数值大小不符",
    "unit_misplaced": "单位位置不对",
    "unit_missing": "单位是补上的",
    "formula_mismatch": "计算公式对不上",
    "magnitude": "数值大小异常",
    "flag_conflict": "报告箭头与判断不一致",
}


# —— 比较用的规范化 ——
def _fold(text: Optional[str]) -> str:
    s = unicodedata.normalize("NFKC", text or "").lower()
    s = re.sub(r"\s+", "", s)
    return re.sub(r"[~～—–－]", "-", s)


def _num(x: Any) -> Optional[float]:
    return None if x is None else round(float(x), 6)


def item_key(it: dict[str, Any], truth: bool) -> str:
    """这一项对应哪个指标。标准答案：用户选的、自己新增单位所属的字典项目，或 NEW。"""
    if truth:
        if it.get("base_code"):
            return it["base_code"]
        if it.get("new_item"):
            return NEW
        code = it.get("user_item_code") or it.get("item_code")
    else:
        code = it.get("item_code")
    return NEW if not code or code.startswith("CUSTOM_") else code


def result_value(it: dict[str, Any]) -> tuple:
    if it.get("value_num") is not None:
        return ("n", it.get("comparator") or "", _num(it["value_num"]))
    return ("t", _fold(it.get("value_text") or it.get("raw_value")))


def _same_result(a: dict[str, Any], b: dict[str, Any]) -> bool:
    ra, rb = result_value(a), result_value(b)
    if ra == rb:
        return True
    if ra[0] == rb[0] == "t":  # 定性：阴性 / 阴性(-) / - 算同一个；+ 和 ++ 不同
        ca, cb = classify_qualitative(ra[1]), classify_qualitative(rb[1])
        return ca == cb != "unknown" and ra[1].count("+") == rb[1].count("+")
    return False


def unit_value(it: dict[str, Any]) -> str:
    return normalize_unit(it.get("unit") or it.get("unit_raw") or "")


def ref_value(it: dict[str, Any]) -> tuple:
    lo, hi = it.get("ref_low"), it.get("ref_high")
    if lo is not None or hi is not None:
        return ("n", _num(lo), _num(hi))
    return ("t", _fold(it.get("ref_text")))


def direction(it: Optional[dict[str, Any]]) -> Optional[str]:
    ab = (it or {}).get("abnormal")
    return ab.get("direction") if ab else None


def wrong_fields(pred: dict[str, Any], truth: dict[str, Any]) -> list[str]:
    out = []
    if item_key(pred, False) != item_key(truth, True):
        out.append("item")
    if not _same_result(pred, truth):
        out.append("result")
    if unit_value(pred) != unit_value(truth):
        out.append("unit")
    if ref_value(pred) != ref_value(truth):
        out.append("ref")
    return out


def flag_reasons(pred: dict[str, Any]) -> list[str]:
    """系统会不会在核对页高亮这一行，原因是什么（和核对页同一套规则；用户点过“已核对”不算）。"""
    rows = row_reasons({**pred, "checked": False, "status": "yellow"})  # 状态按提示重算，这里只看提示本身
    return list(dict.fromkeys(r["code"] for r in rows))


def shown(it: Optional[dict[str, Any]], truth: bool) -> dict[str, str]:
    """差异表里显示的值。"""
    if it is None:
        return {}
    if truth:
        name = it.get("base_name") or (it.get("new_item") or {}).get("name") or it.get("item_name")
    else:
        name = it.get("item_name")
    return {"item": name or "（没有找到对应指标）", "result": it.get("raw_value") or "",
            "unit": it.get("unit") or it.get("unit_raw") or "", "ref": it.get("ref_text") or ""}


# —— 一份检查单 ——
@dataclass
class ItemScore:
    kind: str                     # ok / wrong / missed（漏识别）/ extra（多识别）
    page_no: Optional[int]
    raw_name: str
    wrong: list[str] = field(default_factory=list)
    pred: dict[str, str] = field(default_factory=dict)
    truth: dict[str, str] = field(default_factory=dict)
    reasons: list[str] = field(default_factory=list)   # 系统的提示（空 = 没高亮）
    abnormal_ok: Optional[bool] = None

    @property
    def flagged(self) -> bool:
        return bool(self.reasons)


@dataclass
class ReportScore:
    items: list[ItemScore]
    date_ok: Optional[bool]
    hospital_ok: Optional[bool]
    pred_date: str = ""
    truth_date: str = ""
    pred_hospital: str = ""
    truth_hospital: str = ""


def _pairs(draft: dict[str, Any]):
    for it in draft.get("items") or []:
        if it.get("added"):
            yield None, it
        elif it.get("original_item"):
            yield it["original_item"], it
        elif it.get("original"):  # 早期草稿只存了几个字段
            yield {**it, **it["original"], "abnormal": None}, it
        else:
            yield it, it
    for it in draft.get("removed") or []:
        if not it.get("added"):
            yield it.get("original_item") or it, None


def score_report(draft: dict[str, Any]) -> ReportScore:
    items = []
    for pred, truth in _pairs(draft):
        base = truth or pred
        sc = ItemScore("ok", base.get("page_no"), (pred or truth).get("raw_name") or "",
                       pred=shown(pred, False), truth=shown(truth, True))
        if pred is None:
            sc.kind = "missed"
        else:
            sc.reasons = flag_reasons(pred)
            if truth is None:
                sc.kind = "extra"
            else:
                sc.wrong = wrong_fields(pred, truth)
                sc.kind = "wrong" if sc.wrong else "ok"
                dp, dt = direction(pred), direction(truth)
                sc.abnormal_ok = None if dp is None or dt is None else dp == dt
        items.append(sc)
    meta, truth_meta = draft.get("meta") or {}, effective_meta(draft)
    pd, td = (meta.get("sampled_at") or "")[:10], (truth_meta.get("sampled_at") or "")[:10]
    ph, th = _fold(meta.get("hospital_name")), _fold(truth_meta.get("hospital_name"))
    return ReportScore(items, (pd == td) if td else None, (ph == th) if th else None,
                       pd, td, meta.get("hospital_name") or "", truth_meta.get("hospital_name") or "")


# —— 合计 ——
def pct(a: int, b: int) -> str:
    return f"{a / b * 100:.1f}%" if b else "—"


@dataclass
class Totals:
    reports: int = 0
    expected: int = 0         # 标准答案的项目数
    found: int = 0            # 系统识别到的（对上的）
    missed: int = 0
    extra: int = 0
    all_ok: int = 0
    field_ok: Counter = field(default_factory=Counter)
    abn_ok: int = 0
    abn_n: int = 0
    problem: int = 0          # 有错的 + 多识别的：应该被高亮
    problem_flagged: int = 0
    ok_flagged: int = 0       # 全对却被高亮（误报）
    ok_reasons: Counter = field(default_factory=Counter)
    problem_unflagged: int = 0
    date_ok: int = 0
    date_n: int = 0
    hosp_ok: int = 0
    hosp_n: int = 0

    def add(self, r: ReportScore) -> None:
        self.reports += 1
        for s in r.items:
            if s.kind != "extra":
                self.expected += 1
            if s.kind == "missed":
                self.missed += 1
                continue
            if s.kind == "extra":
                self.extra += 1
            else:
                self.found += 1
                for f in FIELDS:
                    if f not in s.wrong:
                        self.field_ok[f] += 1
                if s.abnormal_ok is not None:
                    self.abn_n += 1
                    self.abn_ok += s.abnormal_ok
            if s.kind == "ok":
                self.all_ok += 1
                if s.flagged:
                    self.ok_flagged += 1
                    self.ok_reasons.update(s.reasons)
            else:  # wrong / extra
                self.problem += 1
                self.problem_flagged += s.flagged
        self.problem_unflagged = self.problem - self.problem_flagged
        if r.date_ok is not None:
            self.date_n += 1
            self.date_ok += r.date_ok
        if r.hospital_ok is not None:
            self.hosp_n += 1
            self.hosp_ok += r.hospital_ok

    def summary(self) -> dict[str, Any]:
        """页面和导出用的数字。"""
        return {
            "reports": self.reports, "expected": self.expected, "found": self.found, "missed": self.missed,
            "extra": self.extra, "all_ok": self.all_ok,
            "all_ok_rate": pct(self.all_ok, self.expected), "recall": pct(self.found, self.expected),
            "fields": {FIELD_LABELS[f]: pct(self.field_ok[f], self.found) for f in FIELDS},
            "abnormal": pct(self.abn_ok, self.abn_n),
            "flag_recall": pct(self.problem_flagged, self.problem), "problem": self.problem,
            "problem_unflagged": self.problem_unflagged,
            "false_alarm": pct(self.ok_flagged, self.all_ok), "ok_flagged": self.ok_flagged,
            "ok_reasons": [(REASON_LABELS.get(k, k), n) for k, n in self.ok_reasons.most_common()],
            "date": f"{self.date_ok}/{self.date_n}", "hospital": f"{self.hosp_ok}/{self.hosp_n}",
        }


def totals(scores: list[ReportScore]) -> Totals:
    t = Totals()
    for r in scores:
        t.add(r)
    return t


def is_benchable(draft: Optional[dict[str, Any]]) -> bool:
    """确认过（点过“确认提交”）、不是手动录入的检查单才计入。"""
    return bool(draft and draft.get("source") != "manual" and (draft.get("review") or {}).get("reviewed_at"))


def expected_record(draft: dict[str, Any]) -> dict[str, Any]:
    """导出的标准答案（以后自动回归用）：改好的报告信息和每一项，以及当时的识别结果。"""
    meta = effective_meta(draft)

    def row(it: dict[str, Any], truth: bool) -> dict[str, Any]:
        return {"page_no": it.get("page_no"), "section": it.get("section"), "raw_name": it.get("raw_name"),
                "code": item_key(it, truth), **shown(it, truth), "ref_low": it.get("ref_low"),
                "ref_high": it.get("ref_high"), "direction": direction(it)}

    pairs = list(_pairs(draft))
    return {"sampled_at": (meta.get("sampled_at") or "")[:10], "hospital_name": meta.get("hospital_name"),
            "model": draft.get("model"),
            "expected": [row(t, True) for _, t in pairs if t is not None],
            "predicted": [row(p, False) for p, _ in pairs if p is not None]}
