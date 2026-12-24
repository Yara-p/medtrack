"""检查单类型（services/report_kind.py）：化验 / 影像 / 两种都有。"""
from app.services import report_kind as rk


def test_kind_of():
    assert rk.kind_of(None) == ""
    assert rk.kind_of({"items": [{}], "imaging": []}) == rk.LAB
    assert rk.kind_of({"items": [], "imaging": [{"title": "x"}]}) == rk.IMAGING
    assert rk.kind_of({"items": [{}], "imaging": [{"title": "x"}]}) == rk.BOTH
    assert rk.kind_of({"items": [{}], "imaging": [{"title": "x", "removed": True}]}) == rk.LAB
    assert rk.counts({"items": [{}, {}], "imaging": [{}, {"removed": True}]}) == (2, 1)


def test_matches_and_filter():
    assert rk.matches(rk.LAB, "") and rk.matches("", "")
    assert rk.matches(rk.BOTH, rk.LAB) and rk.matches(rk.BOTH, rk.IMAGING)
    assert not rk.matches(rk.LAB, rk.IMAGING) and not rk.matches("", rk.LAB)
    assert rk.clean_filter("imaging") == "imaging" and rk.clean_filter("x") == ""


def test_titles():
    assert rk.short_title("甲状腺及颈部淋巴结彩超（CC286）") == "甲状腺及颈部淋巴结彩超"
    assert rk.short_title("双能X线骨密度测定（腰椎L1-L4）+(左/右髋关节)") == "双能X线骨密度测定（腰椎L1-L4）+(左/右髋关节)"
    assert rk.imaging_title({"imaging": [{"title": "肝胆胰脾彩超（CC280）"}]}) == "肝胆胰脾彩超"
    assert rk.imaging_title({"imaging": [{"title": "a"}, {"title": ""}, {"title": "c", "removed": True}]}) == "a 等 2 项"
    assert rk.imaging_title({"imaging": []}) == ""
