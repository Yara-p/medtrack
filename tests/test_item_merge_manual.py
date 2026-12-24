"""手动“合并到其他指标”的检查（item_merge.py）：不确定就不合并。"""
from datetime import date
from pathlib import Path

from app.services import item_merge as im
from app.services.dictionary import load_dictionary
from app.services.typical import load_typical_ranges

DATA = Path(__file__).resolve().parent.parent / "data"
D = load_dictionary(DATA)
CONV = D.conversions
TYP = load_typical_ranges(DATA)
ITEMS = {it.code: it for it in D.items}


def dict_side(code):
    it = ITEMS[code]
    return im.Side(code, it.name_cn, it.std_unit or "", it.context or "", it.result_type,
                   tuple([it.abbr or ""] + list(it.aliases)))


def custom(name, unit, raw=(), context="", rtype="numeric", code="CUSTOM_1"):
    return im.Side(code, name, unit, context, rtype, tuple(raw))


def res(i, day, value, unit, lo=None, hi=None, ref=None, rtype="numeric", member=1, raw=None):
    return im.Result(i, member, date.fromisoformat(day), rtype, raw if raw is not None else str(value),
                     value, unit, lo, hi, ref)


def chk(src, results, code, target_results=()):
    return im.check(src, results, dict_side(code), CONV, TYP, list(target_results))


def test_own_unit_platelets_merge_and_convert():
    src = custom("血小板计数（Thousand/uL）", "Thousand/uL", ["Platelet Count"])
    c = chk(src, [res(1, "2024-02-06", 178, "Thousand/uL", 140, 400, "140-400")], "PLT")
    assert c.ok and c.lines[0].value == 178 and (c.lines[0].ref_low, c.lines[0].ref_high) == (140, 400)


def test_mg_dl_converted_with_reference():
    src = custom("极低密度脂蛋白", "mg/dL", ["Very Low Density Lipoprotein"])
    c = chk(src, [res(1, "2025-11-14", 8, "mg/dL", None, 29, "≤29")], "VLDL_C")
    assert c.ok and abs(c.lines[0].value - 8 * 0.02586) < 1e-9 and abs(c.lines[0].ref_high - 29 * 0.02586) < 1e-9
    assert c.lines[0].converted


def test_percent_and_absolute_never_merge():
    src = custom("有核红细胞绝对值", "10^9/L", ["Absolute NRBC"])
    c = chk(src, [res(1, "2025-11-14", 0.0, "10^9/L", 0, 0, "0.0-0.0")], "NRBC_PCT")
    assert not c.ok and any("换算不到" in b for b in c.blocks)


def test_free_vs_total_blocked():
    src = custom("游离雌二醇", "pg/mL", ["Free Estradiol"])
    c = chk(src, [res(1, "2025-11-19", 1.26, "pg/mL")], "E2")
    assert not c.ok and any("游离" in b for b in c.blocks)


def test_ratio_and_antibody_blocked():
    src = custom("总胆固醇/高密度脂蛋白胆固醇比值", "", ["Ratio Chol/HDL"])
    assert not chk(src, [res(1, "2026-01-01", 2.5, "")], "AST_ALT").ok
    src = custom("胰岛素抗体", "U/mL", ["INSULIN ANTIBODIES"])
    c = chk(src, [res(1, "2026-01-01", 0.2, "U/mL")], "INS")
    assert not c.ok and any("抗体" in b for b in c.blocks)


def test_specimen_and_type_blocked():
    src = custom("尿白蛋白", "mg/L", ["Albumin, Urine"], context="urine")
    assert any("标本" in b for b in chk(src, [res(1, "2026-01-01", 5, "mg/L")], "ALB").blocks)
    src = custom("高危型人乳头瘤病毒检测", "", ["HPV HIGH RISK RESULT"], rtype="qualitative")
    c = chk(src, [res(1, "2026-01-01", None, "", rtype="qualitative", raw="Negative")], "GLU")
    assert any("结果类型" in b for b in c.blocks)


