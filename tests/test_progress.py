"""识别进度条的估算。"""
from app.services import progress as pg


def test_remaining_text():
    assert pg.remaining_text(None) == ""
    assert pg.remaining_text(10) == "快好了"
    assert pg.remaining_text(45) == "预计还需不到 1 分钟"
    assert pg.remaining_text(61) == "预计还需约 2 分钟"


def test_no_timing_uses_default_speed():
    p = pg.estimate(2, 0, 0, started=None, ocr_ended=None, now=0)
    assert p.stage == "ocr" and p.percent == 2
    assert p.remaining == 2 * (pg.OCR_SECONDS + pg.LLM_SECONDS)
    p = pg.estimate(2, 2, 1, started=None, ocr_ended=None, now=0)   # 只重新提取一页
    assert p.stage == "extract" and p.remaining == pg.LLM_SECONDS


def test_ocr_stage_uses_measured_speed():
    p = pg.estimate(3, 1, 0, started=0, ocr_ended=None, now=10)    # 10 秒一页
    assert p.label == "第 1 步：文字识别（已完成 1 / 3 页）"
    assert p.remaining == 3 * 10 + 3 * pg.LLM_SECONDS - 10


def test_extract_stage_uses_measured_speed():
    p = pg.estimate(2, 2, 1, started=0, ocr_ended=10, now=50)      # 提取一页 40 秒
    assert p.label == "第 2 步：提取数据（已完成 1 / 2 页）"
    assert p.remaining == 10 + 2 * 40 - 50
    assert 0 < p.percent < pg.MAX_PERCENT


def test_slow_page_never_reaches_zero_or_100():
    p = pg.estimate(1, 1, 0, started=0, ocr_ended=5, now=500)      # 这一页远比预计慢
    assert p.remaining == 8.0 and p.percent <= pg.MAX_PERCENT
    p = pg.estimate(1, 1, 1, started=0, ocr_ended=5, now=40)
    assert p.stage == "finishing" and p.label == "即将完成…"


def test_percent_grows_with_time():
    a = pg.estimate(2, 2, 0, started=0, ocr_ended=10, now=15).percent
    b = pg.estimate(2, 2, 0, started=0, ocr_ended=10, now=40).percent
    assert b > a
