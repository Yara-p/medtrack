"""收藏的指标（按家庭成员）：指标追踪页“只看收藏”用。新表，由 create_all 创建，不需要重建数据库。"""
from datetime import datetime
from typing import Optional

from sqlalchemy import UniqueConstraint
from sqlmodel import Field, SQLModel

from app.models._common import utcnow


class FavoriteItem(SQLModel, table=True):
    __tablename__ = "favorite_items"
    __table_args__ = (UniqueConstraint("member_id", "item_id", name="uq_favorite_member_item"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="users.id", index=True)
    member_id: int = Field(foreign_key="family_members.id", index=True)
    item_id: int = Field(foreign_key="test_items.id", index=True)
    created_at: datetime = Field(default_factory=utcnow)
