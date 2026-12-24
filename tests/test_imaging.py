"""影像检查报告第 1 步（services/imaging.py）：切出检查、保存原文。"""
from datetime import date
from pathlib import Path

from app.services import imaging

DATA = Path(__file__).resolve().parents[1] / "data"
SITES = imaging.load_sites(DATA)
W, H = 2000, 3000


def page(rows, first_id=1):
    """rows：[(文字, y, x1, x2)]，每行一个 OCR 段（行高 40）。"""
    out = []
    for i, (text, y, x1, x2) in enumerate(rows):
        out.append({"line_id": first_id + i, "text": text, "bbox": [x1, y, x2, y + 40], "confidence": 1.0})
    return out


def test_sites_csv_valid():
    assert imaging.validate_sites(SITES) == []
    assert {"THYROID", "CAROTID", "LIVER_GB", "CHEST", "HEART"} <= {s.code for s in SITES}


def test_pdf_style_inline_labels():
    """体检 PDF：“影像所见： 正文…”同一行，结论两行，审核时间结束。"""
    p = page([
        ("湖南妇女儿童医院", 80, 180, 520),
        ("甲状腺及颈部淋巴结彩超（CC286）", 300, 120, 900),
        ("影像所见： 甲状腺大小正常，形态规则。 甲状腺右侧叶可见大", 400, 200, 2000),
        ("小约4x4x3mm稍低回声结节，形态规则，边界清。", 470, 415, 1600),
        ("诊断意见： 甲状腺右侧叶稍低回声结节：TI-RADS 3类", 560, 200, 1180),
        ("甲状腺双侧叶多发无回声结节：TI-RADS 2类", 620, 430, 1220),
        ("审核时间：2026-01-19", 700, 880, 1280),
        ("审核者： 何帆", 700, 1750, 2000),
    ])
    [e] = imaging.build_exams([(7, p, H)], SITES)
    assert e["title"] == "甲状腺及颈部淋巴结彩超（CC286）"
    assert e["modality"] == "超声"
    assert e["sites"] == ["THYROID", "LYMPH"]
    assert e["findings"] == "甲状腺大小正常，形态规则。 甲状腺右侧叶可见大小约4x4x3mm稍低回声结节，形态规则，边界清。"
    # 第一行没写到头（右端远小于这个检查最长的行）→ 两行分开
    assert e["conclusion"] == "甲状腺右侧叶稍低回声结节：TI-RADS 3类\n甲状腺双侧叶多发无回声结节：TI-RADS 2类"
    assert e["exam_date"] == "2026-01-19" and e["date_label"] == "审核时间"
    assert e["image_ids"] == [7] and e["status"] == "ok"
    assert 1 not in e["line_ids"]  # 医院名不属于这个检查


def test_photo_style_separate_headers_and_noise():
    """超声单照片：检查部位：…，图上的机器叠字（没有汉字）不当标题；“超声所见”单独一行；报告时间。"""
    p = page([
        ("彩色多普勒超声报告单", 100, 700, 1300),
        ("检查部位：", 200, 100, 300), ("肝胆胰脾彩超", 200, 320, 600), ("（CC280）", 200, 610, 800),
        ("DR142", 400, 100, 250), ("DR114", 400, 1000, 1150),
        ("超声所见", 600, 100, 300),
        ("肝脏大小形态正常，实质回声增强，光点细密。", 660, 100, 1900),
        ("脾大小形态正常。", 720, 100, 600),
        ("超声提示", 800, 100, 300),
        ("脂肪肝声像", 860, 100, 400),
        ("报告时间：", 950, 1200, 1400), ("2026-01-1908:47:16", 950, 1420, 1900),
    ])
    [e] = imaging.build_exams([(1, p, H)], SITES)
    assert e["title"] == "肝胆胰脾彩超（CC280）"
    assert e["modality"] == "超声" and e["sites"] == ["LIVER_GB"]
    assert e["findings"] == "肝脏大小形态正常，实质回声增强，光点细密。\n脾大小形态正常。"
    assert e["conclusion"] == "脂肪肝声像"
    assert e["exam_date"] == "2026-01-19" and e["date_label"] == "报告时间"


