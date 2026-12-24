"""用药记录和其他健康事件（按家庭成员）。新表，由 create_all 创建，不需要重建数据库。

用药有剂量和一段时间（结束日期为空 = 还在用）；其他事件（手术、生病、饮食改变……）只是某一天。
两者在趋势图上都画成小旗。调整剂量 = 旧记录在前一天结束 + 新建一条同名记录。
"""
from datetime import date, datetime
from typing import Optional

from sqlmodel import Field, SQLModel

from app.models._common import utcnow


class Medication(SQLModel, table=True):
    __tablename__ = "medications"

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="users.id", index=True)
    member_id: int = Field(foreign_key="family_members.id", index=True)
    name: str = Field(max_length=64)
    dose: Optional[float] = None                                 # 每天的量
    dose_unit: Optional[str] = Field(default=None, max_length=16)
    start_date: date
    end_date: Optional[date] = None                              # 空 = 还在用
    stop_reason: Optional[str] = Field(default=None, max_length=64)
    note: Optional[str] = Field(default=None, max_length=200)
    report_id: Optional[int] = None    # 在哪份检查单确认后记下的（不是外键：删除检查单不影响用药记录）
    created_at: datetime = Field(default_factory=utcnow)


class HealthEvent(SQLModel, table=True):
    __tablename__ = "health_events"

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="users.id", index=True)
    member_id: int = Field(foreign_key="family_members.id", index=True)
    event_date: date
    kind: str = Field(max_length=16)                             # meds.EVENT_KINDS 的键
    title: str = Field(max_length=64)
    note: Optional[str] = Field(default=None, max_length=200)
    created_at: datetime = Field(default_factory=utcnow)
