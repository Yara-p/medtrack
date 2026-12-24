"""影像检查第 3 步：测量值（imaging_measures.py）、报告里的建议、前后对比的趋势数据（imaging_trends.py）、
健康助手带入影像结论（assistant.py）。模型输出是伪造的。"""
from datetime import date
from pathlib import Path

from app.services import assistant as asv
from app.services import imaging
from app.services import imaging_measures as M
from app.services import imaging_trends as T

DATA = Path(__file__).resolve().parents[1] / "data"
MS = M.load_measures(DATA)
DEFS = M.by_code(MS)
SITES = imaging.load_sites(DATA)


def test_measures_csv_valid():
    assert M.validate_measures(MS, {s.code for s in SITES}) == []
    assert {"IMT", "BMD_T_LUMBAR", "BMD_T_HIP", "FATTY_LIVER", "EF"} <= set(DEFS)


def test_regex_bone_density_and_fatty_liver():
    exam = {"findings": "", "conclusion": "一、腰 椎：T min=-1.9 -2.5＜T min＜-1.0 根据WHO的诊断分类，该患者为骨量减少。\n"
                                          "二、髋关节：T min=-0.6 T min≥-1.0 根据WHO的诊断分类。"}
    got = {(x["code"], x["value"]) for x in M.regex_measures(exam, MS)}
    assert got == {("BMD_T_LUMBAR", -1.9), ("BMD_T_HIP", -0.6)}
    [x] = M.regex_measures({"findings": "", "conclusion": "中度脂肪肝"}, MS)
    assert (x["code"], x["value"]) == ("FATTY_LIVER", 2.0)
    [x] = M.regex_measures({"findings": "", "conclusion": "脂肪肝（轻度）"}, MS)
    assert x["value"] == 1.0
    assert M.regex_measures({"findings": "", "conclusion": "脂肪肝声像"}, MS) == []


def test_model_measures_checked_against_text():
    exam = {"findings": "双侧颈动脉内中膜厚分别约1.1mm（左）、0.8mm（右），甲状腺体积约1.25cm。左室射血分数EF 62%。",
            "conclusion": ""}
    data = {"measures": [
        {"name": "双侧颈动脉内中膜厚", "value": "约1.1mm（左）", "quote": "双侧颈动脉内中膜厚分别约1.1mm（左）、0.8mm（右）"},
        {"name": "双侧颈动脉内中膜厚", "value": "0.8mm（右）", "quote": "双侧颈动脉内中膜厚分别约1.1mm（左）、0.8mm（右）"},
        {"name": "左室射血分数 EF", "value": "62%", "quote": "左室射血分数EF 62%"},
        {"name": "内中膜厚", "value": "1.3mm", "quote": "内中膜厚1.3mm"},       # 原文里没有
        {"name": "肝脏斜径", "value": "130mm", "quote": ""},                     # 不在词表
        {"name": "腰椎 T min", "value": "-1.9", "quote": ""},                    # 骨密度只按正则
    ]}
    kept, dropped = M.from_model(data, exam, MS)
    assert [(x["code"], x["side"], x["value"]) for x in kept] == [("IMT", "左", 1.1), ("IMT", "右", 0.8), ("EF", "", 62.0)]
    assert len(dropped) == 3
    assert M.status(1.1, DEFS["IMT"]) == "high" and M.status(0.8, DEFS["IMT"]) == ""
    assert M.status(-1.9, DEFS["BMD_T_LUMBAR"]) == "low" and M.status(45, DEFS["EF"]) == "low"


def test_parse_value_and_side():
    assert M.parse_value("约1.2cm", "mm") == 12.0
    assert M.parse_value("62%", "%") == 62.0
    assert M.parse_value("无", "mm") is None
    assert M.side_of("约1.1mm（左）") == "左"
    assert M.side_of("左室射血分数") == ""
    assert M.side_of("右叶体积") == "右"


def test_combine_and_wants_model():
    a = [{"code": "IMT", "side": "左", "value": 1.1}]
    assert [x["id"] for x in M.combine(a, a + [{"code": "IMT", "side": "右", "value": 0.8}])] == [1, 2]
    assert M.wants_model({"findings": "内中膜厚约0.8mm", "conclusion": ""}, MS)
    assert not M.wants_model({"findings": "内中膜不厚", "conclusion": ""}, MS)


