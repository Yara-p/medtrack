"""影像检查第 2 步（services/imaging_lesions.py）：病灶核对、大小和分级解析、类型 / 左右 / 部位。模型输出是伪造的。"""
from pathlib import Path

from app.services import imaging
from app.services import imaging_lesions as L

DATA = Path(__file__).resolve().parents[1] / "data"
SITES = imaging.load_sites(DATA)
TERMS = L.load_terms(DATA)

THYROID = {
    "title": "甲状腺及颈部淋巴结彩超", "sites": ["THYROID", "LYMPH"],
    "findings": "甲状腺右侧叶可见大小约4x4x3mm稍低回声结节，形态规则，边界清，内回声欠均匀。 甲状腺双侧叶可见多个"
                "无回声结节，较大者均约3x3mm，形态规则，边界清，内透声可。CDFI:上述结节内未见明显血流信号。",
    "conclusion": "甲状腺右侧叶稍低回声结节：TI-RADS 3类\n甲状腺双侧叶多发无回声结节：TI-RADS 2类",
}


def blank(**kw):
    d = {k: "" for k in ("name", "quote", "location", "count", "size", "echo", "margin", "shape", "calcification",
                         "blood_flow", "grade")}
    d.update(kw)
    return d


def test_terms_csv_valid():
    assert L.validate_terms(TERMS) == []


def test_parse_size():
    assert L.parse_size("约4x4x3mm").dims_mm == (4, 4, 3)
    assert L.parse_size("6mm×6mm").dims_mm == (6, 6)
    assert L.parse_size("1.2×0.8cm").dims_mm == (12, 8)
    assert L.parse_size("直径约8mm").max_mm == 8
    r = L.parse_size("长径范围约3-6mm")
    assert r.is_range and r.dims_mm == ()
    assert L.parse_size("长径范围约3-6mm，较大者大小约6mm×6mm").dims_mm == (6, 6)
    assert L.parse_size("约3个") is None
    assert L.fmt_size((13.1, 2.7)) == "13.1×2.7 mm"


def test_parse_grade():
    g = L.parse_grade("甲状腺右侧叶稍低回声结节：TI-RADS 3类")
    assert (g.system, g.value, g.num) == ("TI-RADS", "3", 3.0)
    g = L.parse_grade("BI-RADS 4a类")
    assert (g.system, g.value, g.num) == ("BI-RADS", "4a", 4.1)
    g = L.parse_grade("双肺多发结节，LU-RADS2-3S类")
    assert (g.system, g.value, g.num) == ("LU-RADS", "2-3S", 2.0)
    assert L.parse_grade("C-TIRADS 4b类").system == "C-TIRADS"
    assert L.parse_grade("未见异常") is None


def test_lesion_type_uses_head_noun():
    assert L.lesion_type("稍低回声结节", TERMS) == "结节"
    assert L.lesion_type("无回声结节", TERMS) == "结节"          # 不是囊肿
    assert L.lesion_type("结节状钙化灶", TERMS) == "钙化"
    assert L.lesion_type("多发钙化结节影", TERMS) == "结节"
    assert L.lesion_type("类圆形含气囊腔影", TERMS) == "肺大泡"
    assert L.lesion_type("脂肪肝", TERMS) == "弥漫性改变"
    assert L.lesion_type("某种表现", TERMS) == L.OTHER


def test_side_and_site():
    assert L.find_side("甲状腺右侧叶") == "右"
    assert L.find_side("甲状腺双侧叶") == "双侧"
    assert L.find_side("", "双侧颈动脉内中膜厚分别约1.1mm（左）、0.8mm（右）") == "双侧"
    assert L.find_side("", "脂肪肝声像") == ""
    assert L.find_site(["桥脑左侧份"], ["CHEST", "HEAD"], SITES) == "HEAD"
    assert L.find_site(["右侧肾上腺内、外侧肢"], ["CHEST", "HEAD"], SITES, wide=True) == "ADRENAL"
    assert L.find_site(["多发椎体及附件边缘可见骨质增生"], ["SPINE"], SITES) == "SPINE"   # X 线：不找别的部位
    assert L.find_site(["脂肪肝"], ["LIVER_GB"], SITES) == "LIVER_GB"
    assert L.find_site(["某处"], ["THYROID"], SITES) == "THYROID"


def test_negation_and_gate():
    assert L.negated("结节", "肝内未见明显结节", TERMS)
    assert not L.negated("结节", "甲状腺右侧叶可见稍低回声结节", TERMS)
    assert not L.has_lesion_words("双肾内未见明显结石及肿块。前列腺未见明显肿块声像。", TERMS)
    assert L.has_lesion_words("所见正常。\n脂肪肝声像", TERMS)


