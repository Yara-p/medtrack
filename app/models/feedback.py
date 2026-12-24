"""使用反馈（“意见反馈”留言板）。只有作者（.env 的 AUTHOR_USERNAME）能看到全部留言。"""
from datetime import datetime
from typing import Optional

from sqlalchemy import JSON, Column
from sqlmodel import Field, SQLModel

from app.models._common import utcnow


class Feedback(SQLModel, table=True):
    __tablename__ = "feedback"

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="users.id", index=True)
    favorites: list[str] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))     # 功能代码，见 services/feedback.FEATURES
    improvements: list[str] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    message: str = Field(default="", max_length=2000)
    created_at: datetime = Field(default_factory=utcnow)
