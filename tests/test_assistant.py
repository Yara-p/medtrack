"""健康助手：带入内容、就医提示、对话消息、流式客户端（用 MockTransport 模拟 Ollama，不调用真实模型）。"""
import json
from datetime import date

import httpx
import pytest

from app.config import settings
from app.services import assistant as asv
from app.services.assistant_llm import request_body, stream_chat
from app.services.llm import LlmError

TODAY = date(2026, 11, 16)


def line(code, name, d, value, *, report=1, flag="none", unit="mmol/L", ref="3.5-5.3", std=None, rtype="numeric"):
    v = float(value) if std is None and rtype == "numeric" else std
    return asv.ResultLine(code=code, name=name, sampled_at=d, report_id=report, result_type=rtype, raw_value=value,
                          unit=unit, ref_text=ref, flag=flag, is_abnormal=flag != "none", value_std=v,
                          unit_std=unit)


ROWS = [
    line("K", "钾", date(2026, 3, 1), "4.1", report=1),
    line("UA", "尿酸", date(2026, 3, 1), "480", report=1, flag="high", unit="μmol/L", ref="155-357"),
    line("UA", "尿酸", date(2026, 10, 9), "512", report=2, flag="high", unit="μmol/L", ref="155-357"),
    line("HGB", "血红蛋白", date(2026, 10, 9), "108", report=2, flag="low", unit="g/L", ref="115-150"),
    line("ALT", "丙氨酸氨基转移酶", date(2024, 5, 1), "22", report=0, unit="U/L", ref="7-40"),
]


def test_select_rows_scopes():
    assert {r.report_id for r in asv.select_rows(ROWS, "latest", False, TODAY)} == {2}
    assert {r.code for r in asv.select_rows(ROWS, "year", False, TODAY)} == {"K", "UA", "HGB"}
    assert len(asv.select_rows(ROWS, "all", False, TODAY)) == 5
    # 只带异常过的指标：保留该指标的全部结果（包括正常的那次）
    bad = asv.select_rows(ROWS, "all", True, TODAY)
    assert {r.code for r in bad} == {"UA", "HGB"} and len(bad) == 3


def test_context_text_has_values_no_identity():
    text = asv.context_text(asv.select_rows(ROWS, "year", False, TODAY), scope="year", sex="female", age=58, notes=[
        asv.ItemNote("UA", "尿酸", high_meaning="偏高可能与痛风有关。", steps=("【饮食】少吃内脏。",))])
    assert "性别：女；年龄：58 岁" in text
    assert "- 尿酸：2026-03-01 480 μmol/L ↑（参考 155-357）；2026-10-09 512 μmol/L ↑（参考 155-357）" in text
    assert "- 血红蛋白：108 g/L ↓（参考 115-150；2026-10-09）" in text
    assert "- 钾：4.1 mmol/L（参考 3.5-5.3；2026-03-01）" in text
    assert "【指标说明" in text and "字典" not in text and "偏高可能与痛风有关。 改善建议：【饮食】少吃内脏。" in text
    # 异常项目排在前面
    assert text.index("尿酸") < text.index("钾：")


def test_build_attachment_errors_and_limit():
    notes = lambda codes: []  # noqa: E731
    ok = asv.build_attachment(ROWS, scope="latest", only_abnormal=False, today=TODAY, sex=None, age=None,
                              notes_for=notes, max_chars=10000)
    assert ok.error is None and ok.n_items == 2 and ok.n_abnormal == 2 and "性别：未知；年龄：未知" in ok.text
    assert asv.build_attachment([], scope="latest", only_abnormal=False, today=TODAY, sex=None, age=None,
                                notes_for=notes, max_chars=10000).error == "这位家人还没有已上传的检查结果"
    assert asv.build_attachment(ROWS, scope="bogus", only_abnormal=False, today=TODAY, sex=None, age=None,
                                notes_for=notes, max_chars=10000).error
    big = asv.build_attachment(ROWS, scope="all", only_abnormal=False, today=TODAY, sex=None, age=None,
                               notes_for=notes, max_chars=50)
    assert big.error and "太多" in big.error  # 不悄悄截断


def test_build_attachment_notes_only_for_latest_abnormal():
    asked = []
    asv.build_attachment(ROWS, scope="all", only_abnormal=False, today=TODAY, sex=None, age=None,
                         notes_for=lambda codes: asked.extend(codes) or [], max_chars=10000)
    assert sorted(asked) == ["HGB", "UA"]


def test_attach_label():
    assert asv.attach_label("妈妈", "latest", 36, False) == "妈妈 · 最近一份（36 项）"
    assert asv.attach_label("妈妈", "year", 5, True) == "妈妈 · 最近一年·异常过的指标（5 项）"
    assert asv.attach_label("妈妈", "all", 5, True) == "妈妈 · 异常过的指标（5 项）"


