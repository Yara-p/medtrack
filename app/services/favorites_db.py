"""收藏的指标：数据库读写。收藏按家庭成员分开；调用方负责检查成员和指标属于当前账号。"""
from typing import Optional

from sqlmodel import Session, select

from app.models import FavoriteItem, TestItemMaster


def codes(session: Session, member_id: Optional[int]) -> set[str]:
    """这个成员收藏的指标代码。"""
    if member_id is None:
        return set()
    q = (select(TestItemMaster.code).join(FavoriteItem, FavoriteItem.item_id == TestItemMaster.id)
         .where(FavoriteItem.member_id == member_id))
    return set(session.exec(q).all())


def items(session: Session, member_id: int) -> list[TestItemMaster]:
    """这个成员收藏的指标（按收藏时间）。"""
    q = (select(TestItemMaster).join(FavoriteItem, FavoriteItem.item_id == TestItemMaster.id)
         .where(FavoriteItem.member_id == member_id).order_by(FavoriteItem.created_at, FavoriteItem.id))
    return list(session.exec(q).all())


def toggle(session: Session, user_id: int, member_id: int, item_id: int) -> bool:
    """收藏 / 取消收藏；返回切换后是否已收藏。"""
    row = session.exec(select(FavoriteItem).where(FavoriteItem.member_id == member_id,
                                                  FavoriteItem.item_id == item_id)).first()
    if row:
        session.delete(row)
        on = False
    else:
        session.add(FavoriteItem(user_id=user_id, member_id=member_id, item_id=item_id))
        on = True
    session.commit()
    return on


def delete_for(session: Session, *, member_id: Optional[int] = None, item_id: Optional[int] = None) -> None:
    """删除成员或删除自建项目前，先删掉对应的收藏（外键）。不提交。"""
    q = select(FavoriteItem)
    if member_id is not None:
        q = q.where(FavoriteItem.member_id == member_id)
    if item_id is not None:
        q = q.where(FavoriteItem.item_id == item_id)
    if member_id is None and item_id is None:
        return
    for row in session.exec(q).all():
        session.delete(row)
    session.flush()
