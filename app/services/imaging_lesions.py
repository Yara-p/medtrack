"""影像检查第 2 步：从所见和结论里摘出病灶（结节、囊肿、斑块…）。纯函数，不依赖数据库。

分工（准确性优先，模型只“抄”）：
- 本地模型：把一段描述拆成一个个病灶，逐字抄出病灶名称、原句、位置、数量、大小、回声、边界、形态、钙化、血流，
  并把结论里的分级对到这个病灶（SCHEMA / SYSTEM_PROMPT）。
- 代码：病灶类型（名称里最靠后的关键词，data/imaging_terms.csv）、左右、部位（imaging_sites.csv）由代码从原文判断；
  模型抄的每个短语都必须逐字出现在原文里，否则去掉并标黄；大小、分级用正则解析，数字必须在原句里。
  只标黄、不改原文、不拦确认提交。
"""
from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from app.services.imaging import Site

TERMS_FILE = "imaging_terms.csv"
TEXT_FIELDS = ("location", "count", "echo", "margin", "shape", "calcification", "blood_flow")
FIELD_LABELS = {"name": "病灶名称", "location": "位置", "count": "数量", "size": "大小", "echo": "回声/密度",
                "margin": "边界", "shape": "形态", "calcification": "钙化", "blood_flow": "血流", "grade": "分级"}
OTHER = "其他"
SIDES = ("左", "右", "双侧")
MAX_LESIONS = 20
NEG_WINDOW = 8  # 病灶词前面这么多个字以内（同一分句）有“未见”等 = 没有这个病灶


@dataclass(frozen=True)
class Terms:
    lesions: tuple[tuple[str, tuple[str, ...]], ...]   # （类型，关键词…），按 CSV 顺序
    negative: tuple[str, ...]
    largest: tuple[str, ...]
    attrs: dict[str, tuple[str, ...]]                   # echo / margin / shape / calcification / blood_flow → 词


def load_terms(data_dir: Path) -> Terms:
    with open(data_dir / TERMS_FILE, encoding="utf-8-sig", newline="") as f:
        rows = [r for r in csv.DictReader(f) if (r.get("field") or "").strip()]
    words = lambda r: tuple(k.strip() for k in (r.get("keywords") or "").split("|") if k.strip())  # noqa: E731
    lesions = tuple((r["value"].strip(), words(r)) for r in rows if r["field"].strip() == "lesion")
    pick = lambda f: tuple(k for r in rows if r["field"].strip() == f for k in words(r))  # noqa: E731
    attrs = {f: pick(f) for f in ("echo", "margin", "shape", "calcification", "blood_flow")}
    return Terms(lesions, pick("negative"), pick("largest"), attrs)


def validate_terms(t: Terms) -> list[str]:
    errors = []
    names = [n for n, _ in t.lesions]
    for n in sorted({n for n in names if names.count(n) > 1}):
        errors.append(f"病灶类型重复：{n}")
    for n, kws in t.lesions:
        if not kws:
            errors.append(f"病灶类型“{n}”没有关键词")
    if not t.negative:
        errors.append("没有阴性描述词（未见…）")
    return errors


# —— 原文比对 ——
_FOLD = str.maketrans({"×": "x", "X": "x", "*": "x", "＊": "x", "（": "(", "）": ")", "：": ":", "，": ",",
                       "；": ";", "＜": "<", "＞": ">", "～": "~", "－": "-", "—": "-"})


def fold(s: str) -> str:
    """比对用：去空白、全角半角、乘号统一、小写。"""
    return re.sub(r"\s+", "", (s or "")).translate(_FOLD).lower()


def in_text(phrase: str, text: str) -> bool:
    """整句在原文里；或者模型把几处原文用逗号、括号连在一起时，每一段都在原文里。"""
    if not phrase:
        return False
    t = fold(text)
    if fold(phrase) in t:
        return True
    parts = [p for p in re.split(r"[，,、；;（）()]", phrase) if p.strip()]
    return len(parts) > 1 and all(fold(p) in t for p in parts)


