"""第 7a 步：对 LLM 抽取的草稿逐项核对。纯函数，不依赖数据库和网络。

1. 匹配字典：名称 → 缩写。名称和缩写指向不同项目、或只有缩写能匹配（名称可能识别错）→ 黄色；
   都匹配不上 → 标记未匹配（确认页再让用户选），绝不自动新建项目。
2. 逐行复核：LLM 照抄的字段必须能在它引用的那一行里找到（容忍全/半角、O/0、l/1 等 OCR 混淆）。
   再按格式给这一行的各段分类（范围 / 单位 / 箭头 / 数值 / 文字），找出放错栏的字段：
   该行恰好只有一个对应类型的段 → 用那一段的 OCR 原文更正并标黄；否则只标黄。
3. 单位校正：先修 OCR 字形混淆（umo1 → umol、Munol → μmol），再对照该项目允许的单位；
   唯一的相近单位 → 应用并标黄；多个 → 列出候选，留给 7b 按数量级判断。unit_raw 永远保留原文。

任何更正都标黄让用户看到；解析不了就不猜。可以对同一份草稿重复运行（结果相同）：
LLM 的原始 unit / reference 保存在 llm_raw 里，每次都从它重新计算。
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Optional

from app.services.body import BODY_CODES, DEFAULT_REFS
from app.services.extraction import issue, norm, parse_reference
from app.services.ocr_layout import Row
from app.services.duplicates import check_duplicates
from app.services.name_match import qualifier_conflict
from app.services.plausibility import PLAUSIBILITY_CODES, check_report
from app.services.text_norm import normalize_alias
from app.services.typical import TypicalRange, range_fits
from app.services.units import Conversion, known_units, normalize_unit

# 本步骤产生的 issue 编码：重新运行时先清掉这些，再重新计算
VERIFY_CODES = {
    "name_code_mismatch", "name_misread", "unmatched", "field_not_in_row", "value_fuzzy",
    "ref_misplaced", "ref_missing", "unit_misplaced", "unit_missing", "unit_corrected",
    "unit_ambiguous", "unit_unknown", "unit_inferred", "unit_magnitude", "low_confidence", "ref_suspect",
    "ref_reocr", "ref_arrow", "llm_match", "llm_new", "unit_sibling",
}
VERIFY_VERSION = 6  # 草稿的 verified 字段：2 = 已做 7a–7c，3 = 加了参考范围箭头 / 上下限检查，4 = 记下 match_source，5 = 重复项提示，6 = 百分比/绝对值按单位改对（unit_sibling）；旧草稿打开核对页时重新核对
LOW_CONFIDENCE = 0.8  # 结果、参考范围所在 OCR 段的置信度低于此值 → 提示（第 7c 步，按样例校准）
_CONTEXT = {"urine": "urine", "stool": "stool"}
_FIELD_LABELS = {"raw_name": "名称", "raw_code": "缩写", "unit_raw": "单位", "ref_text": "参考范围", "flag_raw": "标记"}


@dataclass(frozen=True)
class ItemInfo:
    code: str
    name_cn: str
    std_unit: str
    high_is_normal: bool = False  # 偏高/阳性不算异常（如乙肝表面抗体）


@dataclass
class VerifyContext:
    """index：(归一化别名, context) → 项目编码（来自 ItemAlias 表，含用户别名）。"""
    index: dict[tuple[str, str], str]
    items: dict[str, ItemInfo]
    conversions: list[Conversion] = field(default_factory=list)
    typical: dict[str, TypicalRange] = field(default_factory=dict)  # 第 7b 步：典型参考范围（只判断数量级）
    user_keys: set[tuple[str, str]] = field(default_factory=set)  # index 里来自用户别名的键（核对页重点核对）


# —— OCR 混淆容忍的比较 ——
_FOLD = str.maketrans({"o": "0", "l": "1", "i": "1", "|": "1", "µ": "u", "μ": "u",
                       "~": "-", "～": "-", "—": "-", "–": "-", "－": "-", "至": "-", "，": ","})


def fold(text: Optional[str]) -> str:
    """比较用：NFKC、去空白、小写，再把 OCR 常混淆的字形归为一类（O/0、l/1/I、μ/u、各种横线和波浪线）。"""
    return norm(text).lower().translate(_FOLD)


def in_row(text: Optional[str], row: Row) -> bool:
    """字段（容忍混淆）出现在这一行里。各段拼起来比较：OCR 可能把一个字段切成两段。
    LLM 有时把相邻两段用“ | ”拼成一个字段，这时每一部分都要能找到。"""
    joined = "".join(fold(c) for c in row.cells)
    parts = [fold(t) for t in (text or "").split(" | ")]
    return any(parts) and all(f in joined for f in parts if f)


def strictly_in_row(text: Optional[str], row: Row) -> bool:
    n = norm(text)
    return bool(n) and n in "".join(norm(c) for c in row.cells)


# —— 单元格分类 ——
_ARROWS = {"↑", "↓", "↑↑", "↓↓", "h", "l", "hh", "ll"}
_RANGE_RE = re.compile(r"^[(\[（]?[-+]?\d+(?:\.\d+)?(?:-|~|～|—|–|－|至)+\+?\d+(?:\.\d+)?[)\]）]?(?::1)?$")
_CMP_RE = re.compile(r"^(<=|>=|[<>≤≥＜＞])\d+(?:\.\d+)?$")
_NUM_RE = re.compile(r"^[-+]?\d+(?:\.\d+)?[↑↓]{0,2}$")


def fix_unit_glyphs(text: Optional[str]) -> str:
    """修 OCR 在单位里常见的字形混淆。只改字形，不改含义。"""
    s = unicodedata.normalize("NFKC", text or "").strip().replace(" ", "")
    s = s.replace("µ", "μ")
    s = re.sub(r"^[Mm]un", "μm", s)            # Munol/L → μmol/L（μ 被认成 M，m 被认成 n 或 un）
    s = re.sub(r"(?<=[A-Za-zμ])1(?![\d.])", "l", s)  # mo1 → mol、m1 → ml（字母后面的 1）
    s = re.sub(r"(?<=[A-Za-zμ])0(?=[A-Za-z])", "o", s)  # m0l → mol
    return s


def display_unit(item: dict[str, Any]) -> str:
    """页面上显示的单位：报告上印的写法和识别出的单位是同一个（只是写法不同，如 uIU/mL 和 mIU/L、IU/L 和 U/L）
    时显示报告上的写法；否则显示识别出的（可能校正过的）单位。存储和换算仍用 item["unit"]。"""
    unit, raw = item.get("unit"), item.get("unit_raw")
    if unit and raw:
        fixed = fix_unit_glyphs(raw)
        if normalize_unit(fixed) == unit:
            return fixed
    return unit or raw or ""


def _letters(s: str) -> bool:
    return bool(re.search(r"[A-Za-zμ%/]", s))


def is_unit_like(text: Optional[str]) -> bool:
    s = fix_unit_glyphs(text)
    if not s or _RANGE_RE.match(s) or _CMP_RE.match(s) or _NUM_RE.match(s):
        return False
    if normalize_unit(s) != s or s in _KNOWN_UNITS:
        return True
    return bool(re.fullmatch(r"[A-Za-zμ个%^0-9.]*[A-Za-zμ个%][A-Za-zμ个%^0-9.]*/[A-Za-z0-9.²()]+", s)) or s == "%"


def cell_kind(text: str) -> str:
    """range / unit / arrow / number / text"""
    s = norm(text)
    if not s:
        return "text"
    if s.lower() in _ARROWS:
        return "arrow"
    if _RANGE_RE.match(s) or _CMP_RE.match(s):
        return "range"
    if _NUM_RE.match(s):
        return "number"
    if is_unit_like(s):
        return "unit"
    return "text"


_KNOWN_UNITS = known_units()


# —— 字典匹配 ——
_MARKERS = re.compile(r"^[*☆★※#]+")
_PAREN = re.compile(r"[(（\[【][^)）\]】]*[)）\]】]")
_GREEK = [(re.compile(r"(?<![A-Za-z])[aA](?=[-‐]?[一-龥])"), "α"),
          (re.compile(r"(?<![A-Za-z])[bB](?=[-‐]?[0-9一-龥])"), "β"),
          (re.compile(r"(?<![A-Za-z])[yYr](?=[-‐]?[一-龥])"), "γ")]


def name_variants(name: Optional[str]) -> list[str]:
    """名称原文 → 去掉医院标记（★）→ 去掉括号里的方法说明 → 希腊字母被认成拉丁字母（a-羟丁酸 → α-羟丁酸）。"""
    s = unicodedata.normalize("NFKC", name or "").strip()
    out = [s]
    s = _MARKERS.sub("", s)
    out.append(s)
    out.append(_PAREN.sub("", s))
    # “血红蛋白测定”：原名查不到时再试去掉末尾的“测定”（变体按顺序查，原名优先）
    out += [v[:-2] for v in list(out) if v.endswith("测定") and len(v) > 2]
    for v in list(out):
        g = v
        for pat, rep in _GREEK:
            g = pat.sub(rep, g)
        out.append(g)
    return list(dict.fromkeys(v for v in out if v))


def code_variants(code: Optional[str]) -> list[str]:
    """缩写原文 → 字母后面的 1 当作 l（c1 → Cl）。"""
    s = unicodedata.normalize("NFKC", code or "").strip()
    out = [s, re.sub(r"(?<=[A-Za-z])1(?!\d)", "l", s)]
    return list(dict.fromkeys(v for v in out if v))


def _find_key(index: dict, variants: list[str], context: str) -> Optional[tuple[str, str]]:
    """同 dictionary.lookup 的顺序（当前 context → 通用），返回命中的键。"""
    for v in variants:
        n = normalize_alias(v)
        if not n:
            continue
        for c in ([context, ""] if context else [""]):
            if (n, c) in index:
                return (n, c)
    return None


def _find(index: dict, variants: list[str], context: str) -> Optional[str]:
    key = _find_key(index, variants, context)
    return index[key] if key else None


@dataclass
class Match:
    code: Optional[str]
    issues: list[dict]
    # 匹配来源：alias（字典别名/缩写自动匹配）、user_alias（用户保存的写法）、code（只靠缩写）、
    # code_truncated（名称被截断，按缩写）、mismatch（名称和缩写指向不同项目）、llm（本地模型按含义对应）、None（没匹配上）
    source: Optional[str] = None


def match_item(it: dict, ctx: VerifyContext, row: Optional[Row]) -> Match:
    context = _CONTEXT.get(it.get("sample_type") or "", "")
    name_key = _find_key(ctx.index, name_variants(it.get("raw_name")), context)
    by_name = ctx.index[name_key] if name_key else None
    by_code = _find(ctx.index, code_variants(it.get("raw_code")), context) if it.get("raw_code") else None
    name, code = it.get("raw_name") or "", it.get("raw_code") or ""
    if by_name and by_code and by_name != by_code:
        # 优先相信能在原图这一行里找到的那个字段（LLM 可能改写了名称）
        chosen = by_code if (row is not None and not in_row(name, row) and in_row(code, row)) else by_name
        a, b = ctx.items[by_name].name_cn, ctx.items[by_code].name_cn
        return Match(chosen, [issue("name_code_mismatch", "yellow",
                                    f"名称“{name}”对应{a}，缩写“{code}”对应{b}，请确认是哪一项")], "mismatch")
    if by_name:
        return Match(by_name, [], "user_alias" if name_key in ctx.user_keys else "alias")
    if by_code:
        if _truncated_name(name, by_code, ctx):
            return Match(by_code, [], "code_truncated")
        return Match(by_code, [issue("name_misread", "yellow",
                                     f"名称“{name}”没有匹配上，按缩写 {code} 匹配为{ctx.items[by_code].name_cn}，名称可能识别有误")],
                     "code")
    return Match(None, [issue("unmatched", "yellow", f"没有找到“{name}”这个指标，确认时请选择对应的项目或新建")])


def _unit_key(u: str) -> str:
    """比较单位用：规范写法、去空白、不分大小写（#/100 WBC = #/100WBC）。"""
    return re.sub(r"\s+", "", normalize_unit(u) or "").lower()


