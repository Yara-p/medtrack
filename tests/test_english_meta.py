"""英文检查单的报告信息（english_meta.py）。"""
from datetime import date

from app.services import english_meta as em
from app.services import extraction as ext
from app.services.ocr_layout import Row


def rows(*lines):
    """每个参数一行；一行里用 list 表示几个文字段。line_id 依次编号。"""
    out, n = [], 0
    for ln in lines:
        cells = ln if isinstance(ln, list) else [ln]
        row = []
        for c in cells:
            n += 1
            row.append((n, c))
        out.append(row)
    return out


def test_parse_us_date():
    assert em.parse_us_date("Jan 08, 2025 3:10 PM") == date(2025, 1, 8)
    assert em.parse_us_date("08-Jan-2025") == date(2025, 1, 8)
    assert em.parse_us_date("1/8/2025 10:22") == date(2025, 1, 8)      # 美国习惯：月在前
    assert em.parse_us_date("01/08/25") == date(2025, 1, 8)
    assert em.parse_us_date("2025-01-08") == date(2025, 1, 8)
    assert em.parse_us_date("September 22nd, 2025") == date(2025, 9, 22)
    assert em.parse_us_date("13/40/2025") is None and em.parse_us_date("pending") is None


def test_quest_style_header():
    r = rows("Patient Name: DOE, JANE   DOB: 04/15/1992   Sex: F",
             ["Collected:", "01/08/2025 09:15"], "Reported: 01/09/2025",
             "Performing Lab: Quest Diagnostics Nichols Institute")
    m = em.find_english_meta(r)
    assert m["patient_name"] == "DOE, JANE" and m["patient_sex"] == "female"
    assert m["sampled_at"] == "2025-01-08T00:00:00" and m["sampled_at_issue"] is None
    assert m["sampled_at_line_id"] == 3          # 标签后面空着：取同一行下一段
    assert m["patient_age"] == 32                # 按 DOB 和采样日期算
    assert m["hospital_name"] == "Quest Diagnostics Nichols Institute"


def test_report_date_fallback_and_age_sex():
    m = em.find_english_meta(rows("Name: John Smith | Age/Sex: 52/M", "Date Reported: Mar 3, 2026"))
    assert m["patient_sex"] == "male" and m["patient_age"] == 52
    assert m["sampled_at"] == "2026-03-03T00:00:00" and m["sampled_at_issue"]["level"] == "yellow"


def test_not_fooled_by_other_labels():
    m = em.find_english_meta(rows("Test Name  Result  Units", "Resulting lab: Alex Doe, MD (Lab director)",
                                  "Gender: unknown"))
    assert "patient_name" not in m and "hospital_name" not in m and "patient_sex" not in m


def test_fill_missing_keeps_found_values():
    meta = {"sampled_at": "2025-01-08T00:00:00", "patient_name": "Jane Doe", "patient_sex": None,
            "patient_age": 32, "hospital_name": "BIDMC", "hospital_line_id": 1}
    out = em.fill_missing(meta, rows("Name: Other Person | Sex: Female", "Collected: 2/2/2024"))
    assert out["patient_sex"] == "female"
    assert out["patient_name"] == "Jane Doe" and out["sampled_at"] == "2025-01-08T00:00:00"


def test_extraction_build_meta_uses_english_labels():
    r = [Row(block=0, cells=["Patient: Jane Doe", "Gender: Female"], line_ids=[1, 2]),
         Row(block=0, cells=["Collection Date: 11/14/2025"], line_ids=[3])]
    m = ext.build_meta(r)
    assert m["patient_name"] == "Jane Doe" and m["patient_sex"] == "female"
    assert m["sampled_at"] == "2025-11-14T00:00:00" and m["sampled_at_issue"] is None


def test_chinese_report_unchanged():
    r = [Row(block=0, cells=["姓名：张三", "性别：男", "采样时间：2026-10-09 08:49"], line_ids=[1, 2, 3])]
    m = ext.build_meta(r)
    assert m["patient_name"] == "张三" and m["patient_sex"] == "male" and m["sampled_at"] == "2026-10-09T00:00:00"