# —— 大小 ——
_UNIT = r"(mm|cm|毫米|厘米)"
_NUM = r"(\d+(?:\.\d+)?)"
SIZE = re.compile(rf"{_NUM}\s*{_UNIT}?(?:\s*[x×X*＊]\s*{_NUM}\s*{_UNIT}?)?(?:\s*[x×X*＊]\s*{_NUM}\s*{_UNIT}?)?")
RANGE = re.compile(rf"{_NUM}\s*[-~～—]\s*{_NUM}\s*{_UNIT}")


@dataclass(frozen=True)
class Size:
    raw: str
    dims_mm: tuple[float, ...]   # 各维（毫米）；范围写法（3-6mm）为空
    is_range: bool = False

    @property
    def max_mm(self) -> Optional[float]:
        return max(self.dims_mm) if self.dims_mm else None


def parse_size(text: str) -> Optional[Size]:
    """“约4x4x3mm”“6mm×6mm”“1.2×0.8cm”“直径约8mm”“长径范围约3-6mm”。没有单位的数字不算。
    同时有范围和具体大小（“长径范围约3-6mm，较大者大小约6mm×6mm”）时取具体大小。"""
    t = text or ""
    ranges = [r.span() for r in RANGE.finditer(t)]
    for m in SIZE.finditer(t):
        nums = [m.group(i) for i in (1, 3, 5) if m.group(i)]
        units = [m.group(i) for i in (2, 4, 6) if m.group(i)]
        if not units or any(a <= m.start() < b for a, b in ranges):
            continue
        factor = 10.0 if units[-1] in ("cm", "厘米") else 1.0
        return Size(m.group(0).strip(), tuple(round(float(n) * factor, 2) for n in nums))
    r = RANGE.search(t)
    return Size(r.group(0), (), True) if r else None


def fmt_size(dims: list[float] | tuple[float, ...]) -> str:
    return "×".join(f"{d:g}" for d in dims) + " mm" if dims else ""


# —— 分级 ——
GRADE = re.compile(r"(C-?TI-?RADS|ACR\s*TI-?RADS|TI-?RADS|BI-?RADS|Lung-?RADS|LU-?RADS|O-?RADS|PI-?RADS)"
                   r"\s*[:：]?\s*(\d[a-cA-C]?(?:\s*[-~～]\s*\d[a-cA-C]?)?\s*[sS]?)\s*(类|级)?", re.I)
_SYSTEMS = {"ctirads": "C-TIRADS", "acrtirads": "ACR TI-RADS", "tirads": "TI-RADS", "birads": "BI-RADS",
            "lungrads": "Lung-RADS", "lurads": "LU-RADS", "orads": "O-RADS", "pirads": "PI-RADS"}


@dataclass(frozen=True)
class Grade:
    raw: str
    system: str
    value: str        # “3”“4a”“2-3S”
    num: float        # 趋势用：4a → 4.1，2-3S → 2


def parse_grade(text: str) -> Optional[Grade]:
    m = GRADE.search(text or "")
    if not m:
        return None
    system = _SYSTEMS.get(re.sub(r"[\s-]", "", m.group(1)).lower(), m.group(1).upper())
    value = re.sub(r"\s+", "", m.group(2))
    first = re.match(r"(\d)([a-cA-C])?", value)
    num = float(first.group(1)) + ({"a": 0.1, "b": 0.2, "c": 0.3}.get((first.group(2) or "").lower(), 0.0))
    return Grade(m.group(0).strip(), system, value, num)


# —— 类型、左右、部位 ——
def lesion_type(name: str, terms: Terms) -> str:
    """名称里结束位置最靠后的关键词（中文的中心词在后）。同一位置取更长的词。"""
    best: tuple[int, int, str] = (-1, 0, OTHER)
    for kind, kws in terms.lesions:
        for k in kws:
            i = (name or "").rfind(k)
            if i >= 0 and (i + len(k), len(k)) > best[:2]:
                best = (i + len(k), len(k), kind)
    return best[2]


def find_side(*texts: str) -> str:
    """位置优先，再看原句。同时有左和右 = 双侧。"""
    for t in texts:
        t = re.sub(r"[（(][左右][）)]", "", t or "")  # “1.1mm（左）、0.8mm（右）”是测量值的标注
        if re.search(r"双侧|两侧|双[肺肾乳侧叶]", t):
            return "双侧"
        left, right = "左" in t, "右" in t
        if left and right:
            return "双侧"
        if left or right:
            return "左" if left else "右"
    return ""


