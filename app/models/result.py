"""单项检验结果。只在用户确认后写入；确认前的数据在 Report.draft_json。"""
from datetime import datetime
from typing import TYPE_CHECKING, Any, Optional

from pydantic import NaiveDatetime
from sqlalchemy import JSON, Column, Index
from sqlmodel import Field, Relationship, SQLModel

from app.enums import Comparator, FlagDirection, ResultType, ValidationStatus
from app.models._common import utcnow

if TYPE_CHECKING:
    from app.models.item import TestItemMaster
    from app.models.report import Report


class TestResult(SQLModel, table=True):
    __tablename__ = "test_results"
    __table_args__ = (
        # 趋势图与去重都按 成员 + 项目 + 采样时间 查询
        Index("ix_result_member_item_time", "member_id", "item_id", "sampled_at"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    report_id: int = Field(foreign_key="reports.id", index=True)
    member_id: int = Field(foreign_key="family_members.id", index=True)
    item_id: int = Field(foreign_key="test_items.id", index=True)
    sampled_at: NaiveDatetime  # 冗余自 Report（本地时间，不带时区），便于查询

    # —— 原文 ——
    raw_name: str = Field(max_length=64)                         # 报告上的项目名
    raw_code: Optional[str] = Field(default=None, max_length=32)  # 报告上的缩写/代号
    raw_value: str = Field(max_length=128)                       # 报告上的结果原文

    # —— 解析后的结果 ——
    result_type: ResultType
    value_num: Optional[float] = None       # 数值型、区间型的数字部分
    comparator: Optional[Comparator] = None  # 区间型的 < <= > >=
    value_text: Optional[str] = None        # 定性型、文本型

    unit_raw: Optional[str] = Field(default=None, max_length=32)
    value_std: Optional[float] = None       # 换算为标准单位后的数值
    unit_std: Optional[str] = Field(default=None, max_length=32)

    # —— 参考范围（按当次报告保存，不同医院各不相同）——
    ref_low: Optional[float] = None         # 已换算到标准单位
    ref_high: Optional[float] = None
    ref_text: Optional[str] = Field(default=None, max_length=128)  # 原文，如 "3.5-5.5"、"阴性"

    # —— 异常 ——
    flag_raw: Optional[str] = Field(default=None, max_length=8)  # ↑ ↓ H L *
    flag: FlagDirection = FlagDirection.none
    is_abnormal: bool = Field(default=False, index=True)

    # —— 溯源与校验 ——
    ocr_line_ids: Optional[list[int]] = Field(default=None, sa_column=Column(JSON))
    bbox: Optional[list[Any]] = Field(default=None, sa_column=Column(JSON))
    validation_status: ValidationStatus = ValidationStatus.ok
    was_edited: bool = False  # 用户在确认页修改过

    created_at: datetime = Field(default_factory=utcnow)

    report: Optional["Report"] = Relationship(back_populates="results")
    item: Optional["TestItemMaster"] = Relationship(back_populates="results")
