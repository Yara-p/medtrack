"""指标说明页的“如何改善”和“关联指标”：data/item_guidance.csv（UTF-8 BOM，可用 Excel 编辑），由页面直接读取，不进数据库。

列：code, improve, related
- improve：每行一条建议，以【标签】开头，如“【饮食】偏高时：少吃动物内脏…”；页面按顺序编号，标签决定图标。
- related：每行一个“编码：怎么一起看”。
"""
import csv
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

FILE = "item_guidance.csv"

# 标签 → 图标（templates/_guide_icons.html 里的 symbol id）
TAGS = {"饮食": "diet", "运动": "exercise", "体重": "weight", "睡眠": "sleep", "限酒戒烟": "nosmoke",
        "生活": "life", "用药": "pill", "就医": "doctor", "复查": "recheck"}
_STEP_RE = re.compile(r"^【([^】]+)】\s*(.+)$")
_REL_RE = re.compile(r"^([A-Za-z0-9_]+)\s*[：:]\s*(.+)$")


@dataclass(frozen=True)
class Step:
    tag: str
    icon: str
    text: str


@dataclass(frozen=True)
class Related:
    code: str
    note: str


@dataclass
class Guidance:
    steps: list[Step] = field(default_factory=list)
    related: list[Related] = field(default_factory=list)


def _lines(cell: str) -> list[str]:
    return [ln.strip() for ln in (cell or "").replace("\r", "\n").split("\n") if ln.strip()]


def parse_steps(cell: str) -> list[Step]:
    out = []
    for ln in _lines(cell):
        m = _STEP_RE.match(ln)
        tag, text = (m.group(1), m.group(2).strip()) if m else ("", ln)
        out.append(Step(tag, TAGS.get(tag, "life"), text))
    return out


def parse_related(cell: str) -> list[Related]:
    out = []
    for ln in _lines(cell):
        m = _REL_RE.match(ln)
        if m:
            out.append(Related(m.group(1), m.group(2).strip()))
    return out


def load_guidance(data_dir: Path) -> dict[str, Guidance]:
    path = Path(data_dir) / FILE
    if not path.exists():
        return {}
    with open(path, encoding="utf-8-sig", newline="") as f:
        return {r["code"].strip(): Guidance(parse_steps(r.get("improve", "")), parse_related(r.get("related", "")))
                for r in csv.DictReader(f) if (r.get("code") or "").strip()}


@lru_cache(maxsize=1)
def _cached(data_dir: str, mtime: float) -> dict[str, Guidance]:
    return load_guidance(Path(data_dir))


def get(data_dir: Path, code: str) -> Guidance | None:
    """页面用：按文件修改时间缓存（改了 CSV 不用重启）。"""
    path = Path(data_dir) / FILE
    mtime = path.stat().st_mtime if path.exists() else 0.0
    return _cached(str(data_dir), mtime).get(code)


def validate(guidance: dict[str, Guidance], codes: set[str], data_dir: Path) -> list[str]:
    """检查 CSV：每个字典项目都有一行、标签都认识、关联的编码存在且不是自己。返回问题列表。"""
    problems = [f"缺少项目 {c}" for c in sorted(codes - set(guidance))]
    problems += [f"字典里没有 {c}" for c in sorted(set(guidance) - codes)]
    with open(Path(data_dir) / FILE, encoding="utf-8-sig", newline="") as f:
        raw = {r["code"].strip(): r for r in csv.DictReader(f)}
    for code, g in guidance.items():
        if not g.steps:
            problems.append(f"{code} 没有改善建议")
        for ln in _lines(raw[code].get("improve", "")):
            m = _STEP_RE.match(ln)
            if not m or m.group(1) not in TAGS:
                problems.append(f"{code} 建议缺少已知标签：{ln[:20]}")
        rel_lines = _lines(raw[code].get("related", ""))
        if len(rel_lines) != len(g.related):
            problems.append(f"{code} 关联指标格式不对")
        for r in g.related:
            if r.code not in codes or r.code == code:
                problems.append(f"{code} 关联了不存在或自身的编码 {r.code}")
    return problems
