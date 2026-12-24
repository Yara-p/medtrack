"""核对页：同一份检查单里重复的项目（纯函数，不依赖数据库）。

两行最后会存成同一个指标就算重复（同一种标本里）：
- 对上了同一个指标（字典或自建；用了“新单位”的按原来的字典指标算）；
- AI 给的中文名（新指标）和另一行已对上的指标名相同，或两行的 AI 译名 / 新建名称相同。
只标黄提示（issue code "duplicate"），不改数值、不拦确认；每次核对都重新计算。
入库时 store.find_duplicates 仍按值去重（相同只存一条，不同让用户选）。
"""
from __future__ import annotations

from typing import Any, Optional

from app.services.text_norm import normalize_alias

DUPLICATE_CODE = "duplicate"
_CONTEXT = {"urine": "urine", "stool": "stool"}


def _context(it: dict[str, Any]) -> str:
    return _CONTEXT.get(it.get("sample_type") or "", "")


def shown_name(it: dict[str, Any]) -> str:
    """核对页上这一行显示的指标名（标准名 / 新单位的原指标名 / 新建名称 / AI 译名）。"""
    if it.get("base_code") and it.get("base_name"):
        return it["base_name"]
    if it.get("item_code") and it.get("item_name"):
        return it["item_name"]
    if (it.get("new_item") or {}).get("name"):
        return it["new_item"]["name"]
    if it.get("match_source") == "llm_new":
        return ((it.get("llm_match") or {}).get("name_cn") or "").strip()
    return ""


def _keys(it: dict[str, Any]) -> set[str]:
    ctx = _context(it)
    keys = set()
    code = it.get("base_code") or it.get("user_item_code") or it.get("item_code")
    if code:
        keys.add(f"code:{code}|{ctx}")
    name = normalize_alias(shown_name(it))
    if name:
        keys.add(f"name:{name}|{ctx}")
    return keys


def _label(it: dict[str, Any]) -> str:
    raw = (it.get("raw_name") or "").strip()
    val = (it.get("raw_value") or "").strip()
    return f"{raw} {val}".strip()


def find_groups(items: list[dict[str, Any]]) -> list[list[int]]:
    """重复的行（下标）分组：共用任一键（同一指标编码或同一显示名）的行连成一组，只返回 ≥ 2 行的组。"""
    parent = list(range(len(items)))

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    first: dict[str, int] = {}
    for i, it in enumerate(items):
        for k in _keys(it):
            if k in first:
                parent[root(i)] = root(first[k])
            else:
                first[k] = i
    groups: dict[int, list[int]] = {}
    for i in range(len(items)):
        groups.setdefault(root(i), []).append(i)
    return [g for g in groups.values() if len(g) >= 2]


def check_duplicates(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """返回新列表：先去掉旧的重复提示，再给每组重复的行加黄色提示，写明另外几行。"""
    out = [{**it, "issues": [i for i in it.get("issues") or [] if i.get("code") != DUPLICATE_CODE]} for it in items]
    for g in find_groups(out):
        name: Optional[str] = next((shown_name(out[i]) for i in g if shown_name(out[i])), "")
        for i in g:
            others = "、".join(f"“{_label(out[j])}”" for j in g if j != i)
            msg = f"这份检查单里还有{others}也对应「{name}」，请核对是否重复（重复的可以删掉一行）"
            out[i]["issues"].append({"code": DUPLICATE_CODE, "level": "yellow", "message": msg})
    return out