def test_ct_exam_date_before_findings_and_numbered_conclusion():
    p = page([
        ("CT检查报告单", 100, 800, 1200),
        ("检查时间：2026-01-18", 200, 100, 600),
        ("检查部位：胸部CT平扫", 260, 100, 700),
        ("检查所见：", 330, 100, 300),
        ("双肺见多发结节灶，大小约6mm×6mm。", 390, 150, 1900),
        ("检查结论：", 460, 100, 300),
        ("一、双肺多发结节，LU-RADS 2-3S类，建议3-6个月复查。", 520, 150, 1700),
        ("二、主动脉粥样硬化，必要时CTA检查，建议上腹部MR平扫+增强检", 580, 150, 1900),
        ("查。", 640, 150, 230),
        ("报告医生：", 720, 100, 300),
    ])
    [e] = imaging.build_exams([(1, p, H)], SITES)
    assert e["modality"] == "CT" and e["sites"] == ["CHEST"]
    assert e["exam_date"] == "2026-01-18" and e["date_label"] == "检查时间"
    assert e["conclusion"] == ("一、双肺多发结节，LU-RADS 2-3S类，建议3-6个月复查。\n"
                               "二、主动脉粥样硬化，必要时CTA检查，建议上腹部MR平扫+增强检查。")


def test_exam_across_pages_drops_headers_and_footers():
    header = [("湖南妇女儿童医院", 50, 180, 520), ("姓名：张三 性别：男 年龄：60岁", 50, 1000, 1900)]
    p1 = page(header + [
        ("胸部CT平扫", 2500, 120, 700),
        ("影像所见： 双侧侧脑室旁见少许低密度灶，所示双侧副鼻窦窦腔黏膜稍增厚。双", 2600, 200, 2000),
        ("湖南妇女儿童医院 第6-25页", 2900, 140, 1100),
    ])
    p2 = page(header + [
        ("侧鼻甲肥厚。", 240, 415, 700),
        ("诊断意见： 副鼻窦少许炎症。", 330, 200, 800),
        ("审核时间：2026-01-19", 420, 880, 1280),
        ("湖南妇女儿童医院 第7-25页", 2900, 140, 1100),
    ], first_id=100)
    [e] = imaging.build_exams([(1, p1, H), (2, p2, H)], SITES)
    assert e["findings"] == "双侧侧脑室旁见少许低密度灶，所示双侧副鼻窦窦腔黏膜稍增厚。双侧鼻甲肥厚。"
    assert e["conclusion"] == "副鼻窦少许炎症。"
    assert e["image_ids"] == [1, 2] and e["image_id"] == 1


def test_ecg_prefixed_header_and_several_exams():
    p = page([
        ("颈椎正侧位（XX000521）", 100, 120, 650),
        ("影像所见： 颈椎生理曲度变直。", 200, 200, 900),
        ("诊断意见： 颈椎退行性变。", 300, 200, 800),
        ("审核时间：2026-01-19", 380, 800, 1200),
        ("十二通道心电图检查", 500, 120, 530),
        ("心电图检查所见： 详情请见报告", 600, 200, 780),
        ("诊断意见： 窦性心律，正常心电图", 700, 200, 830),
        ("审核时间：2026-01-19", 780, 800, 1200),
    ])
    a, b = imaging.build_exams([(1, p, H)], SITES)
    assert (a["title"], a["modality"], a["sites"]) == ("颈椎正侧位（XX000521）", "X线", ["SPINE"])
    assert (b["title"], b["modality"], b["sites"]) == ("十二通道心电图检查", "心电图", ["HEART"])
    assert b["findings"] == "详情请见报告" and b["conclusion"] == "窦性心律，正常心电图"


def test_lab_page_is_not_an_exam():
    p = page([
        ("检验项目名称", 100, 200, 440), ("检验结果", 100, 860, 1020), ("参考范围", 100, 1260, 1420),
        ("空腹葡萄糖", 200, 200, 400), ("5.20", 200, 860, 940), ("3.90-6.11", 200, 1260, 1420),
        ("提示：结果仅供参考", 300, 200, 700),
    ])
    assert imaging.build_exams([(1, p, H)], SITES) == []