def test_from_model_verifies_against_text():
    data = {"lesions": [
        blank(name="稍低回声结节", quote="甲状腺右侧叶可见大小约4x4x3mm稍低回声结节，形态规则，边界清，内回声欠均匀。",
              location="甲状腺右侧叶", count="1", size="约4x4x3mm", echo="稍低回声", margin="边界清",
              grade="TI-RADS 3 类"),
        blank(name="无回声结节", quote="甲状腺双侧叶可见多个无回声结节，较大者均约3x3mm，形态规则，边界清，内透声可。",
              location="甲状腺双侧叶", count="多个", size="较大者均约3x3mm", grade="TI-RADS 2类"),
        blank(name="结节", quote="肝内未见明显结节"),                       # 阴性描述：丢掉
        blank(name="钙化灶", quote="右叶见钙化灶", size="约9mm"),          # 原文里没有：整条丢掉
    ]}
    a, b = L.from_model(data, THYROID, TERMS, SITES)
    assert (a["kind"], a["site"], a["side"], a["size_mm"], a["grade_system"], a["grade_value"]) == \
        ("结节", "THYROID", "右", [4, 4, 3], "TI-RADS", "3")
    assert a["count"] == "" and [i["code"] for i in a["issues"]] == ["field_dropped"]  # 编出来的“1”
    assert a["shape"] == "形态规则"                                     # 模型没抄、原句里有：补上
    assert (b["kind"], b["side"], b["size_mm"], b["largest"], b["status"]) == ("结节", "双侧", [3, 3], True, "ok")
    assert L.summary(a, {"THYROID": "甲状腺"}) == "甲状腺 右 甲状腺右侧叶 稍低回声结节 4×4×3 mm · TI-RADS 3类"


def test_size_numbers_must_be_in_quote():
    exam = {"findings": "左叶结节约5x4mm。右叶结节约3x2mm。", "conclusion": "", "sites": ["THYROID"]}
    [x] = L.from_model({"lesions": [blank(name="结节", quote="左叶结节约5x4mm。", size="约3x2mm")]}, exam, TERMS, SITES)
    assert x["size"] == "" and x["issues"][0]["code"] == "field_dropped"


def test_joined_phrases_checked_piece_by_piece():
    exam = {"findings": "双肺见多发结节灶，较大者位于右肺上叶后段，大小约6mm×6mm。", "conclusion": "", "sites": ["CHEST"]}
    [x] = L.from_model({"lesions": [blank(name="多发结节灶", quote="双肺见多发结节灶",
                                           location="双肺（较大者位于右肺上叶后段）")]}, exam, TERMS, SITES)
    assert x["location"] == "双肺（较大者位于右肺上叶后段）" and x["status"] == "ok"


def test_bad_model_output():
    assert L.from_model({"lesions": "x"}, THYROID, TERMS, SITES) == []
    assert L.from_model(None, THYROID, TERMS, SITES) == []
    assert L.from_model({"lesions": [1, {"name": 3}]}, THYROID, TERMS, SITES) == []


def test_reverify_after_text_edit():
    [x] = L.from_model({"lesions": [blank(name="稍低回声结节", quote="甲状腺右侧叶可见大小约4x4x3mm稍低回声结节，",
                                          size="约4x4x3mm")]}, THYROID, TERMS, SITES)
    changed = {**THYROID, "findings": "甲状腺右侧叶可见大小约5x4x3mm稍低回声结节。"}
    [y] = L.reverify({**changed, "lesions": [x]}, TERMS, SITES)["lesions"]
    assert y["size"] == "" and y["status"] == "yellow"


def test_user_edit():
    kinds = [k for k, _ in TERMS.lesions]
    codes = [s.code for s in SITES]
    assert L.edit_errors({"name": "", "kind": ""}, kinds, codes) == {"name": "请填写病灶名称"}
    assert "size" in L.edit_errors({"name": "结节", "size": "很大"}, kinds, codes)
    assert "grade" in L.edit_errors({"name": "结节", "grade": "3类"}, kinds, codes)
    assert "side" in L.edit_errors({"name": "结节", "side": "中"}, kinds, codes)
    form = {"site": "THYROID", "kind": "", "side": "左", "name": "低回声结节", "size": "1.2×0.8cm",
            "grade": "TI-RADS 4a类"}
    x = L.apply_edit(None, form, 5, THYROID, TERMS, SITES)
    assert (x["id"], x["added"], x["kind"], x["size_mm"], x["grade_num"], x["side"], x["status"]) == \
        (5, True, "结节", [12, 8], 4.1, "左", "ok")
    y = L.apply_edit(x, {**form, "size": "约9mm"}, 0, THYROID, TERMS, SITES)
    assert y["size_mm"] == [9] and "original" not in y  # 添加的不存原始内容
