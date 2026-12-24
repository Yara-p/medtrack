"""检查单列表的排序（纯函数，tests/test_report_sort.py）。

采样日期：已确认的用 Report.sampled_at；其他状态从草稿里取（含核对页上改过的日期）。
没有采样日期的检查单不管哪种顺序都排在最后；同一天的、以及没有日期的，按上传时间新→旧。
"""
from datetime import date, datetime
from typing import Any, Callable, Optional, Sequence, TypeVar

from app.services.review import effective_meta

SORTS = ("uploaded", "sampled_desc", "sampled_asc")
DEFAULT_SORT = "uploaded"

T = TypeVar("T")


def clean_sort(value: str) -> str:
    """查询参数 ?sort= → 认识的值，否则默认（上传时间）。"""
    return value if value in SORTS else DEFAULT_SORT


def sampled_date(report: Any) -> Optional[date]:
    """检查单的采样日期：Report.sampled_at，没有就看草稿（识别结果 + 用户修改）。"""
    if report.sampled_at:
        return report.sampled_at.date()
    raw = effective_meta(report.draft_json or {}).get("sampled_at")
    try:
        return datetime.fromisoformat(raw).date() if raw else None
    except (TypeError, ValueError):
        return None


def sort_reports(reports: Sequence[T], sort: str, sampled: Callable[[T], Optional[date]] = sampled_date) -> list[T]:
    """按 sort 排好的新列表。reports 的元素要有 created_at 和 id。"""
    newest = sorted(reports, key=lambda r: (r.created_at, r.id), reverse=True)  # 上传时间新→旧
    sort = clean_sort(sort)
    if sort == DEFAULT_SORT:
        return newest
    dated = [(sampled(r), r) for r in newest]
    with_date = [x for x in dated if x[0] is not None]
    # 稳定排序：同一天的保持上传时间新→旧
    with_date.sort(key=lambda x: x[0] if sort == "sampled_asc" else -x[0].toordinal())
    return [r for _, r in with_date] + [r for d, r in dated if d is None]
