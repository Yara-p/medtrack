"""字典匹配的名称变体：末尾的“测定”。"""
from app.services.verify import name_variants


def test_trailing_measurement_word_tried_after_original():
    v = name_variants("血红蛋白测定")
    assert v.index("血红蛋白测定") < v.index("血红蛋白")  # 原名优先
    assert "红细胞比积" in name_variants("红细胞比积测定")
    assert "糖化血红蛋白" in name_variants("糖化血红蛋白测定（HPLC法）")  # 括号去掉后再去“测定”


def test_only_trailing():
    assert name_variants("测定") == ["测定"]
    assert "血清葡萄糖" not in name_variants("血清葡萄糖测定值")
