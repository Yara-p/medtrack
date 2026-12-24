"""收藏的指标：纯函数（指标追踪页是否只看收藏）。"""
from typing import Optional


def show_only_favorites(fav_param: Optional[str]) -> bool:
    """?fav=1 → 只看收藏；其他（含没有参数）→ 全部。2026-11-19 起默认显示全部（用户决定），
    “只看异常指标”和“收藏的指标”是两个可以叠加的开关。"""
    return (fav_param or "").strip() == "1"
