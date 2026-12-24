"""影像检查报告（B 超 / CT / X 线 / MRI / 心电图等）第 1 步：找出每个检查，保存原文。纯函数，不依赖数据库。

一张影像报告的文字分几段：检查名称（“甲状腺及颈部淋巴结彩超”或“检查部位：…”）、所见（影像所见 / 超声所见 /
检查所见）、结论（诊断意见 / 超声提示 / 检查结论），最后是审核时间、医生签名。按分段标题用正则切开，
不用模型；所见和结论逐字保存（只把折行接起来），用户在核对页对照原图核对、可以改。
结构化的病灶（结节大小、分级等）是第 2 步。

体检 PDF 里一个检查可能跨页（CT 的所见从第 5 页接到第 6 页），所以整份报告的页按顺序一起切；
每页顶上和底下重复出现的页眉页脚（医院名、姓名、页码）先去掉，否则会混进正文。
"""
from __future__ import annotations

import csv
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable, Optional

from app.services.ocr_layout import chain_rows, estimate_slope, to_boxes

SITES_FILE = "imaging_sites.csv"

# 分段标题（行首；后面可以直接接正文：“影像所见： 肝脏大小…”）
# 前面可以有几个字（“心电图检查所见：”）；不带冒号时这一行只能是标题本身（“超声所见”）
FINDINGS_HEAD = re.compile(r"^\s*(?:[\u4e00-\u9fff]{1,6}?)?(影像所见|超声所见|检查所见|超声描述|检查描述|影像表现|影像描述|镜下所见)"
                           r"\s*(?:[:：]\s*(.*)|$)")
CONCLUSION_HEAD = re.compile(
    r"^\s*(诊断意见|超声提示|检查结论|影像诊断|超声诊断|诊断结论|检查提示|影像结论|超声结论|印象|结论|提示|意见)"
    r"\s*(?:[:：]\s*(.*)|$)")
# 这些开头的行表示一个检查结束（签名、审核时间、免责声明、医院地址）
END_LINE = re.compile(r"^\s*(审核时间|报告时间|报告日期|审核日期|报告医生|诊断医生|记录员|检查者|检查医生|检查医师|"
                      r"审核医生|审核医师|审核者|会诊医生|操作医生|本检查只|本报告仅|医院地址|联系电话|签名)")
# 检查名称：“检查部位：…”“检查项目：…”，或含检查方式的短行（标题）
TITLE_LABEL = re.compile(r"^\s*(检查部位|检查项目|检查名称|申请项目|检查类别)\s*[:：]\s*(.+)$")
EXAM_WORDS = re.compile(r"彩超|超声|B超|多普勒|CT|MRI|MR|磁共振|核磁|X线|X光|DR|正侧位|正位|胸片|平片|钼靶|骨密度|"
                        r"心电图|造影|平扫|增强")
DATE = re.compile(r"(20\d\d)\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})")
DATE_LABELS = ("检查时间", "检查日期", "报告时间", "报告日期", "审核时间", "审核日期")  # 越靠前越优先
EDGE_BAND = 0.08          # 页面顶上 / 底下 8% 里重复出现的行 = 页眉页脚
MAX_TITLE_LEN = 60

# 检查方式：按检查名称（再按报告单标题）里的词判断，先匹配的优先
MODALITIES = (
    ("骨密度", ("骨密度",)),
    ("心电图", ("心电图",)),
    ("钼靶", ("钼靶",)),
    ("超声", ("彩超", "超声", "B超", "多普勒", "心动图")),
    ("MRI", ("MRI", "磁共振", "核磁", "MR")),
    ("CT", ("CT",)),
    ("X线", ("X线", "X光", "DR", "正侧位", "正位", "胸片", "平片")),
)
OTHER_MODALITY = "其他"


# —— 部位关键词表（data/imaging_sites.csv，可以在 Excel 里改）——
@dataclass(frozen=True)
class Site:
    code: str
    name: str
    sort_order: int
    title_keywords: tuple[str, ...]
    text_keywords: tuple[str, ...]


