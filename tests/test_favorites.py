"""收藏的指标：指标追踪页默认是否只看收藏。"""
import pytest

from app.services.favorites import show_only_favorites


@pytest.mark.parametrize("param,out", [
    ("1", True),          # 勾选了“收藏的指标”
    (" 1 ", True),
    ("0", False),
    ("", False),          # 默认：显示全部（2026-11-19 起，不再默认只看收藏）
    (None, False),
    ("x", False),
])
def test_show_only_favorites(param, out):
    assert show_only_favorites(param) is out
