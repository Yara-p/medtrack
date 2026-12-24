"""使用反馈：选项校验、作者判断。"""
from app.services.feedback import FEATURES, MAX_MESSAGE, is_author, labels, parse_feedback


def test_unknown_options_dropped_and_order_kept():
    form, errors = parse_feedback(["trend", "photo", "hack"], ["other", "pdf"], "  好用  ")
    assert errors == {}
    assert form.favorites == ["photo", "trend"]          # 按 FEATURES 的顺序
    assert form.improvements == ["pdf", "other"]
    assert form.message == "好用"


def test_other_only_allowed_in_improvements():
    form, _ = parse_feedback(["other"], [], "x")
    assert form.favorites == []


def test_empty_feedback_rejected():
    _, errors = parse_feedback([], [], "   ")
    assert "form" in errors


def test_message_too_long():
    _, errors = parse_feedback([], [], "字" * (MAX_MESSAGE + 1))
    assert "message" in errors


def test_is_author():
    assert is_author("Yara", "Yara")
    assert not is_author("yara", "Yara")   # 用户名区分大小写
    assert not is_author("Yara", "")       # 没设置作者时谁都看不到
    assert not is_author(None, "Yara")


def test_labels():
    assert labels(["photo", "other"]) == [FEATURES["photo"], "其他"]


def test_tally_sorted_with_bar_length():
    from app.services.feedback import tally
    fav, imp = tally([(["photo", "pdf"], ["other"]), (["pdf"], []), ([], ["trend", "other"])])
    assert [(r["code"], r["count"], r["pct"]) for r in fav[:3]] == [("pdf", 2, 100), ("photo", 1, 50), ("manual", 0, 0)]
    assert imp[0]["code"] == "other" and imp[0]["count"] == 2 and imp[1]["code"] == "trend"
    assert len(fav) == len(FEATURES) and len(imp) == len(FEATURES) + 1
    assert all(r["pct"] == 0 for r in tally([])[0])
