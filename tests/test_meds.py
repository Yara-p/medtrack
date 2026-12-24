"""用药记录 / 健康事件：表单校验、在用的药、趋势图小旗、确认后的提示、给 AI 助手的文字。"""
from dataclasses import dataclass
from datetime import date
from typing import Optional

from app.services import meds

TODAY = date(2026, 11, 19)


@dataclass
class Med:
    name: str
    start_date: date
    end_date: Optional[date] = None
    dose: Optional[float] = None
    dose_unit: Optional[str] = None
    stop_reason: Optional[str] = None
    id: int = 0


@dataclass
class Ev:
    event_date: date
    title: str
    kind: str = "other"


def test_parse_med_form_ok():
    f, err = meds.parse_med_form(" 匹伐他汀 ", "2", "mg", "2026-03-01", "", "", "", TODAY)
    assert err == {}
    assert (f.name, f.dose, f.dose_unit, f.start_date, f.end_date) == ("匹伐他汀", 2.0, "mg", date(2026, 3, 1), None)


def test_parse_med_form_errors():
    _, err = meds.parse_med_form("", "abc", "mg", "", "", "", "", TODAY)
    assert set(err) == {"name", "dose", "start"}
    _, err = meds.parse_med_form("A", "", "mg", "2026-12-01", "", "", "", TODAY)
    assert "start" in err                                  # 不能晚于今天
    _, err = meds.parse_med_form("A", "0", "mg", "2026-03-01", "2026-02-01", "", "", TODAY)
    assert set(err) == {"dose", "end"}                     # 剂量要 > 0；停药不能早于开始
    f, err = meds.parse_med_form("A", "", "mg", "2026-03-01", "", "", "", TODAY)
    assert err == {} and f.dose is None                    # 剂量选填


def test_parse_dose_comma_decimal():
    assert meds.parse_dose("0，5") == (0.5, None)
    assert meds.parse_dose("") == (None, None)


def test_parse_stop():
    start = date(2026, 3, 1)
    assert meds.parse_stop("2026-05-01", " 副作用 ", start, TODAY) == (date(2026, 5, 1), "副作用", None)
    assert meds.parse_stop("2026-02-01", "", start, TODAY)[2]
    assert meds.parse_stop("2026-12-01", "", start, TODAY)[2]
    assert meds.parse_stop("", "", start, TODAY)[2]


def test_adjust_end():
    assert meds.adjust_end(date(2026, 3, 1), date(2026, 5, 1)) == date(2026, 4, 30)
    assert meds.adjust_end(date(2026, 3, 1), date(2026, 3, 1)) is None


def test_event_form():
    f, err = meds.parse_event_form("diet", "开始低盐饮食", "2026-01-02", "", TODAY)
    assert err == {} and f.kind == "diet"
    f, err = meds.parse_event_form("hack", "", "", "", TODAY)
    assert f.kind == "other" and set(err) == {"title", "date"}


def test_dose_text():
    assert meds.dose_text(2.0, "mg") == "每天 2 mg"
    assert meds.dose_text(0.25, "片") == "每天 0.25 片"
    assert meds.dose_text(None, "mg") == ""


def test_active_and_sort():
    a = Med("A", date(2026, 1, 1))
    b = Med("B", date(2025, 1, 1), date(2025, 6, 1))
    c = Med("C", date(2026, 5, 1))
    assert meds.active_on([a, b, c], date(2025, 3, 1)) == [b]
    assert meds.ongoing([a, b, c]) == [a, c]
    assert meds.sort_meds([a, b, c]) == [c, a, b]


def test_name_suggestions_dedupes_case_insensitive():
    assert meds.name_suggestions(["Aspirin", "aspirin ", "匹伐他汀", "", "匹伐他汀"]) == ["Aspirin", "匹伐他汀"]


def _range(a: date, b: date):
    return meds.ms(a), meds.ms(b)


