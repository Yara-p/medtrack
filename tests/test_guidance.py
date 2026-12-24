"""指标说明页“如何改善”“关联指标”：解析，以及 data/item_guidance.csv 本身是否完整、格式对。"""
import csv
from pathlib import Path

from app.services import guidance as g

DATA = Path(__file__).resolve().parent.parent / "data"


def test_parse_steps_and_related():
    steps = g.parse_steps("【饮食】偏高时：少吃动物内脏\n\n【运动】快走，每周 150 分钟\n没有标签的一行")
    assert [(s.tag, s.icon) for s in steps] == [("饮食", "diet"), ("运动", "exercise"), ("", "life")]
    assert steps[0].text == "偏高时：少吃动物内脏"
    rel = g.parse_related("DBIL：看直接胆红素占比\nIBIL:看间接\n不合格式的行")
    assert [(r.code, r.note) for r in rel] == [("DBIL", "看直接胆红素占比"), ("IBIL", "看间接")]


def test_guidance_csv_covers_dictionary_and_is_well_formed():
    codes = {r["code"] for r in csv.DictReader(open(DATA / "item_dictionary.csv", encoding="utf-8-sig"))}
    data = g.load_guidance(DATA)
    assert g.validate(data, codes, DATA) == []