def find_site(texts: list[str], exam_sites: list[str], sites: list[Site], wide: bool = False) -> str:
    """原句、位置里最先出现的部位：先找这个检查的部位；wide（CT / MRI，一次扫到好几个器官）时再找别的部位
    （胸部 CT 顺带看到肾上腺）。超声、X 线不找别的部位（颈椎片的“附件边缘”不是子宫附件）。"""
    own = [s for s in sites if s.code in exam_sites]
    others = [s for s in sites if s.code not in exam_sites] if wide or not own else []
    for group in (own, others):
        for t in texts:
            best: tuple[int, int, str] = (10 ** 6, 0, "")
            for s in group:
                for k in s.text_keywords + s.title_keywords:
                    i = (t or "").find(k)
                    if i >= 0 and (i, -len(k)) < best[:2]:  # 同一位置取更长的词：“肾上腺”不是“肾”
                        best = (i, -len(k), s.code)
            if best[2]:
                return best[2]
    return exam_sites[0] if exam_sites else ""


def negated(name: str, quote: str, terms: Terms) -> bool:
    """“肝内未见明显结节”：名称前面同一分句 8 个字以内有“未见”等。"""
    i = (quote or "").find(name or "\0")
    if i < 0:
        return False
    before = re.split(r"[，,。；;]", quote[max(0, i - NEG_WINDOW):i])[-1]
    return any(n in before for n in terms.negative)


def has_lesion_words(text: str, terms: Terms) -> bool:
    """有没有（不是“未见…”的）病灶词：没有就不必问模型（未见明显异常的检查省时间）。"""
    for _, kws in terms.lesions:
        for k in kws:
            for m in re.finditer(re.escape(k), text or ""):
                before = re.split(r"[，,。；;\n]", text[max(0, m.start() - NEG_WINDOW):m.start()])[-1]
                if not any(n in before for n in terms.negative):
                    return True
    return False


# —— 模型 ——
SYSTEM_PROMPT = """你从中文影像检查报告（超声、CT、X线、MRI）的“所见”和“结论”里摘出病灶。只抄原文，不推断，不改写，不换说法。
规则：
1. 每个病灶一条（结节、囊肿、斑块、结石、息肉、肿块、钙化灶、肌瘤、低密度灶、积液、脂肪肝等）。同一处“多个/多发”的写成一条，count 抄“多个”“多发”。
2. name 抄病灶名称原文，例如“稍低回声结节”“无回声结节”“斑块”“结节状钙化灶”“脂肪肝”。不要改成别的说法（“无回声结节”不能写成“囊肿”）。
3. quote 逐字抄出描述这个病灶的那一句原文（所见里的那句；所见没有的抄结论里的那句）。
4. location、count、size、echo、margin、shape、calcification、blood_flow 都逐字抄原文短语，原文没有就写空字符串，不要猜，不要写“1”“全肝”这类原文没有的字。
5. size 只抄这个病灶的大小，带单位，例如“约4x4x3mm”“较大者约13.1x2.7mm”“直径约8mm”。
6. grade 抄结论里明确对应这个病灶的分级原文，例如“TI-RADS 3类”“BI-RADS 4a类”；对不上就写空字符串。
7. “未见明显结节”“未见异常”之类的阴性描述不要输出。测量值（内中膜厚、内径）不是病灶。
8. 最多 20 条。
9. measures 放测量值（颈动脉内中膜厚、甲状腺体积、前列腺体积、脾厚、射血分数 EF、子宫内膜厚度等）：name 抄测量名称原文，
   value 抄数值原文（带单位，左右分别写的带上“（左）”“（右）”，分两条），quote 抄原句。没有就输出空数组。病灶的大小不要放在这里。"""

_STR = {"type": "string"}
SCHEMA = {
    "type": "object", "required": ["lesions", "measures"],
    "properties": {
        "measures": {"type": "array", "maxItems": MAX_LESIONS, "items": {
            "type": "object", "required": ["name", "value", "quote"],
            "properties": {"name": _STR, "value": _STR, "quote": _STR}}},
        "lesions": {"type": "array", "maxItems": MAX_LESIONS, "items": {
        "type": "object",
        "required": ["name", "quote", "location", "count", "size", "echo", "margin", "shape", "calcification",
                     "blood_flow", "grade"],
        "properties": {k: _STR for k in ("name", "quote", "location", "count", "size", "echo", "margin", "shape",
                                          "calcification", "blood_flow", "grade")}}}}}


