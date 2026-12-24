"""标准项目字典：读取 CSV、校验、建立别名索引。纯 Python，不依赖数据库。

CSV 文件（UTF-8 带 BOM，Excel 可直接打开编辑）：
- data/categories.csv       分类
- data/item_dictionary.csv  标准项目与别名
- data/item_explanations.csv 指标解释
- data/unit_conversion.csv  单位换算
"""
import csv
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from app.enums import ResultType
from app.services.text_norm import normalize_alias
from app.services.units import Conversion, is_canonical, normalize_unit

# 在不同医院代表不同项目的缩写，不作为别名（只靠中文名匹配）
# PCT：血小板压积 / 降钙素原
AMBIGUOUS_ALIASES = {"pct"}

VALID_CONTEXTS = {"", "urine", "stool"}


@dataclass
class ItemRow:
    code: str
    name_cn: str
    abbr: str
    std_unit: str
    result_type: str
    categories: list[str]
    context: str
    aliases: list[str]
    sort_order: int
    high_is_normal: bool = False
    description: str = ""
    high_meaning: str = ""
    low_meaning: str = ""

    def all_aliases(self) -> list[str]:
        """中文名 + 缩写 + 别名，按归一化结果去重，跳过歧义缩写。"""
        seen: set[str] = set()
        out: list[str] = []
        for a in [self.name_cn, self.abbr, *self.aliases]:
            n = normalize_alias(a) if a else ""
            if not n or n in seen or n in AMBIGUOUS_ALIASES:
                continue
            seen.add(n)
            out.append(a)
        return out


@dataclass
class Dictionary:
    categories: dict[str, str] = field(default_factory=dict)  # code -> name_cn
    items: list[ItemRow] = field(default_factory=list)
    conversions: list[Conversion] = field(default_factory=list)


def _read(path: Path) -> list[dict[str, str]]:
    # utf-8-sig：兼容 Excel 保存时加的 BOM
    with path.open(encoding="utf-8-sig", newline="") as f:
        return [{k: (v or "").strip() for k, v in row.items()} for row in csv.DictReader(f)]


def load_dictionary(data_dir: Path) -> Dictionary:
    d = Dictionary()
    for r in _read(data_dir / "categories.csv"):
        d.categories[r["code"]] = r["name_cn"]

    explanations = {r["code"]: r for r in _read(data_dir / "item_explanations.csv")}
    for r in _read(data_dir / "item_dictionary.csv"):
        ex = explanations.get(r["code"], {})
        d.items.append(ItemRow(
            code=r["code"],
            name_cn=r["name_cn"],
            abbr=r["abbr"],
            std_unit=r["std_unit"],
            result_type=r["result_type"],
            categories=[c for c in r["categories"].split("|") if c],
            context=r["context"],
            aliases=[a.strip() for a in r["aliases"].split("|") if a.strip()],
            sort_order=int(r["sort_order"] or 0),
            high_is_normal=r.get("high_is_normal", "0") in {"1", "true", "True"},
            description=ex.get("description", ""),
            high_meaning=ex.get("high_meaning", ""),
            low_meaning=ex.get("low_meaning", ""),
        ))

    for r in _read(data_dir / "unit_conversion.csv"):
        d.conversions.append(Conversion(
            item_code=r["item_code"],
            from_unit=r["from_unit"],
            to_unit=r["to_unit"],
            factor=float(r["factor"]),
            offset=float(r["offset"] or 0),
        ))
    return d


def validate(d: Dictionary, data_dir: Optional[Path] = None) -> list[str]:
    """返回错误列表；空列表表示通过。"""
    errors: list[str] = []
    codes: set[str] = set()
    alias_owner: dict[tuple[str, str], str] = {}
    valid_types = {t.value for t in ResultType}

    for it in d.items:
        if it.code in codes:
            errors.append(f"重复的项目编码：{it.code}")
        codes.add(it.code)
        if it.result_type not in valid_types:
            errors.append(f"{it.code}：未知结果类型 {it.result_type}")
        if it.context not in VALID_CONTEXTS:
            errors.append(f"{it.code}：未知 context {it.context}")
        if not it.categories:
            errors.append(f"{it.code}：没有分类")
        for c in it.categories:
            if c not in d.categories:
                errors.append(f"{it.code}：未知分类 {c}")
        if not is_canonical(it.std_unit):
            errors.append(f"{it.code}：标准单位 {it.std_unit!r} 不是规范写法，应为 {normalize_unit(it.std_unit)!r}")
        if not it.description:
            errors.append(f"{it.code}：缺少指标说明")
        if not it.high_meaning or not it.low_meaning:
            errors.append(f"{it.code}：缺少偏高或偏低说明")
        for a in it.all_aliases():
            key = (normalize_alias(a), it.context)
            other = alias_owner.get(key)
            if other and other != it.code:
                errors.append(f"别名冲突：{a!r}（context={it.context or '通用'}）同时属于 {other} 和 {it.code}")
            alias_owner[key] = it.code

    if data_dir is not None:
        ex_codes = {r["code"] for r in _read(data_dir / "item_explanations.csv")}
        for c in sorted(ex_codes - codes):
            errors.append(f"指标解释中的 {c} 不在字典里")

    std_units = {it.code: it.std_unit for it in d.items}
    for c in d.conversions:
        for u in (c.from_unit, c.to_unit):
            if not is_canonical(u):
                errors.append(f"换算表单位 {u!r} 不是规范写法，应为 {normalize_unit(u)!r}")
        if c.item_code:
            if c.item_code not in codes:
                errors.append(f"换算表中的 {c.item_code} 不在字典里")
            elif c.to_unit != std_units[c.item_code]:
                errors.append(f"换算表 {c.item_code}：目标单位 {c.to_unit} 与标准单位 {std_units[c.item_code]} 不一致")
    return errors


def build_alias_index(items: list[ItemRow]) -> dict[tuple[str, str], str]:
    """(归一化别名, context) → 项目编码"""
    index: dict[tuple[str, str], str] = {}
    for it in items:
        for a in it.all_aliases():
            index[(normalize_alias(a), it.context)] = it.code
    return index


def lookup(index: dict[tuple[str, str], str], raw_name: str,
           raw_code: Optional[str] = None, context: str = "") -> Optional[str]:
    """按 中文名(当前context) → 中文名(通用) → 缩写(当前context) → 缩写(通用) 的顺序查找。"""
    candidates = [raw_name, raw_code] if raw_code else [raw_name]
    for text in candidates:
        n = normalize_alias(text)
        if not n:
            continue
        for ctx in ([context, ""] if context else [""]):
            code = index.get((n, ctx))
            if code:
                return code
    return None