STD = {"K": "mmol/L", "NA": "mmol/L", "GLU": "mmol/L", "HGB": "g/L", "PLT": "10^9/L"}


def test_value_alerts_latest_only_and_thresholds():
    rows = [line("K", "钾", date(2026, 1, 1), "6.5"), line("K", "钾", date(2026, 5, 1), "4.0", report=2)]
    assert asv.value_alerts(rows, STD) == []  # 只看最新一次
    rows = [line("K", "钾", date(2026, 5, 1), "6.0", flag="high")]
    (a,) = asv.value_alerts(rows, STD)
    assert a.title == "血钾 6 mmol/L（2026-05-01）需要尽快就医" and "120" in a.text
    assert asv.value_alerts([line("K", "钾", date(2026, 5, 1), "2.9", flag="low")], STD)
    assert asv.value_alerts([line("K", "钾", date(2026, 5, 1), "3.0")], STD) == []
    assert asv.value_alerts([line("GLU", "葡萄糖", date(2026, 5, 1), "16.7", flag="high")], STD)
    assert asv.value_alerts([line("HGB", "血红蛋白", date(2026, 5, 1), "59", unit="g/L", flag="low")], STD)


def test_value_alerts_skip_wrong_unit_and_non_numeric():
    wrong = line("GLU", "葡萄糖", date(2026, 5, 1), "300", unit="mg/dL", flag="high")
    assert asv.value_alerts([wrong], STD) == []
    rng = line("K", "钾", date(2026, 5, 1), ">7", rtype="range", std=7.0)
    assert asv.value_alerts([rng], STD) == []


def test_symptom_alerts():
    titles = [a.title for a in asv.symptom_alerts("我爸胸口痛，还有点喘不上气")]
    assert len(titles) == 2 and "胸痛" in titles[0]
    assert asv.symptom_alerts("最近总是头晕") == []
    assert "12356" in asv.symptom_alerts("我不想活了")[0].text


def test_build_messages_context_and_errors():
    turns = [asv.Turn("user", "看看哪些有问题", "【档案】"), asv.Turn("assistant", "模型出错", error=True),
             asv.Turn("user", "再试一次"), asv.Turn("assistant", "好的")]
    msgs = asv.build_messages(turns, TODAY)
    assert msgs[0]["role"] == "system" and "2026-11-16" in msgs[0]["content"] and "处方药" in msgs[0]["content"]
    # 失败那轮的问题被丢掉，它带入的档案转给下一条问题
    assert [m["role"] for m in msgs[1:]] == ["user", "assistant"]
    assert msgs[1]["content"] == "【档案】\n\n【用户的问题】\n再试一次"
    assert asv.build_messages([asv.Turn("user", "你好")], TODAY)[1]["content"] == "你好"


def test_chat_chars_and_title():
    assert asv.chat_chars([asv.Turn("user", "abc", "12345"), asv.Turn("assistant", "xx", error=True)]) == 8
    assert asv.chat_title("  最近  总是头晕 ") == "最近 总是头晕"
    assert asv.chat_title("字" * 30) == "字" * 24 + "…"


# —— 流式客户端 ——

def ollama(lines, status=200, calls=None):
    def handler(request: httpx.Request):
        if calls is not None:
            calls.append(json.loads(request.content))
        if isinstance(lines, Exception):
            raise lines
        body = "\n".join(json.dumps(x, ensure_ascii=False) for x in lines) if status == 200 else "not found"
        return httpx.Response(status, content=body.encode())
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_stream_chat_pieces_and_body():
    calls = []
    client = ollama([{"message": {"content": "你好"}, "done": False}, {"message": {"content": "，"}, "done": False},
                     {"message": {"content": "有什么"}, "done": True}], calls=calls)
    assert "".join(stream_chat([{"role": "user", "content": "hi"}], client)) == "你好，有什么"
    body = calls[0]
    assert body["stream"] is True and body["think"] is False
    assert body["options"]["num_ctx"] == settings.assistant_num_ctx
    assert body["model"] == (settings.assistant_model or settings.llm_model)
    assert request_body([])["messages"] == []


def test_stream_chat_errors():
    with pytest.raises(LlmError, match="ollama pull"):
        list(stream_chat([], ollama([], status=404)))
    with pytest.raises(LlmError, match="Ollama"):
        list(stream_chat([], ollama(httpx.ConnectError("refused"))))
    with pytest.raises(LlmError, match="出错"):
        list(stream_chat([], ollama([{"error": "out of memory"}])))