def test_user_edit():
    assert M.edit_errors("IMT", "左", "1.2", MS) == {}
    assert set(M.edit_errors("X", "中", "a", MS)) == {"code", "side", "value"}
    x = M.apply_edit({"id": 3, "code": "IMT", "side": "左", "value": 1.1}, "IMT", "左", "1.2", 9)
    assert (x["id"], x["value"], x["source"], x["original"]["value"]) == (3, 1.2, "user", 1.1)
    y = M.apply_edit(None, "EF", "", "60", 9)
    assert (y["id"], y["added"]) == (9, True)
    assert M.fmt_value({"code": "FATTY_LIVER", "value": 2.0}, DEFS["FATTY_LIVER"]) == "中度"
    assert M.fmt_value({"code": "IMT", "value": 1.1}, DEFS["IMT"]) == "1.1 mm"


def test_hints():
    h = M.hints("一、双肺多发结节，LU-RADS 2-3S类，建议3-6个月复查。\n右侧眼球晶状体未见显示，请结合临床。")
    assert h == [{"kind": "advice", "text": "一、双肺多发结节，LU-RADS 2-3S类，建议3-6个月复查。"}]
    h = M.hints("甲状腺左叶低回声结节，C-TIRADS 4a类")
    assert h == [{"kind": "grade", "text": "C-TIRADS 4a类：分级较高，请尽快咨询医生"}]
    assert M.hints("双肾未见明显异常\n注：超声检查对微小结石敏感度有限，必要时建议CT进一步检查。") == []
    assert M.hints("BI-RADS 0类")[0]["text"].startswith("BI-RADS 0类：评估不完整")
    assert M.hints("") == []


def test_trend_series():
    exams = [T.ExamRow(1, 11, "2025-01-10", "甲状腺彩超"), T.ExamRow(2, 12, "2026-01-19", "甲状腺彩超")]
    f = [T.FindingRow(1, "THYROID", "结节", "右", 3.0, False, "TI-RADS", "3", 3.0),
         T.FindingRow(1, "THYROID", "结节", "右", 5.0, False, "", "", None),
         T.FindingRow(2, "THYROID", "结节", "右", 4.0, False, "TI-RADS", "4a", 4.1),
         T.FindingRow(2, "LIVER_GB", "弥漫性改变", "", None, False, "", "", None)]
    m = [T.MeasureRow(1, "THYROID_VOL", "", 12.5), T.MeasureRow(2, "IMT", "左", 1.1)]
    out = T.series("THYROID", exams, f, m, DEFS)
    by = {s["key"]: s for s in out}
    size = by["size-结节-右"]
    assert [(p["d"], p["v"]) for p in size["points"]] == [("2025-01-10", 5.0), ("2026-01-19", 4.0)]
    assert size["points"][0]["url"] == "/reports/11"
    grade = by["grade-TI-RADS-结节-右"]
    assert grade["step"] and [p["label"] for p in grade["points"]] == ["3类", "4a类"]
    assert "m-THYROID_VOL-" in by and "m-IMT-左" not in by   # IMT 属于颈部血管
    imt = T.series("CAROTID", exams, f, m, DEFS)
    assert imt[0]["normal_high"] == 1.0


def test_assistant_imaging_text_and_scope():
    lines = [asv.ImagingLine(date(2025, 1, 10), "甲状腺彩超", "超声", "甲状腺未见异常"),
             asv.ImagingLine(date(2026, 1, 19), "甲状腺彩超", "超声", "右叶结节：TI-RADS 3类\n建议复查",
                             lesions=("甲状腺 右 结节 4×4×3 mm · TI-RADS 3类",), notable=True)]
    today = date(2026, 1, 25)
    assert len(asv.select_imaging(lines, "latest", False, today)) == 1
    assert len(asv.select_imaging(lines, "all", True, today)) == 1
    assert len(asv.select_imaging(lines, "year", False, today)) == 1
    text = asv.imaging_text(lines)
    assert "2026-01-19 甲状腺彩超（超声）：结论：右叶结节：TI-RADS 3类；建议复查" in text
    assert "病灶：甲状腺 右 结节 4×4×3 mm · TI-RADS 3类" in text
    assert asv.attach_label("张三", "all", 0, False, 2) == "张三 · 全部（影像 2 项）"
    assert asv.attach_label("张三", "all", 5, False, 2) == "张三 · 全部（5 项，影像 2 项）"
    assert asv.attach_label("张三", "all", 5, False) == "张三 · 全部（5 项）"
