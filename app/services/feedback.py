"""使用反馈的选项和表单校验。纯函数，不依赖数据库。"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

# 功能选项（代码 → 显示名称），顺序即页面顺序
FEATURES = {
    "photo": "拍照 / 相册识别",
    "pdf": "上传 PDF",
    "manual": "手动录入",
    "review": "核对确认",
    "abnormal": "异常指标汇总",
    "items": "指标说明",
    "members": "家庭成员管理",
    "trend": "趋势图",
    "assistant": "AI健康助手",
}
IMPROVE_EXTRA = {"other": "其他"}  # 只出现在“需要改进”里
MAX_MESSAGE = 2000


@dataclass
class FeedbackForm:
    favorites: list[str] = field(default_factory=list)
    improvements: list[str] = field(default_factory=list)
    message: str = ""


def parse_feedback(favorites: list[str], improvements: list[str], message: str) -> tuple[FeedbackForm, dict[str, str]]:
    """返回（表单, 错误）。不认识的选项直接丢掉；三项至少填一项。"""
    fav = [c for c in FEATURES if c in set(favorites)]
    imp = [c for c in {**FEATURES, **IMPROVE_EXTRA} if c in set(improvements)]
    msg = (message or "").strip()
    form = FeedbackForm(fav, imp, msg)
    errors: dict[str, str] = {}
    if len(msg) > MAX_MESSAGE:
        errors["message"] = f"详细描述最多 {MAX_MESSAGE} 字（现在 {len(msg)} 字）"
    if not (fav or imp or msg):
        errors["form"] = "请至少选一项或写几句话"
    return form, errors


def labels(codes: list[str]) -> list[str]:
    names = {**FEATURES, **IMPROVE_EXTRA}
    return [names.get(c, c) for c in codes]


def is_author(username: Optional[str], author_username: str) -> bool:
    """作者账号在 .env 里设置（AUTHOR_USERNAME）；没设置时谁都不是作者。用户名区分大小写。"""
    return bool(author_username) and username == author_username


def tally(entries: list[tuple[list[str], list[str]]]) -> tuple[list[dict], list[dict]]:
    """entries：每条留言的（最喜欢, 需要改进）。返回两组 [{code, label, count, pct}]，按次数从多到少，
    次数相同按选项顺序；pct 是相对最多那一项的百分比（横向条形图的长度），没人选时为 0。"""
    def rows(options: dict[str, str], pick) -> list[dict]:
        counts = {c: sum(c in pick(e) for e in entries) for c in options}
        top = max(counts.values(), default=0)
        out = [{"code": c, "label": options[c], "count": n, "pct": round(n * 100 / top) if top else 0}
               for c, n in counts.items()]
        return sorted(out, key=lambda r: -r["count"])  # sorted 稳定：同次数保持选项顺序

    return rows(FEATURES, lambda e: e[0]), rows({**FEATURES, **IMPROVE_EXTRA}, lambda e: e[1])
