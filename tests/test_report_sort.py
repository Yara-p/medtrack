from dataclasses import dataclass
from datetime import date, datetime
from typing import Optional

from app.services.report_sort import clean_sort, sampled_date, sort_reports


@dataclass
class R:
    id: int
    created_at: datetime
    sampled_at: Optional[datetime] = None
    draft_json: Optional[dict] = None


def _reports():
    return [
        R(1, datetime(2026, 1, 1), sampled_at=datetime(2025, 6, 1)),
        R(2, datetime(2026, 1, 2)),  # 没有日期
        R(3, datetime(2026, 1, 3), draft_json={"meta": {"sampled_at": "2025-03-01T08:30:00"}}),
        R(4, datetime(2026, 1, 4), sampled_at=datetime(2025, 6, 1)),  # 和 1 同一天
        R(5, datetime(2026, 1, 5), draft_json={"meta": {}, "review": {"meta": {"sampled_at": "2025-09-01T00:00:00"}}}),
        R(6, datetime(2026, 1, 6), draft_json={"meta": {"sampled_at": None}}),  # 没有日期
    ]


def ids(rs):
    return [r.id for r in rs]


def test_default_is_upload_time_newest_first():
    assert ids(sort_reports(_reports(), "uploaded")) == [6, 5, 4, 3, 2, 1]
    assert ids(sort_reports(_reports(), "")) == [6, 5, 4, 3, 2, 1]
    assert ids(sort_reports(_reports(), "bogus")) == [6, 5, 4, 3, 2, 1]


def test_sampled_desc_undated_last():
    assert ids(sort_reports(_reports(), "sampled_desc")) == [5, 4, 1, 3, 6, 2]


def test_sampled_asc_undated_still_last():
    assert ids(sort_reports(_reports(), "sampled_asc")) == [3, 4, 1, 5, 6, 2]


def test_sampled_date_sources():
    rs = {r.id: r for r in _reports()}
    assert sampled_date(rs[1]) == date(2025, 6, 1)
    assert sampled_date(rs[2]) is None
    assert sampled_date(rs[3]) == date(2025, 3, 1)
    assert sampled_date(rs[5]) == date(2025, 9, 1)  # 核对页上改过的日期
    assert sampled_date(R(9, datetime(2026, 1, 1), draft_json={"meta": {"sampled_at": "garbage"}})) is None


def test_clean_sort():
    assert clean_sort("sampled_asc") == "sampled_asc"
    assert clean_sort("x") == "uploaded"