def test_same_day_conflict_blocked():
    src = custom("血小板计数（Thousand/uL）", "Thousand/uL", ["Platelet Count"])
    c = chk(src, [res(1, "2024-02-06", 178, "Thousand/uL", 140, 400)], "PLT",
            [res(9, "2024-02-06", 180, "10^9/L", 150, 400)])
    assert not c.ok and any("已经有结果" in b for b in c.blocks)
    other_member = [res(9, "2024-02-06", 180, "10^9/L", 150, 400, member=2)]
    assert chk(src, [res(1, "2024-02-06", 178, "Thousand/uL", 140, 400)], "PLT", other_member).ok


def test_wrong_magnitude_blocked():
    """单位能换算，但参考范围数量级不对（多半不是同一个检查）。"""
    src = custom("平均血糖", "mg/dL", ["Estimated Average Glucose"])
    c = chk(src, [res(1, "2026-01-01", 117, "mg/dL", 0, 5000, "0-5000")], "TC")
    assert not c.ok
    c = chk(custom("某指标", "mmol/L"), [res(1, "2026-01-01", 5.0, "mmol/L", 0, 6.0)], "GLU",
            [res(9, "2025-01-01", 5.1, "mmol/L", 3.9, 61.0)])
    assert any("已有结果的参考范围" in b for b in c.blocks)


def test_no_evidence_no_merge():
    """单位能换算，但没有参考范围可比、名称也对不上 → 不确定，不合并。"""
    src = custom("平均血糖", "mg/dL", ["Estimated Average Glucose"])
    c = chk(src, [res(1, "2026-01-01", 117, "mg/dL")], "TC")
    assert not c.ok and not c.evidence
    # 名称包含（有核红细胞 ⊂ 有核红细胞百分比）+ 单位能换算 → 可以
    src = custom("有核红细胞", "/100 WBC", ["Nucleated RBC"])
    assert chk(src, [res(1, "2025-01-08", 0, "/100 WBC", None, 0, "≤0")], "NRBC_PCT").ok


def test_unitless_needs_identical_name():
    src = custom("乙肝表面抗原", "", ["HBsAg (CLIA)"], rtype="qualitative")
    r = [res(1, "2026-01-01", None, "", rtype="qualitative", raw="阴性")]
    assert chk(src, r, "HBSAG").ok                                     # 去掉括号后 HBsAg 是它的写法
    src = custom("沙眼衣原体RNA", "", ["Chlamydia trachomatis RNA"], rtype="qualitative")
    assert not chk(src, r, "HBSAG").ok


def test_unconvertible_unit_blocks_everything():
    src = custom("血小板计数（Thou/mm3）", "Thou/mm3", ["Platelet Count"])
    c = chk(src, [res(1, "2024-02-06", 178, "Thou/mm3", 140, 400), ], "PLT")
    assert not c.ok and any("单位表里没有" in b for b in c.blocks)


def test_candidates_only_safe_targets():
    src = custom("血小板计数（Thousand/uL）", "Thousand/uL", ["Platelet Count"])
    rs = [res(1, "2024-02-06", 178, "Thousand/uL", 140, 400)]
    targets = [(dict_side(c), []) for c in ("PLT", "WBC", "RBC", "MPV", "E2")]
    got = [t.code for t, _ in im.candidates(src, rs, targets, CONV, TYP)]
    assert got[0] == "PLT" and "RBC" not in got and "E2" not in got and "MPV" not in got


def test_weak_evidence_alone_is_not_enough():
    """真实例子（数据库副本）：只靠数量级、或只靠名称包含，都曾给出错误候选。"""
    ag = custom("阴离子间隙", "mmol/L", ["Anion Gap"])
    assert not chk(ag, [res(1, "2026-01-01", 9, "mmol/L", 3, 11, "3-11")], "GLU_RANDOM").ok
    eag = custom("平均血糖", "mg/dL", ["Estimated Average Glucose"])
    assert not chk(eag, [res(1, "2026-01-01", 117, "mg/dL")], "GLU").ok
    # 名称包含 + 参考范围数量级一致：两条都有才可以
    glu = custom("葡萄糖值", "mmol/L", ["GLU value"])
    c = chk(glu, [res(1, "2026-01-01", 5.2, "mmol/L", 3.9, 6.1, "3.9-6.1")], "GLU")
    assert c.ok and len(c.evidence) == 2
    assert not chk(glu, [res(1, "2026-01-01", 5.2, "mmol/L")], "GLU").ok