def test_chart_marks_range_and_merge():
    xmin, xmax = _range(date(2026, 1, 1), date(2026, 12, 31))
    m1 = Med("匹伐他汀", date(2026, 3, 1), dose=2, dose_unit="mg")
    m2 = Med("二甲双胍", date(2025, 6, 1), date(2026, 3, 1), stop_reason="指标已正常")
    ev = Ev(date(2026, 7, 1), "胆囊切除", "surgery")
    old = Ev(date(2024, 1, 1), "太早的事")
    out = meds.chart_marks([m1, m2], [ev, old], xmin, xmax)
    marks = out["marks"]
    assert [k["date"] for k in marks] == ["2026-03-01", "2026-03-01", "2026-07-01"]   # 2025 的开始和 2024 的事件在图外
    start, stop = marks[0], marks[1]                                  # 同一天：开始和停药分成两个，并排画
    assert start["cls"] == "med" and not start["stop"] and start["pair"]
    assert stop["stop"] and stop["pair"]
    assert [(i["name"], i["kind"]) for i in start["items"]] == [("匹伐他汀", "start")]
    assert start["items"][0]["text"] == "开始用药 · 每天 2 mg"
    assert stop["items"][0]["name"] == "二甲双胍" and "指标已正常" in stop["items"][0]["text"]
    assert marks[2]["cls"] == "event" and marks[2]["items"][0]["text"] == "手术" and not marks[2]["pair"]
    assert set(out) == {"marks"}                                       # 不再画用药期间


def test_chart_marks_stop_only():
    xmin, xmax = _range(date(2026, 1, 1), date(2026, 12, 31))
    out = meds.chart_marks([Med("A", date(2025, 1, 1), date(2026, 2, 1))], [], xmin, xmax)
    assert out["marks"][0]["stop"] is True


def test_chart_marks_dose_adjustment():
    xmin, xmax = _range(date(2026, 1, 1), date(2026, 12, 31))
    old = Med("匹伐他汀", date(2026, 3, 1), date(2026, 4, 30), dose=2, dose_unit="mg", stop_reason="调整剂量")
    new = Med("匹伐他汀", date(2026, 5, 1), dose=4, dose_unit="mg")
    marks = meds.chart_marks([old, new], [], xmin, xmax)["marks"]
    kinds = [(k["date"], [i["kind"] for i in k["items"]]) for k in marks]
    assert kinds == [("2026-03-01", ["start"]), ("2026-05-01", ["adjust"])]   # 不画停药旗
    assert marks[1]["items"][0]["text"] == "剂量调整：每天 2 mg → 每天 4 mg"


def test_chart_marks_no_chart_range():
    assert meds.chart_marks([Med("A", date(2026, 1, 1))], [], None, None) == {"marks": []}


def test_prompt_questions_newest_asks_ongoing():
    a = Med("A", date(2026, 1, 1), id=1)
    b = Med("B", date(2026, 1, 1), date(2026, 2, 1), id=2)
    later = Med("C", date(2026, 9, 1), id=3)              # 采样之后才开始，不问
    kept = Med("D", date(2025, 1, 1), id=4)
    ask, info = meds.prompt_questions([a, b, later, kept], date(2026, 6, 1), True, [4])
    assert ask == [a] and info == [kept]


def test_prompt_questions_old_report_only_lists():
    a = Med("A", date(2026, 1, 1), id=1)
    b = Med("B", date(2025, 1, 1), date(2025, 2, 1), id=2)
    ask, info = meds.prompt_questions([a, b], date(2026, 6, 1), False, [])
    assert ask == [] and info == [a]


def test_meds_context():
    a = Med("匹伐他汀", date(2026, 3, 1), dose=2, dose_unit="mg")
    b = Med("二甲双胍", date(2024, 1, 1), date(2024, 6, 1))
    text = meds.meds_context([a, b], since=date(2025, 1, 1))
    assert "匹伐他汀：每天 2 mg，2026-03-01 起，仍在用" in text
    assert "二甲双胍" not in text                       # 带入范围之前就停了
    assert meds.meds_context([b], since=date(2025, 1, 1)) == ""
    assert "二甲双胍：2024-01-01 起，2024-06-01 停" in meds.meds_context([b])


def test_share_meds_ongoing_and_stopped_in_period():
    a = Med("二甲双胍", date(2026, 1, 1), dose=1000, dose_unit="mg")
    b = Med("阿司匹林", date(2025, 1, 1), date(2026, 2, 1), stop_reason="医生建议停药")
    c = Med("维生素D", date(2024, 1, 1), date(2025, 3, 1), stop_reason="疗程结束")
    out = meds.share_meds([c, b, a], date(2025, 6, 1))
    assert [x["name"] for x in out] == ["二甲双胍", "阿司匹林"]          # 在用的在前；早于第一次结果就停的不列
    assert out[0] == {"name": "二甲双胍", "dose": "每天 1000 mg", "start": "2026-01-01", "end": None, "reason": ""}
    assert out[1]["end"] == "2026-02-01" and out[1]["reason"] == "医生建议停药"
    assert len(meds.share_meds([c, b, a], None)) == 3                    # 没有结果日期：全部列出
