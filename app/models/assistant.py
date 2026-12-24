"""健康助手的对话记录。只新增表（create_all 会自动建），不改已有表。"""
from datetime import datetime
from typing import Any, Optional

from sqlalchemy import JSON, Column
from sqlmodel import Field, SQLModel

from app.models._common import utcnow


class AssistantChat(SQLModel, table=True):
    __tablename__ = "assistant_chats"

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="users.id", index=True)
    title: str = Field(default="", max_length=64)  # 第一条问题的开头
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class AssistantMessage(SQLModel, table=True):
    __tablename__ = "assistant_messages"

    id: Optional[int] = Field(default=None, primary_key=True)
    chat_id: int = Field(foreign_key="assistant_chats.id", index=True)
    role: str = Field(max_length=16)  # user / assistant
    content: str = ""                 # 用户的问题，或模型的回答（Markdown）
    # 用户这条带入的档案：{member_id, scope, only_abnormal, label, links: {名称: 编码}}；没带为 null。
    # 不设外键：删家庭成员时不受对话记录牵制
    attach: Optional[dict[str, Any]] = Field(default=None, sa_column=Column(JSON))
    context_text: Optional[str] = None  # 实际给模型的档案文字（后续轮次原样重发）
    alerts: Optional[list[Any]] = Field(default=None, sa_column=Column(JSON))  # 程序给出的就医提示
    error: bool = False   # 回答失败（不再发给模型）
    # 代用户操作的待确认卡片（services/assistant_actions.py）；2026-11-19 加的可空列（db._NEW_COLUMNS）
    action: Optional[dict[str, Any]] = Field(default=None, sa_column=Column(JSON))
    model: Optional[str] = Field(default=None, max_length=64)
    seconds: Optional[float] = None
    created_at: datetime = Field(default_factory=utcnow)