def build_prompt(exam: dict) -> str:
    return (f"检查名称：{exam.get('title') or '（无）'}\n"
            f"所见：\n{exam.get('findings') or '（无）'}\n"
            f"结论：\n{exam.get('conclusion') or '（无）'}")


def wants_model(exam: dict, terms: Terms) -> bool:
    return has_lesion_words((exam.get("findings") or "") + "\n" + (exam.get("conclusion") or ""), terms)


def _s(v: Any) -> str:
    return " ".join(str(v).split()) if isinstance(v, str) else ""


def from_model(data: Any, exam: dict, terms: Terms, sites: list[Site]) -> list[dict]:
    """模型输出 → 草稿里的病灶（核对过）。阴性描述，以及名称和原句在原文里都找不到的（编出来的）整条丢掉。"""
    raw = data.get("lesions") if isinstance(data, dict) else None
    out = []
    for r in (raw if isinstance(raw, list) else [])[:MAX_LESIONS]:
        if not isinstance(r, dict):
            continue
        les = {k: _s(r.get(k)) for k in ("name", "quote", "size", "grade") + TEXT_FIELDS}
        if not les["name"] and not les["quote"]:
            continue
        if negated(les["name"], les["quote"], terms):
            continue
        out.append(les)
    checked = [verify(les, exam, terms, sites) for les in out]
    kept = [les for les in checked if les.get("name") or les.get("quote")]
    return [dict(les, id=i) for i, les in enumerate(kept, 1)]


def verify(les: dict, exam: dict, terms: Terms, sites: list[Site]) -> dict:
    """核对一个病灶（模型给的，或用户改过的）：原文里找不到的短语去掉并标黄；类型、左右、部位、大小、分级由代码算。
    用户改过的（edited）只解析，不对照原文。"""
    les = dict(les)
    text = (exam.get("findings") or "") + "\n" + (exam.get("conclusion") or "")
    issues = []
    user = bool(les.get("edited"))
    if not user:
        les.pop("dropped", None)
        dropped = []
        for k in ("name", "size") + TEXT_FIELDS:
            if les.get(k) and not in_text(les[k], text):
                dropped.append(f"{FIELD_LABELS[k]}“{les[k]}”")
                les[k] = ""
        if les.get("grade") and not in_text(les["grade"], exam.get("conclusion") or ""):
            if not in_text(les["grade"], text):
                dropped.append(f"分级“{les['grade']}”")
                les["grade"] = ""
        if les.get("quote") and not in_text(les["quote"], text):
            issues.append(_issue("quote_missing", "模型引用的原句在原文里找不到，这一条请对照原文核对"))
            les["quote"] = ""
        if les.get("size") and les.get("quote"):
            nums = re.findall(r"\d+(?:\.\d+)?", les["size"])
            if any(n not in les["quote"] and n not in text for n in nums) or not any(n in les["quote"] for n in nums):
                dropped.append(f"大小“{les['size']}”（数字不在这一句里）")
                les["size"] = ""
        if dropped:
            les["dropped"] = dropped
            issues.append(_issue("field_dropped", "原文里找不到：" + "、".join(dropped) + "，已去掉"))
        # 模型没抄、原句里有的描述词：照原句补上
        for k, words in terms.attrs.items():
            if not les.get(k) and les.get("quote"):
                hit = next((w for w in sorted(words, key=len, reverse=True) if w in les["quote"]), "")
                les[k] = hit
    name = les.get("name") or les.get("quote") or ""
    les["kind"] = les.get("kind") if user and les.get("kind") else lesion_type(name, terms)
    if les["kind"] == OTHER and not user:
        issues.append(_issue("kind_unknown", "看不出是哪类病灶，请核对"))
    les["side"] = les.get("side") if user and "side" in les else find_side(les.get("location", ""), les.get("quote", ""))
    if user and les.get("site"):
        pass
    else:
        les["site"] = find_site([les.get("location", ""), les.get("quote", ""), les.get("name", "")],
                                exam.get("sites") or [], sites, wide=exam.get("modality") in ("CT", "MRI"))
    size = parse_size(les.get("size", ""))
    les["size_mm"] = list(size.dims_mm) if size else []
    les["size_range"] = bool(size and size.is_range)
    les["largest"] = any(w in (les.get("size") or "") for w in terms.largest) or (
        bool(les.get("size")) and any(w + les["size"] in (les.get("quote") or "") for w in terms.largest))
    if les.get("size") and size is None:
        issues.append(_issue("size_unparsed", f"大小“{les['size']}”看不懂，请核对"))
    g = parse_grade(les.get("grade", ""))
    les["grade_system"], les["grade_value"], les["grade_num"] = (g.system, g.value, g.num) if g else ("", "", None)
    if les.get("grade") and g is None:
        issues.append(_issue("grade_unparsed", f"分级“{les['grade']}”看不懂，请核对"))
    les["issues"] = [] if les.get("checked") else issues
    les["status"] = "yellow" if les["issues"] else "ok"
    return les


