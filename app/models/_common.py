"""时间约定（SQLModel >= 0.0.45）：
- 系统时间（created_at、confirmed_at）用带时区的 UTC，由 utcnow() 生成
- 采样时间（sampled_at）是检查单上的本地时间，用 NaiveDatetime，不带时区
"""
from datetime import datetime, timezone


def utcnow() -> datetime:
    return datetime.now(timezone.utc)
