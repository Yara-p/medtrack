"""检查报告与原始图片。报告级字段按需求只保留：采样时间、医院名称。"""
from datetime import datetime
from typing import TYPE_CHECKING, Any, Optional

from pydantic import NaiveDatetime
from sqlalchemy import JSON, Column
from sqlmodel import Field, Relationship, SQLModel

from app.enums import ReportStatus
from app.models._common import utcnow

if TYPE_CHECKING:
    from app.models.result import TestResult
    from app.models.user import FamilyMember


class Report(SQLModel, table=True):
    __tablename__ = "reports"

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="users.id", index=True)
    # 成员在确认页匹配后才确定，上传时可为空
    member_id: Optional[int] = Field(default=None, foreign_key="family_members.id", index=True)

    hospital_name: Optional[str] = Field(default=None, max_length=128)
    # 采样时间：检查单上印的本地时间，不带时区，不做 UTC 换算（否则清晨采样会跨到前一天）
    sampled_at: Optional[NaiveDatetime] = Field(default=None, index=True)

    status: ReportStatus = Field(default=ReportStatus.uploaded, index=True)
    # LLM 抽取 + 校验后的草稿，确认页编辑的就是它；确认后拆成 TestResult 入库
    draft_json: Optional[dict[str, Any]] = Field(default=None, sa_column=Column(JSON))
    error_message: Optional[str] = None

    created_at: datetime = Field(default_factory=utcnow)
    confirmed_at: Optional[datetime] = None

    member: Optional["FamilyMember"] = Relationship(back_populates="reports")
    images: list["ReportImage"] = Relationship(back_populates="report")
    results: list["TestResult"] = Relationship(back_populates="report")


class ReportImage(SQLModel, table=True):
    """一份报告可有多页图片。"""

    __tablename__ = "report_images"

    id: Optional[int] = Field(default=None, primary_key=True)
    report_id: int = Field(foreign_key="reports.id", index=True)
    page_no: int = 1
    file_path: str
    image_hash: str = Field(index=True)  # 感知哈希，用于拦截重复上传
    width: Optional[int] = None
    height: Optional[int] = None
    # OCR 原始输出：[{line_id, text, bbox, confidence}, ...]
    ocr_json: Optional[list[dict[str, Any]]] = Field(default=None, sa_column=Column(JSON))
    created_at: datetime = Field(default_factory=utcnow)

    report: Optional[Report] = Relationship(back_populates="images")