def _issue(code: str, message: str) -> dict:
    return {"code": code, "level": "yellow", "message": message}


def reverify(exam: dict, terms: Terms, sites: list[Site]) -> dict:
    """所见 / 结论被用户改过以后：模型摘出的病灶按新的原文重新核对。"""
    exam = dict(exam)
    exam["lesions"] = [verify(les, exam, terms, sites) for les in exam.get("lesions") or []]
    return exam


def summary(les: dict, site_names: dict[str, str]) -> str:
    """一行文字：甲状腺 右 右侧叶 结节 4×4×3 mm（较大者）· TI-RADS 3类"""
    parts = [site_names.get(les.get("site") or "", ""), les.get("side") or "", les.get("location") or "",
             les.get("name") or les.get("kind") or ""]
    head = " ".join(p for p in dict.fromkeys(parts) if p)
    size = fmt_size(les.get("size_mm") or []) or (les.get("size") or "")
    if size:
        head += " " + size + ("（较大者）" if les.get("largest") else "")
    if les.get("grade_system"):
        head += f" · {les['grade_system']} {les['grade_value']}类"
    elif les.get("grade"):
        head += " · " + les["grade"]
    return head


# —— 核对页修改 ——
EDIT_FIELDS = ("site", "kind", "side", "name", "location", "count", "size", "echo", "margin", "shape",
               "calcification", "blood_flow", "grade")
MAX_FIELD = 200


def edit_errors(form: dict[str, str], kinds: list[str], site_codes: list[str]) -> dict[str, str]:
    errors = {}
    if not (form.get("name") or "").strip() and not (form.get("kind") or "").strip():
        errors["name"] = "请填写病灶名称"
    if form.get("kind") and form["kind"] not in kinds + [OTHER]:
        errors["kind"] = "请从列表里选择类型"
    if form.get("site") and form["site"] not in site_codes:
        errors["site"] = "请从列表里选择部位"
    if form.get("side") and form["side"] not in SIDES:
        errors["side"] = "请选择左、右或双侧"
    if (form.get("size") or "").strip() and parse_size(form["size"]) is None:
        errors["size"] = "大小写法看不懂，例如 4x4x3mm、1.2×0.8cm、约8mm"
    if (form.get("grade") or "").strip() and parse_grade(form["grade"]) is None:
        errors["grade"] = "分级写法看不懂，例如 TI-RADS 3类、BI-RADS 4a类"
    for k in EDIT_FIELDS:
        if len(form.get(k) or "") > MAX_FIELD:
            errors[k] = f"最多 {MAX_FIELD} 个字"
    return errors


def apply_edit(les: Optional[dict], form: dict[str, str], new_id: int, exam: dict, terms: Terms,
               sites: list[Site]) -> dict:
    """用户的修改直接采用（不对照原文），改过的算核对过。第一次修改前的内容存进 original。"""
    base = dict(les or {"id": new_id, "added": True, "quote": ""})
    if les and "original" not in base and not base.get("added"):
        base["original"] = {k: les.get(k) for k in EDIT_FIELDS}
    for k in EDIT_FIELDS:
        base[k] = " ".join((form.get(k) or "").split())
    if not base["kind"]:
        base["kind"] = lesion_type(base["name"], terms)
    base.update(edited=True, checked=True)
    base.pop("dropped", None)
    return verify(base, exam, terms, sites)