def test_missing_parts_are_yellow():
    p = page([
        ("双能X线骨密度测定（腰椎L1-L4）+(左/右髋关节)", 100, 120, 1100),
        ("影像所见：", 200, 200, 400),
    ])
    [e] = imaging.build_exams([(1, p, H)], SITES)
    assert e["modality"] == "骨密度" and e["sites"] == ["BONE"]  # 括号里的“腰椎”“髋关节”不算部位
    assert [i["code"] for i in e["issues"]] == ["empty", "no_date"] and e["status"] == "yellow"


def test_find_modality_word_boundaries():
    assert imaging.find_modality("胸部DR正位片") == "X线"
    assert imaging.find_modality("头颅MRI平扫") == "MRI"
    assert imaging.find_modality("彩色多普勒超声报告单") == "超声"
    assert imaging.find_modality("体检报告") == "其他"


def test_join_text():
    assert imaging.join_text([("建议上腹部MR平扫+增强检", 1.0), ("查。", 0.1)]) == "建议上腹部MR平扫+增强检查。"
    assert imaging.join_text([("结节：TI-RADS 3类", 0.6), ("另一结节", 0.6)], full=1.0) == "结节：TI-RADS 3类\n另一结节"
    assert imaging.join_text(["未见明显异常", "注：超声检查对微小结石敏感度有限"]) == "未见明显异常\n注：超声检查对微小结石敏感度有限"
    assert imaging.join_text(["较大者约13.", "1x2.7mm"]) == "较大者约13.1x2.7mm"


def _exam(key, image_ids, **kw):
    return {"id": key, "key": key, "image_ids": image_ids, "title": "t", "findings": "f", "conclusion": "c", **kw}


def test_merge_keeps_user_changes_on_other_pages():
    old = [_exam(1, [1], edited=True, conclusion="改过"), _exam(5, [2], edited=True), _exam(9, [1], removed=True),
           {**_exam(20, []), "key": "added-20", "added": True}]
    new = [_exam(1, [1]), _exam(5, [2]), _exam(9, [1]), _exam(12, [2])]
    out = imaging.merge(old, new, redone={2})
    by_key = {e["key"]: e for e in out}
    assert by_key[1]["conclusion"] == "改过"       # 第 1 页没重做：保留修改
    assert not by_key[5].get("edited")             # 第 2 页重做：用新识别的
    assert by_key[9].get("removed")                # 删过的保留删除
    assert "added-20" in by_key                    # 用户添加的保留
    assert len({e["id"] for e in out}) == len(out)


def test_apply_edit_and_errors():
    e = imaging.refresh({"id": 1, "key": 1, "title": "", "findings": "", "conclusion": "", "exam_date": None,
                         "line_ids": []}, SITES)
    assert e["status"] == "yellow"
    new = imaging.apply_edit(e, " 甲状腺 彩超 ", "2026-01-19", "所见一\r\n\r\n所见二 ", "结论", SITES)
    assert new["title"] == "甲状腺 彩超" and new["findings"] == "所见一\n所见二" and new["edited"]
    assert new["sites"] == ["THYROID"] and new["modality"] == "超声" and new["status"] == "ok"
    assert new["original"]["title"] == ""
    today = date(2026, 11, 22)
    assert imaging.edit_errors("", "", "", " ", today) == {"conclusion": "所见和结论至少填一项"}
    assert "exam_date" in imaging.edit_errors("", "2027-01-01", "a", "", today)
    assert "exam_date" in imaging.edit_errors("", "abc", "a", "", today)
    assert imaging.edit_errors("t", "", "a", "", today) == {}


def test_same_key_ignores_spacing_and_punctuation():
    a = imaging.same_key("2026-01-19", "甲状腺彩超（CC286）", "x", "结节：TI-RADS 3类")
    b = imaging.same_key("2026-01-19T00:00:00", "甲状腺彩超(CC286)", "y", "结节:TI-RADS 3类 ")
    assert a == b
    assert imaging.same_key("2026-01-19", "t", "所见", "") != imaging.same_key("2026-01-19", "t", "别的所见", "")