def unit_fits(code: str, unit: str, ctx: VerifyContext) -> bool:
    """这一行的单位能不能用在这个指标上（是它的标准单位或能换算过去）。没有单位、指标没有标准单位 → 算能用。"""
    if not unit or code not in ctx.items or not ctx.items[code].std_unit:
        return True
    return _unit_key(fix_unit_glyphs(unit)) in {_unit_key(u) for u in allowed_units(code, ctx)}


def _names_of(code: str, ctx: VerifyContext) -> list[str]:
    """指标的中文名 + 指标库里指向它的所有写法（归一化后的）。"""
    return [ctx.items[code].name_cn] + [a for (a, _), c in ctx.index.items() if c == code]


def llm_match(it: dict, ctx: VerifyContext, unit: str = "") -> Optional[Match]:
    """指标库里没有这个写法时，本地模型按名称含义选的指标（name_match.py，pipeline 里调用）。
    模型说都不是：用它给的中文名（name_cn）在指标库里再找一次；还找不到 → 标黄“新指标”，
    确认提交时按这个中文名新建（review.auto_new_items）。只在名称和样本都没变时采用；总是黄色提示，请用户核对。"""
    lm = it.get("llm_match") or {}
    context = _CONTEXT.get(it.get("sample_type") or "", "")
    if lm.get("name") != it.get("raw_name") or lm.get("context", "") != context:
        return None
    name = it.get("raw_name") or ""
    # 模型选的指标、或译名查到的指标，单位却不是它的单位：多半不是同一个检验（计数 vs 每 100 个白细胞），不套用
    code = lm.get("code") if lm.get("code") in ctx.items and unit_fits(lm["code"], unit, ctx) else None
    name_cn = lm.get("name_cn") or ""
    if code is None and name_cn:
        code = _find(ctx.index, name_variants(name_cn), context)
        if code and not unit_fits(code, unit, ctx):
            code = None
    if code and (qualifier_conflict(f"{name} {name_cn}", _names_of(code, ctx)) or code == lm.get("not_code")):
        code = None  # 游离 / 总对不上（Free Estradiol ≠ 雌二醇），或重复项再问时模型说不是这个指标
    if code and context:
        # 尿/粪便的行，模型选了血液指标，而这个名称在尿/粪便里另有指标（肌酐 → 尿肌酐）：用标本对应的那个
        twin = ctx.index.get((normalize_alias(ctx.items[code].name_cn), context))
        if twin and twin != code and twin in ctx.items:
            code = twin
    if code:
        return Match(code, [issue("llm_match", "yellow",
                                  f"“{name}”在指标库里没有相同的写法，按名称含义对应为{ctx.items[code].name_cn}，请核对")],
                     "llm")
    if name_cn:
        return Match(None, [issue("llm_new", "yellow",
                                  f"指标库里没有“{name}”，确认时将新建为「{name_cn}」，请核对")], "llm_new")
    return None


