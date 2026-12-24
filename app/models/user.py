"""账户与家庭成员。"""
from datetime import date, datetime
from typing import TYPE_CHECKING, Optional

from sqlmodel import Field, Relationship, SQLModel

from app.enums import Gender
from app.models._common import utcnow

if TYPE_CHECKING:
    from app.models.report import Report


class User(SQLModel, table=True):
    """一个账户可以管理全家人的数据。"""

    __tablename__ = "users"

    id: Optional[int] = Field(default=None, primary_key=True)
    username: str = Field(max_length=64, unique=True, index=True)
    password_hash: str
    created_at: datetime = Field(default_factory=utcnow)

    members: list["FamilyMember"] = Relationship(back_populates="user")


class FamilyMember(SQLModel, table=True):
    """家庭成员。存出生日期而非年龄，年龄按采样时间计算。"""

    __tablename__ = "family_members"

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="users.id", index=True)
    name: str = Field(max_length=64)          # 与报告上的姓名匹配
    gender: Gender                             # 与报告上的性别匹配
    birth_date: Optional[date] = None
    relation: Optional[str] = Field(default=None, max_length=32)  # 本人 / 父亲 / 母亲 …
    height_cm: Optional[float] = None          # 手填，或确认体检单时用最新一次的结果更新
    weight_kg: Optional[float] = None
    created_at: datetime = Field(default_factory=utcnow)

    user: Optional[User] = Relationship(back_populates="members")
    reports: list["Report"] = Relationship(back_populates="member")

    def age_at(self, when: date) -> Optional[int]:
        if self.birth_date is None:
            return None
        b = self.birth_date
        return when.year - b.year - ((when.month, when.day) < (b.month, b.day))