def load_sites(data_dir: Path) -> list[Site]:
    with open(data_dir / SITES_FILE, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    split = lambda s: tuple(k.strip() for k in (s or "").split("|") if k.strip())  # noqa: E731
    sites = [Site(r["code"].strip(), r["name_cn"].strip(), int(r["sort_order"] or 0), split(r["title_keywords"]),
                  split(r["text_keywords"])) for r in rows if (r.get("code") or "").strip()]
    return sorted(sites, key=lambda s: (s.sort_order, s.code))


def validate_sites(sites: list[Site]) -> list[str]:
    errors = []
    codes = [s.code for s in sites]
    for c in sorted({c for c in codes if codes.count(c) > 1}):
        errors.append(f"部位编码重复：{c}")
    for s in sites:
        if not re.fullmatch(r"[A-Z][A-Z0-9_]*", s.code):
            errors.append(f"部位编码只能用大写字母、数字、下划线：{s.code}")
        if not s.name:
            errors.append(f"{s.code} 没有中文名")
        if not s.title_keywords:
            errors.append(f"{s.code} 没有检查名称关键词")
    return errors


def _no_brackets(s: str) -> str:
    """去掉括号里的内容：“（CC280）”“（腰椎L1-L4）+(左/右髋关节)”不算检查部位。"""
    return re.sub(r"[（(][^（()）]*[)）]", "", s)


def find_sites(title: str, text: str, sites: list[Site]) -> list[str]:
    """检查名称里的部位；名称里没有就看结论和所见。"""
    t = _no_brackets(title or "")
    hits = [s.code for s in sites if any(k in t for k in s.title_keywords)]
    if hits or not text:
        return hits
    return [s.code for s in sites if any(k in text for k in s.text_keywords)]


def find_modality(*texts: str) -> str:
    for t in texts:
        t = _no_brackets(t or "")
        for name, words in MODALITIES:
            for w in words:
                if w.isascii():
                    if re.search(rf"(?<![A-Za-z]){re.escape(w)}(?![A-Za-z])", t):
                        return name
                elif w in t:
                    return name
    return OTHER_MODALITY


# —— 阅读顺序的行 ——
@dataclass(frozen=True)
class Line:
    image_id: int
    line_ids: tuple[int, ...]
    text: str
    top: float      # 0–1，在页面里的相对位置（判断页眉页脚）
    bottom: float
    right: float = 1.0  # 行的右端 / 这页文字最靠右的位置：明显没写到头的行是一段的结尾（接折行用）


def _join_cells(cells: list[str]) -> str:
    """同一行的几段：汉字、标点两边直接连；英文、数字之间留一个空格。"""
    out = ""
    for c in cells:
        c = c.strip()
        if not c:
            continue
        if out and out[-1].isascii() and out[-1].isalnum() and c[0].isascii() and c[0].isalnum():
            out += " "
        out += c
    return out


def page_lines(image_id: int, lines: Iterable[dict[str, Any]], height: Optional[float]) -> list[Line]:
    """一页的文字按阅读顺序排成行（不分栏：影像报告是整段文字，分栏会把句子拆散）。"""
    boxes = to_boxes(lines)
    if not boxes:
        return []
    rows = chain_rows(boxes)
    slope = estimate_slope(rows)
    rows = chain_rows(boxes, slope)
    x_ref = min(b.x1 for b in boxes)
    rows.sort(key=lambda r: sum(b.cy - slope * (b.cx - x_ref) for b in r) / len(r))
    h = float(height or max(b.y2 for b in boxes) or 1.0)
    w = max(b.x2 for b in boxes) or 1.0
    return [Line(image_id, tuple(b.line_id for b in r), _join_cells([b.text for b in r]),
                 min(b.y1 for b in r) / h, max(b.y2 for b in r) / h, max(b.x2 for b in r) / w) for r in rows]


def _edge_key(text: str) -> str:
    """页眉页脚比较用：去掉数字（页码“第5-25页”每页不同）和空白。"""
    return re.sub(r"[\d\s]", "", text)


def drop_page_edges(pages: list[list[Line]]) -> list[list[Line]]:
    """去掉页眉页脚：在页面顶上或底下 8% 里、并且在至少两页同样位置出现的行。只有一页时不动。"""
    if len(pages) < 2:
        return pages
    seen: dict[tuple[str, str], int] = {}
    for lines in pages:
        for k in {(_edge_key(ln.text), _band(ln)) for ln in lines if _band(ln)}:
            seen[k] = seen.get(k, 0) + 1
    return [[ln for ln in lines if not (_band(ln) and seen.get((_edge_key(ln.text), _band(ln)), 0) >= 2)]
            for lines in pages]


def _band(ln: Line) -> str:
    if ln.bottom <= EDGE_BAND:
        return "top"
    if ln.top >= 1 - EDGE_BAND:
        return "bottom"
    return ""


# —— 切成检查 ——
@dataclass
class _Block:
    title: str = ""
    title_label: bool = False                     # 来自“检查部位：…”（比普通标题行可靠）
    doc_title: str = ""                           # 报告单标题（“彩色多普勒超声报告单”），判断检查方式用
    findings: list[tuple[str, float]] = field(default_factory=list)    # （文字，行右端）
    conclusion: list[tuple[str, float]] = field(default_factory=list)
    lines: list[Line] = field(default_factory=list)
    dates: dict[str, str] = field(default_factory=dict)   # 标签 → ISO 日期


def _date_of(text: str) -> Optional[str]:
    m = DATE.search(text)
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
    except ValueError:
        return None


def _note_date(dates: dict[str, str], text: str) -> None:
    for label in DATE_LABELS:
        i = text.find(label)
        if i >= 0 and label not in dates:
            d = _date_of(text[i:])
            if d:
                dates[label] = d


def _title_of(text: str) -> Optional[tuple[str, bool]]:
    m = TITLE_LABEL.match(text)
    if m:
        return m.group(2).strip(), True
    t = text.strip()
    if (len(t) <= MAX_TITLE_LEN and EXAM_WORDS.search(t) and len(re.findall(r"[一-鿿]", t)) >= 2
            and not t.endswith(("：", ":")) and "报告单" not in t and "建议" not in t and "。" not in t):
        return t, False
    return None


_BREAK_AFTER = tuple("。；;！？!?：:")
_ITEM_START = re.compile(r"^\s*([一二三四五六七八九十]+[、.．]|\d+[、.．](?!\d)|[（(]\d+[)）]|[①-⑩]|注\s*[:：])")
SHORT_LINE = 0.1  # 比这段最长的行短这么多（占页宽）= 这一行没写到头，是一句的结尾


def join_text(lines: list, full: Optional[float] = None) -> str:
    """把折行接回去：上一行以句号等结束、上一行明显没写到头（“…TI-RADS 3类”），或下一行是编号（一、 1. （1） 注：）
    时换行，否则直接连上（“检” + “查。”）。lines：文字，或（文字，行右端）。"""
    pairs = [ln if isinstance(ln, tuple) else (ln, 1.0) for ln in lines]
    full = full if full is not None else max((r for _, r in pairs), default=1.0)
    out, short = "", False
    for t, right in pairs:
        t = t.strip()
        if not t:
            continue
        if not out:
            out = t
        elif out.endswith(_BREAK_AFTER) or short or _ITEM_START.match(t):
            out += "\n" + t
        else:
            out += (" " if out[-1].isascii() and out[-1].isalnum() and t[0].isascii() and t[0].isalnum() else "") + t
        short = right < full - SHORT_LINE
    return out


def split_exams(pages: list[list[Line]]) -> list[_Block]:
    """按分段标题把整份报告（各页按顺序）切成一个个检查。没有“所见”标题的页不产生检查。"""
    blocks: list[_Block] = []
    cur: Optional[_Block] = None
    mode = None                 # "find" / "conc" / None（两个检查之间）
    pending_title: Optional[tuple[str, bool]] = None
    pending_dates: dict[str, str] = {}
    doc_title = ""
    for ln in (ln for lines in pages for ln in lines):
        t = ln.text.strip()
        if not t:
            continue
        if "报告单" in t and not doc_title and len(t) <= 30:
            doc_title = t
        mf, mc = FINDINGS_HEAD.match(t), CONCLUSION_HEAD.match(t)
        if mf:
            cur = _Block(*(pending_title or ("", False)), doc_title=doc_title, dates=dict(pending_dates))
            blocks.append(cur)
            pending_title, pending_dates, mode = None, {}, "find"
            cur.lines.append(ln)
            if (mf.group(2) or "").strip():
                cur.findings.append((mf.group(2), ln.right))
            continue
        if mc and cur is not None and mode in ("find", "conc"):
            mode = "conc"
            cur.lines.append(ln)
            if (mc.group(2) or "").strip():
                cur.conclusion.append((mc.group(2), ln.right))
            continue
        if END_LINE.match(t):
            if cur is not None and mode is not None:
                _note_date(cur.dates, t)
                cur.lines.append(ln)
                mode = None
            else:
                _note_date(pending_dates, t)
            continue
        if mode == "find":
            cur.findings.append((t, ln.right))
            cur.lines.append(ln)
        elif mode == "conc":
            cur.conclusion.append((t, ln.right))
            cur.lines.append(ln)
        else:  # 两个检查之间：检查名称、检查时间
            _note_date(pending_dates, t)
            title = _title_of(t)
            if title and not (pending_title and pending_title[1] and not title[1]):
                pending_title = title
    return blocks


def exam_date(dates: dict[str, str]) -> tuple[Optional[str], str]:
    """（ISO 日期，标签）：检查时间优先，然后报告时间、审核时间。"""
    for label in DATE_LABELS:
        if dates.get(label):
            return dates[label], label
    return None, ""


def build_exams(pages: list[tuple[int, list[dict], Optional[float]]], sites: list[Site]) -> list[dict]:
    """pages = [(image_id, ocr_json, 页面高度)]，按页序。返回草稿里的影像检查（draft["imaging"]）。"""
    lines = drop_page_edges([page_lines(i, ocr or [], h) for i, ocr, h in pages])
    exams = []
    for n, b in enumerate(split_exams(lines), 1):
        full = max((r for _, r in b.findings + b.conclusion), default=1.0)  # 这个检查最长的行
        findings, conclusion = join_text(b.findings, full), join_text(b.conclusion, full)
        day, label = exam_date(b.dates)
        image_ids = list(dict.fromkeys(ln.image_id for ln in b.lines))
        exam = {
            "id": n, "image_id": image_ids[0] if image_ids else None, "image_ids": image_ids,
            "title": b.title, "doc_title": b.doc_title, "exam_date": day, "date_label": label,
            "findings": findings, "conclusion": conclusion,
            "line_ids": [i for ln in b.lines for i in ln.line_ids],
            "key": b.lines[0].line_ids[0] if b.lines and b.lines[0].line_ids else n,
        }
        exams.append(refresh(exam, sites))
    return exams


def refresh(exam: dict, sites: list[Site]) -> dict:
    """按当前文字重新算检查方式、部位和提示（识别后、用户修改后都调用）。"""
    exam = dict(exam)
    exam["modality"] = find_modality(exam.get("title", ""), exam.get("doc_title", ""))
    exam["sites"] = find_sites(exam.get("title", ""), exam.get("conclusion", "") + exam.get("findings", ""), sites)
    issues = []
    if not exam.get("findings") and not exam.get("conclusion"):
        issues.append(_issue("empty", "没有读到所见和结论的文字（内容可能在图片里），请对照原图填写，或删除这一项"))
    elif not exam.get("conclusion"):
        issues.append(_issue("no_conclusion", "没有找到结论 / 提示，请对照原图核对"))
    if not exam.get("title"):
        issues.append(_issue("no_title", "没有找到检查名称，请对照原图填写"))
    if not exam.get("exam_date"):
        issues.append(_issue("no_date", "没有找到这项检查的日期，确认时按采样日期记录"))
    if exam.get("lesion_error"):
        issues.append(_issue("lesion_error", "病灶没有自动摘出（本地模型出错），请对照原文核对，需要时点“添加病灶”"))
    exam["issues"] = [] if exam.get("checked") else issues
    exam["status"] = "yellow" if exam["issues"] else "ok"
    return exam


def _issue(code: str, message: str) -> dict:
    return {"code": code, "level": "yellow", "message": message}


# —— 重新识别时保留用户的修改 ——
def merge(old: list[dict], new: list[dict], redone: set[int]) -> list[dict]:
    """只重做了部分页（redone = 这些页的 image_id）时：其他页上用户改过、删过、加的检查保留原样。
    整份重新识别时 old 为空。编号按 key（检查第一行的 line_id）对应，保持不变。"""
    keep = {e["key"]: e for e in old if (e.get("edited") or e.get("removed"))
            and not set(e.get("image_ids") or []) & redone}
    added = [e for e in old if e.get("added")]
    old_ids = {e["key"]: e["id"] for e in old}
    old_by_key = {e["key"]: e for e in old}
    taken = set(old_ids.values())
    out, used = [], set()
    next_id = max([e["id"] for e in old + new] + [0]) + 1
    for e in new:
        if e["key"] in keep:
            out.append(keep[e["key"]])
        else:
            e = dict(e)
            if e["key"] in old_ids and old_ids[e["key"]] not in used:
                e["id"] = old_ids[e["key"]]
            elif e["id"] in taken or e["id"] in used:  # 编号被别的检查占用 → 换一个新的
                e["id"], next_id = next_id, next_id + 1
            prev = old_by_key.get(e["key"])
            if prev and "lesions" in prev and "measures" in prev and not prev.get("lesion_error") and                     (prev.get("findings"), prev.get("conclusion")) == (e.get("findings"), e.get("conclusion")):
                e["lesions"] = prev["lesions"]  # 文字没变：摘过的病灶、测量值留着，不用再问模型（上次出错的再问一次）
                e["measures"] = prev["measures"]
            out.append(e)
        used.add(out[-1]["id"])
    return out + [e for e in added if e["id"] not in used]


# —— 核对页修改 ——
MAX_TITLE = 100
MAX_TEXT = 4000


def parse_date(raw: str) -> Optional[str]:
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        return datetime.strptime(raw[:10], "%Y-%m-%d").date().isoformat()
    except ValueError:
        return _date_of(raw)


def edit_errors(title: str, day: str, findings: str, conclusion: str, today: date) -> dict[str, str]:
    errors = {}
    if not findings.strip() and not conclusion.strip():
        errors["conclusion"] = "所见和结论至少填一项"
    if len(title) > MAX_TITLE:
        errors["title"] = f"检查名称最多 {MAX_TITLE} 个字"
    if len(findings) > MAX_TEXT or len(conclusion) > MAX_TEXT:
        errors["conclusion"] = f"每段最多 {MAX_TEXT} 个字"
    if day.strip():
        d = parse_date(day)
        if d is None:
            errors["exam_date"] = "日期格式不对"
        elif date.fromisoformat(d) > today:
            errors["exam_date"] = "检查日期不能晚于今天"
    return errors


def _clean(text: str) -> str:
    """去掉每行首尾空白和空行（原文的换行保留）。"""
    return "\n".join(t.strip() for t in (text or "").replace("\r", "").split("\n") if t.strip())


def apply_edit(exam: dict, title: str, day: str, findings: str, conclusion: str, sites: list[Site]) -> dict:
    """用户修改：第一次修改前的内容存进 original，以后可以对照。改过的就算核对过（不再标黄）。"""
    new = dict(exam)
    if "original" not in new and not new.get("added"):
        new["original"] = {k: exam.get(k) for k in ("title", "exam_date", "findings", "conclusion")}
    new.update(title=" ".join(title.split()), exam_date=parse_date(day), findings=_clean(findings),
               conclusion=_clean(conclusion), edited=True, checked=True)
    if new["exam_date"] != exam.get("exam_date"):
        new["date_label"] = "你填写的" if new["exam_date"] else ""
    return refresh(new, sites)


def new_exam(exams: list[dict]) -> dict:
    n = max([e["id"] for e in exams] + [0]) + 1
    return {"id": n, "key": f"added-{n}", "image_id": None, "image_ids": [], "title": "", "doc_title": "",
            "exam_date": None, "date_label": "", "findings": "", "conclusion": "", "line_ids": [], "added": True}


def visible(exams: Optional[list[dict]]) -> list[dict]:
    return [e for e in exams or [] if not e.get("removed")]


def find(exams: list[dict], exam_id: int) -> Optional[int]:
    return next((i for i, e in enumerate(exams) if e["id"] == exam_id), None)


# —— 入库去重 ——
def _norm(s: str) -> str:
    return re.sub(r"[\s，。,.;；:：、（）()]", "", s or "")


def same_key(day: str, title: str, findings: str, conclusion: str) -> tuple[str, str, str]:
    """同一位成员、同一天、同样的检查名称和结论（或没有结论时同样的所见）= 同一次检查，不重复保存。"""
    return day[:10], _norm(title), _norm(conclusion) or _norm(findings)