_SIBLINGS = (("_PCT", "_ABS"), ("_ABS", "_PCT"))


def unit_sibling(m: Match, name: str, unit: str, ctx: VerifyContext) -> Match:
    """百分比 / 绝对值成对的指标（NEUT_PCT / NEUT_ABS、NRBC_PCT / NRBC_ABS…）：名称写法对到了一个，
    单位却只属于另一个（“Nucleated RBC”印的是 10^9/L）→ 按单位改用另一个，黄色提示。单位两边都不认识时不动。"""
    if not unit or unit_fits(m.code, unit, ctx):
        return m
    for a, b in _SIBLINGS:
        if m.code.endswith(a):
            other = m.code[: -len(a)] + b
            if other in ctx.items and ctx.items[other].std_unit and unit_fits(other, unit, ctx):
                return Match(other, m.issues + [issue(
                    "unit_sibling", "yellow",
                    f"“{name}”的单位是 {unit}，按单位对应为{ctx.items[other].name_cn}（不是{ctx.items[m.code].name_cn}），请核对")],
                    m.source)
    return m


def _truncated_name(name: str, code: str, ctx: VerifyContext) -> bool:
    """报告上印的名称被栏宽截断（“丙氨酸氨基转移”），是缩写对应项目某个中文写法的开头（至少 4 个字）。"""
    stems = {normalize_alias(v) for v in name_variants(name)}
    aliases = [a for (a, _), c in ctx.index.items() if c == code]
    return any(len(n) >= 4 and re.search(r"[一-龥]", n) and a.startswith(n) and a != n
               for n in stems for a in aliases)


def split_joined(text: str, kind: str) -> Optional[str]:
    """LLM 把相邻两段用“ | ”拼成一个字段（如参考范围“↑ | 3.88-6.11”）：恰好有一部分是要的类型就取它。"""
    if " | " not in text:
        return None
    hits = [p.strip() for p in text.split(" | ") if cell_kind(p.strip()) == kind]
    return hits[0] if len(hits) == 1 else None


# —— 单位 ——
def allowed_units(code: str, ctx: VerifyContext) -> set[str]:
    """标准单位 ∪ 能一步换算到标准单位的单位（项目专属 + 通用换算）。"""
    std = ctx.items[code].std_unit
    out = {std}
    for c in ctx.conversions:
        if c.item_code in (code, "") and c.to_unit == std:
            out.add(c.from_unit)
    return {u for u in out if u}


def _ukey(u: str) -> str:
    return unicodedata.normalize("NFKC", u).lower().replace("μ", "u").replace("µ", "u")


def _distance(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


@dataclass
class UnitCheck:
    unit: Optional[str]                     # 校正后的标准写法；无法确定时为 None
    candidates: list[str] = field(default_factory=list)
    issue: Optional[dict] = None
    extra: Optional[dict] = None            # 第 7b 步数量级检查的附加提示


def check_unit(unit_raw: Optional[str], code: Optional[str], ctx: VerifyContext, qualitative: bool = False,
               ref_low: Optional[float] = None, ref_high: Optional[float] = None) -> UnitCheck:
    """先按写法（7a），再用印的参考范围和典型范围比数量级（7b）。
    qualitative：结果是阴性/阳性之类，单位只是附带信息（如乙肝表面抗原印 S/CO），不对照允许的单位。"""
    uc = _check_spelling(unit_raw, code, ctx, qualitative)
    if not code or qualitative or code not in ctx.typical:
        return uc
    allowed = allowed_units(code, ctx)
    if not allowed:
        return uc

    def fits(u: str) -> Optional[bool]:
        return range_fits(ref_low, ref_high, u, code, ctx.typical, ctx.conversions)

    raw = (unit_raw or "").strip()
    state = uc.issue["code"] if uc.issue else ("missing" if not raw else "ok")
    name = ctx.items[code].name_cn
    if state == "unit_ambiguous":
        verdict = {u: fits(u) for u in uc.candidates}
        good = [u for u, v in verdict.items() if v]
        if len(good) == 1 and all(v is False for u, v in verdict.items() if u != good[0]):
            iss = issue("unit_corrected", "yellow", f"单位已修正：{raw} → {good[0]}（按参考范围的数值大小判断），请核对")
            iss["by_magnitude"] = True  # 几个候选单位差上千倍、按数量级挑的：核对页仍要重点核对
            return UnitCheck(good[0], uc.candidates, iss)
        return uc
    if state == "unit_unknown":
        good = sorted(u for u in allowed if fits(u))
        if len(good) == 1:
            return UnitCheck(None, good, issue(
                "unit_unknown", "yellow",
                f"单位“{raw}”不是{name}的常用单位；按参考范围的数值大小，可能是 {good[0]}，请核对"))
        return uc
    if state == "missing":
        verdict = {u: fits(u) for u in sorted(allowed)}
        good = [u for u, v in verdict.items() if v]
        if len(good) == 1:
            return UnitCheck(good[0], good, issue(
                "unit_inferred", "yellow", f"原图没有单位，按参考范围的数值大小推断为 {good[0]}，请核对"))
        if good:
            return UnitCheck(None, good, issue(
                "unit_inferred", "yellow", f"原图没有单位，按数值大小可能是 {' 或 '.join(good)}，请核对"))
        if any(v is False for v in verdict.values()):
            return UnitCheck(None, [], issue("unit_inferred", "yellow", "原图没有单位，请对照原图核对"))
        return uc
    # 单位已确定（原文合法，或 7a 已修正）：数量级不合理只提示，不改
    if uc.unit and fits(uc.unit) is False:
        uc.extra = issue("unit_magnitude", "yellow",
                         f"按 {uc.unit} 计，参考范围的数值大小不合常理，请核对单位")
    return uc


def _check_spelling(unit_raw: Optional[str], code: Optional[str], ctx: VerifyContext,
                    qualitative: bool = False) -> UnitCheck:
    """第 7a 步：修字形、对照允许的单位、按编辑距离找相近单位。"""
    raw = (unit_raw or "").strip()
    if not raw:
        return UnitCheck(None)
    plain = normalize_unit(raw)
    fixed = normalize_unit(fix_unit_glyphs(raw))
    allowed = allowed_units(code, ctx) if code and not qualitative else set()
    if not allowed:
        # 未匹配的项目，或本身没有单位的项目（比值、定性）：只修字形，修出来是已知单位才用
        if fixed != plain and fixed in _KNOWN_UNITS:
            return UnitCheck(fixed, [fixed], issue("unit_corrected", "yellow", f"单位已修正：{raw} → {fixed}，请核对"))
        return UnitCheck(plain)
    if plain in allowed:
        return UnitCheck(plain)
    if fixed in allowed:
        return UnitCheck(fixed, [fixed], issue("unit_corrected", "yellow", f"单位已修正：{raw} → {fixed}，请核对"))
    k = _ukey(fixed)
    dist = {u: _distance(k, _ukey(u)) for u in allowed}
    best = min(dist.values())
    cands = sorted(u for u, d in dist.items() if d == best) if best <= 2 and best * 2 <= len(k) else []
    if len(cands) == 1:
        return UnitCheck(cands[0], cands, issue("unit_corrected", "yellow", f"单位已修正：{raw} → {cands[0]}，请核对"))
    if cands:
        return UnitCheck(None, cands, issue("unit_ambiguous", "yellow",
                                            f"单位“{raw}”可能是 {' 或 '.join(cands)}，请对照原图选择"))
    std = ctx.items[code].std_unit
    return UnitCheck(None, [], issue("unit_unknown", "yellow",
                                     f"单位“{raw}”不是{ctx.items[code].name_cn}的常用单位（通常是 {std}），请核对"))


# —— 放错栏的字段 ——
def _row_cells(row: Row, kind: str, exclude: set[str]) -> list[str]:
    return [c for c in row.cells if cell_kind(c) == kind and norm(c) not in exclude]


def fix_columns(unit: str, ref: str, result: str, row: Row, name: str = "", code: str = "") -> tuple[str, str, list[dict]]:
    """返回 (unit, ref, issues)。只在“这一行恰好只有一个对应类型的段”时更正，用那一段的 OCR 原文。
    结果、名称、缩写所在的段不参与（缩写 A/G、AST/ALT 看起来像单位）。"""
    issues: list[dict] = []
    exclude = {norm(t) for t in (result, name, code) if t}
    ranges = _row_cells(row, "range", exclude)
    unit_cells = _row_cells(row, "unit", exclude)

    ref_kind = cell_kind(ref) if ref else None
    unit_kind = cell_kind(unit) if unit else None
    new_ref, new_unit = ref, unit

    # 参考范围栏里是箭头或单位
    if ref and ref_kind in ("arrow", "unit"):
        what = "箭头" if ref_kind == "arrow" else "单位"
        if len(ranges) == 1:
            new_ref = ranges[0]
            issues.append(issue("ref_misplaced", "yellow", f"参考范围“{ref}”像是{what}，已按原图同一行改为“{new_ref}”，请核对"))
        else:
            new_ref = ""
            issues.append(issue("ref_misplaced", "yellow", f"参考范围“{ref}”像是{what}，请对照原图填写"))
        if ref_kind == "unit" and not unit:
            new_unit = ref  # 单位填进了参考范围栏，单位又是空的
    # 单位栏里是参考范围（如白球比的“(1.2-2.4):1”）
    if unit and unit_kind == "range":
        if not new_ref:
            new_ref = unit
            issues.append(issue("unit_misplaced", "yellow", f"“{unit}”是参考范围，不是单位，已移到参考范围，请核对"))
        else:
            issues.append(issue("unit_misplaced", "yellow", f"单位“{unit}”像是参考范围，请核对"))
        new_unit = ""
        if len(unit_cells) == 1:
            new_unit = unit_cells[0]
    # 单位栏里不是单位（如“十”，没有字母、没有 %、没有 /）
    elif unit and not _letters(fix_unit_glyphs(unit)):
        if len(unit_cells) == 1:
            new_unit = unit_cells[0]
            issues.append(issue("unit_misplaced", "yellow", f"单位“{unit}”不像单位，已按原图同一行改为“{new_unit}”，请核对"))
        else:
            new_unit = ""
            issues.append(issue("unit_misplaced", "yellow", f"单位“{unit}”不像单位，请对照原图核对"))
    # 漏了单位：这一行有且只有一个像单位的段
    if not new_unit and not unit and len(unit_cells) == 1 and unit_cells[0] != new_ref:
        new_unit = unit_cells[0]
        issues.append(issue("unit_missing", "yellow", f"漏了单位，已按原图同一行补为“{new_unit}”，请核对"))
    # 漏了参考范围：这一行有且只有一个像参考范围的段
    if not new_ref and not ref and len(ranges) == 1 and norm(ranges[0]) != norm(unit):
        new_ref = ranges[0]
        issues.append(issue("ref_missing", "yellow", f"漏了参考范围，已按原图同一行补为“{new_ref}”，请核对"))
    return new_unit, new_ref, issues


# —— 整项核对 ——
def _status(issues: list[dict]) -> str:
    levels = {i["level"] for i in issues}
    return "red" if "red" in levels else "yellow" if "yellow" in levels else "ok"


def _cell_confidence(text: str, row: Row, confidence: dict[int, float]) -> Optional[float]:
    """包含 text 的那些段里最低的 OCR 置信度；找不到返回 None。"""
    f = fold(text)
    if not f:
        return None
    vals = [confidence[lid] for lid, c in zip(row.line_ids, row.cells) if f in fold(c) and lid in confidence]
    return min(vals) if vals else None


# 参考范围的准确性：不应该带箭头；“A-B”必须 A < B（年龄条件“18-60岁”不算）（用户要求 2026-11-16）
_REF_ARROW = re.compile(r"[↑↓→←]")
_REF_PAIR = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*(?:-|~|～|—|–|－|至)+\s*(\d+(?:\.\d+)?)(?![\d.])(?!\s*岁)")


def ref_order_bad(ref: Optional[str]) -> bool:
    """参考范围里有 “A-B” 且 A ≥ B（多半是 OCR 读错，如 1.7~8.3 读成 17~8.3）。"""
    return any((a := float(m.group(1))) >= (b := float(m.group(2))) and not a == b == 0
               for m in _REF_PAIR.finditer(norm(ref)))


def strip_ref_arrows(ref: Optional[str]) -> tuple[str, Optional[str]]:
    """去掉参考范围里的箭头（多半是结果栏的偏高 / 偏低标记混了进来）。返回 (去掉后的文字, ↑ 或 ↓ 或 None)。"""
    s = norm(ref)
    arrows = _REF_ARROW.findall(s)
    flag = next((a for a in arrows if a in "↑↓"), None)
    return _REF_ARROW.sub("", s), flag


# —— 进核对页之前，对 A ≥ B 的参考范围格子重新 OCR（pipeline._reocr_refs 调用；这里只放纯逻辑）——
REOCR_MAX_EDIT = 2  # 重新识别的结果和原来最多差几个字符（防止拿到相邻格子的文字）


def reocr_line(it: dict, lines_by_id: dict[int, dict]) -> Optional[dict]:
    """这一项要不要重新识别参考范围：A ≥ B、来自图片、用户没改过、还没试过；参考范围正好在一个 OCR 段里。
    返回那个 OCR 段（line），否则 None。"""
    ref = it.get("ref_text")
    if it.get("edited") or it.get("added") or "ref_reocr" in it or not ref_order_bad(ref):
        return None
    target = fold(ref)
    hits = [lines_by_id[i] for i in it.get("line_ids") or [] if i in lines_by_id and target in fold(lines_by_id[i]["text"])]
    return hits[0] if len(hits) == 1 else None


def pick_reocr(orig: str, results: list[tuple[str, float, list[float]]], band: tuple[float, float]) -> Optional[str]:
    """从放大后重新识别的结果里挑出这一格：中心在原来那一段的高度范围内、能解析成 A < B 的范围、
    和原文最多差 REOCR_MAX_EDIT 个字符。results：(文字, 置信度, 放大图里的框)。挑不出返回 None。"""
    from rapidfuzz.distance import Levenshtein

    best = None
    for text, conf, (x1, y1, x2, y2) in results:
        cy = (y1 + y2) / 2
        if not band[0] <= cy <= band[1]:
            continue
        clean, _ = strip_ref_arrows(text)
        p = parse_reference(clean)
        if not p.parsed or ref_order_bad(clean) or p.low is None or p.high is None:
            continue
        d = Levenshtein.distance(fold(orig), fold(text))
        if d > REOCR_MAX_EDIT:
            continue
        if best is None or (d, -conf) < best[0]:
            best = ((d, -conf), norm(text))
    return best[1] if best else None


def check_ref_text(ref: Optional[str]) -> list[str]:
    """返回参考范围原文的可疑之处（提示文字，空列表 = 没问题）。只提示，不改值。"""
    s = norm(ref)
    if not s:
        return []
    out = []
    if _REF_ARROW.search(s):
        out.append(f"参考范围“{s}”里有箭头，参考范围不应该带箭头，可能混进了结果的标记，请核对原图")
    for m in _REF_PAIR.finditer(s):
        a, b = float(m.group(1)), float(m.group(2))
        if a >= b and not a == b == 0:  # 0.0-0.0（如有核红细胞绝对值）是医院本来就这样印的
            out.append(f"参考范围“{s}”的下限 {m.group(1)} 不小于上限 {m.group(2)}，可能识别错误，请核对原图")
            break
    return out


def _fix_ref(it: dict, out: dict) -> dict:
    """参考范围的两种自动修正（都标黄、写明改了什么，用户改过的项目不动）：
    1. 进核对页前重新 OCR 得到的结果（it["ref_reocr"]，pipeline._reocr_refs）——只在原文没变时采用；
    2. 去掉混进来的箭头；原来没有标记的，把 ↑ / ↓ 记为这一项的标记（异常仍按数值和范围判断）。"""
    if it.get("edited") or it.get("added") or it.get("ref_rows"):
        return out
    issues = list(out["issues"])
    ref = out.get("ref_text") or ""
    reocr = it.get("ref_reocr") or {}
    if reocr.get("to") and norm(ref) == norm(reocr.get("from")):
        issues = [i for i in issues if i["code"] != "ref_unparsed"]
        issues.append(issue("ref_reocr", "yellow", f"参考范围已重新识别：{norm(ref)} → {reocr['to']}，请核对原图"))
        ref = reocr["to"]
    clean, arrow = strip_ref_arrows(ref)
    if clean != norm(ref):
        issues = [i for i in issues if i["code"] != "ref_unparsed"]
        issues.append(issue("ref_arrow", "yellow", f"参考范围里的箭头已去掉：{norm(ref)} → {clean}，请核对"))
        ref = clean
        if arrow and not out.get("flag_raw"):
            out["flag_raw"] = arrow
    if ref != (out.get("ref_text") or ""):
        p = parse_reference(ref)
        out.update(ref_text=ref or None, ref_low=p.low, ref_high=p.high)
        if ref and not p.parsed:
            issues.append(issue("ref_unparsed", "yellow", f"参考范围“{ref}”无法解析，请核对"))
    out["issues"] = issues
    return out


def verify_item(it: dict, row: Optional[Row], ctx: VerifyContext,
                confidence: Optional[dict[int, float]] = None) -> dict:
    """返回新的项目字典（不修改传入的）。row 为 None 表示行号无效（第 6 步已标红）。"""
    out = dict(it)
    llm_raw = dict(it.get("llm_raw") or {"unit_raw": it.get("unit_raw"), "ref_text": it.get("ref_text"),
                                         "ref_low": it.get("ref_low"), "ref_high": it.get("ref_high"),
                                         "flag_raw": it.get("flag_raw")})
    out["llm_raw"] = llm_raw
    issues = [i for i in it.get("issues", []) if i["code"] not in VERIFY_CODES | PLAUSIBILITY_CODES]
    unit, ref = llm_raw["unit_raw"] or "", llm_raw["ref_text"] or ""
    out.update(unit_raw=llm_raw["unit_raw"], ref_text=llm_raw["ref_text"], ref_low=llm_raw["ref_low"],
               ref_high=llm_raw["ref_high"], flag_raw=llm_raw["flag_raw"])

    if row is not None:
        # 结果：第 6 步按原文严格查找；找不到但容忍混淆后能找到 → 降为黄色，显示原图文字
        value = it.get("raw_value") or ""
        if any(i["code"] == "not_located" for i in issues) and fold(value) and                 any(fold(value) in fold(c) for c in row.cells):
            issues = [i for i in issues if i["code"] != "not_located"]
            issues.append(issue("value_fuzzy", "yellow", f"结果“{value}”与原图文字略有不同（可能是 O/0、l/1 混淆），请核对"))
        # 跨行的参考范围已在 extraction.check_ref_rows 按那几行核对过，这里只看本行的不适用
        multi_ref = bool(it.get("ref_rows"))
        for key in ("raw_name", "raw_code", "unit_raw", "ref_text", "flag_raw"):
            if key == "ref_text" and multi_ref:
                continue
            text = llm_raw.get(key) if key in llm_raw else it.get(key)
            if text and not in_row(text, row):
                issues.append(issue("field_not_in_row", "yellow",
                                    f"{_FIELD_LABELS[key]}“{text}”在原图对应的行里找不到，请核对"))
        if not multi_ref and (part := split_joined(ref, "range")) is not None:
            issues.append(issue("ref_misplaced", "yellow", f"参考范围“{ref}”混进了相邻的内容，已改为“{part}”，请核对"))
            ref = part
        if (part := split_joined(unit, "unit")) is not None:
            issues.append(issue("unit_misplaced", "yellow", f"单位“{unit}”混进了相邻的内容，已改为“{part}”，请核对"))
            unit = part
        unit, ref, col_issues = fix_columns(unit, ref, value, row, it.get("raw_name") or "", it.get("raw_code") or "")
        issues += col_issues
        if ref != (llm_raw["ref_text"] or ""):
            p = parse_reference(ref)
            out.update(ref_text=ref or None, ref_low=p.low, ref_high=p.high,
                       flag_raw=llm_raw["flag_raw"] or p.flag)
            issues = [i for i in issues if i["code"] != "ref_unparsed"]
            if ref and not p.parsed:
                issues.append(issue("ref_unparsed", "yellow", f"参考范围“{ref}”无法解析，请核对"))
        out["unit_raw"] = unit or None
        if confidence:
            vc = _cell_confidence(value, row, confidence)
            out["value_confidence"] = vc
            for label, text, c in (("结果", value, vc), ("参考范围", ref, _cell_confidence(ref, row, confidence))):
                if c is not None and c < LOW_CONFIDENCE:
                    issues.append(issue("low_confidence", "yellow",
                                        f"{label}“{text}”识别把握较低（{c:.0%}），请核对原图"))

    out["issues"] = issues
    out = _fix_ref(it, out)  # 重新识别的结果、去掉箭头：放在单位检查之前，按改好的范围判断数量级
    issues = out["issues"]

    # 确认页上用户选定的标准项目 / 新建项目，不再自动匹配（review.py）
    if it.get("user_item_code") in ctx.items:
        m = Match(it["user_item_code"], [], "user_pick")
    elif it.get("new_item"):
        m = Match(None, [], "new")
    else:
        m = match_item(it, ctx, row)
        if m.code is None:
            m = llm_match(it, ctx, unit) or m
        else:
            m = unit_sibling(m, it.get("raw_name") or "", unit, ctx)
    issues += m.issues
    out["match_source"] = m.source
    out["item_code"] = m.code
    out["item_name"] = ctx.items[m.code].name_cn if m.code else (it.get("new_item") or {}).get("name")
    # 报告上没印参考范围、但有公认标准的项目（BMI）：补上标准范围，标 ref_default（页面注明“成人标准”）
    out.pop("ref_default", None)
    if m.code in DEFAULT_REFS and not out.get("ref_text") and not it.get("ref_options"):
        p = parse_reference(DEFAULT_REFS[m.code])
        out.update(ref_text=DEFAULT_REFS[m.code], ref_low=p.low, ref_high=p.high, ref_default=True)

    uc = check_unit(unit, m.code, ctx, qualitative=it.get("result_type") == "qualitative",
                    ref_low=out.get("ref_low"), ref_high=out.get("ref_high"))
    out["unit"] = uc.unit
    out["unit_candidates"] = uc.candidates
    issues += [i for i in (uc.issue, uc.extra) if i]
    if (m.code and not unit and not uc.unit and uc.issue is None and ctx.items[m.code].std_unit
            and it.get("result_type") != "qualitative"
            and (m.code in BODY_CODES or len(allowed_units(m.code, ctx)) == 1)):
        # 只有一种单位的指标（身高 / 体重 / BMI、eGFR、钾…）：原图没印、也推断不出时直接用它（黄色提示，2026-11-22）
        out["unit"] = ctx.items[m.code].std_unit
        issues.append(issue("unit_inferred", "yellow", f"原图没有单位，按 {out['unit']} 记录，请核对"))
    if not out.get("ref_default"):
        refs = [out.get("ref_text")] + [o.get("text") for o in it.get("ref_options") or []]
        msgs = list(dict.fromkeys(m for r in refs for m in check_ref_text(r)))
        if any("下限" in m for m in msgs):  # 下限大于上限时第 6 步只说“无法解析”，换成更具体的说法
            issues = [i for i in issues if i["code"] != "ref_unparsed"]
        issues += [issue("ref_suspect", "yellow", m) for m in msgs]
    out["issues"] = issues
    out["status"] = _status(issues)
    return out


def verify_draft(draft: dict[str, Any], rows_by_image: dict[int, list[Row]], ctx: VerifyContext,
                 confidence: Optional[dict[int, float]] = None) -> dict[str, Any]:
    """对整份草稿逐项核对，返回新草稿。rows_by_image：每页发给 LLM 的行（R 行号 = 下标 + 1）；
    confidence：line_id → OCR 置信度（PDF 文字层为 1.0；手动录入没有）。
    逐项（7a/7b）之后，再对整份报告做公式、数量级检查和预判异常（7c，plausibility.py）。"""
    out = []
    for it in draft.get("items", []):
        rows = rows_by_image.get(it.get("image_id"), [])
        r = it.get("row") or 0
        # 用户改过的不再和原图逐行比对；按版式直接读出的（MyChart，不经过 LLM）也不比对：row 是虚拟的
        row = rows[r - 1] if 1 <= r <= len(rows) and not it.get("edited") and not it.get("parser") else None
        out.append(verify_item(it, row, ctx, confidence))
    out = check_report(out, {c: i.std_unit for c, i in ctx.items.items()},
                       {c: i.name_cn for c, i in ctx.items.items()},
                       {c: i.high_is_normal for c, i in ctx.items.items()},
                       ctx.conversions, manual=draft.get("source") == "manual")
    out = check_duplicates(out)  # 同一份检查单里对应同一个指标的行（含 AI 译名和已识别指标重名）
    out = [compact_item({**it, "status": _status(it["issues"])}) for it in out]
    return {**draft, "items": out, "verified": VERIFY_VERSION}


_CJK_GAP = re.compile(r"(?<=[　-〿一-鿿＀-￯])\s+|\s+(?=[　-〿一-鿿＀-￯])")


def compact_item(it: dict) -> dict:
    """去掉识别文字里的空白（多为换行拼接带进来的，如“糖 尿病或高血压：<2.6mmo m/L”）：
    结果、单位、参考范围（含分段）去掉全部空白；项目名称只去掉汉字旁边的（“Vitamin D”保留）。
    只改显示和保存的文字；llm_raw 原样保留，和原图比对时本来就不看空白。"""
    def nospace(v):
        return "".join(v.split()) if isinstance(v, str) else v
    out = dict(it)
    for k in ("raw_value", "unit_raw", "ref_text"):
        out[k] = nospace(out.get(k))
    if isinstance(out.get("raw_name"), str):
        out["raw_name"] = _CJK_GAP.sub("", out["raw_name"]).strip()
    if out.get("ref_options"):
        out["ref_options"] = [{**o, "label": nospace(o.get("label")), "text": nospace(o.get("text"))}
                              for o in out["ref_options"]]
    return out
