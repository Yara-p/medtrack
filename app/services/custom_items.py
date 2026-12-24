"""本账户在核对页新建的单位（自建项目）：显示和删除用的纯函数（不碰数据库）。"""
from typing import Any, Optional


def delete_message(name: str, unit: Optional[str], n_results: int, n_reports: int) -> str:
    """删除前的确认文字：删单位会连同参考范围（以及用到它的结果）一起删掉。"""
    what = f"单位“{unit}”" if unit else f"项目“{name}”"
    msg = f"删除{what}会同时删除对应的参考范围"
    if n_results:
        msg += f"，以及用到它的 {n_results} 条化验结果（来自 {n_reports} 份检查单）"
    return msg + "。删除后不能恢复，确定删除吗？"


def forget_item(draft: Optional[dict[str, Any]], code: str, base_code: Optional[str] = None,
                base_name: Optional[str] = None) -> bool:
    """草稿里指向已删除项目的条目改回原来的字典项目 base_code（没有就是“未匹配”，下次核对时重新匹配或由用户选择）。
    就地修改，返回是否改动。"""
    changed = False
    for it in (draft or {}).get("items", []):
        if code in (it.get("item_code"), it.get("user_item_code")):
            chosen = it.get("user_item_code") == code
            for k in ("item_code", "item_name", "user_item_code"):
                it.pop(k, None)
            if base_code:
                it["item_code"], it["item_name"] = base_code, base_name
                if chosen:
                    it["user_item_code"] = base_code
            changed = True
    return changed


def draft_codes(draft: Optional[dict[str, Any]]) -> set[str]:
    """草稿里用到的项目编码（自动匹配的和用户选的）：判断一个自建指标还有没有检查单在用。"""
    codes: set[str] = set()
    for it in (draft or {}).get("items") or []:
        for k in ("item_code", "user_item_code"):
            if it.get(k):
                codes.add(it[k])
    return codes


# —— 自建指标并入同名的字典指标（2026-11-21：字典新加了“尿肌酐”，以前确认时自动建的“尿肌酐”成了重名）——
def same_name_key(name: Optional[str], context: Optional[str]) -> tuple[str, str]:
    """比较“是不是同一个指标”的键：归一化名称 + 标本。"""
    from app.services.text_norm import normalize_alias
    return normalize_alias(name or ""), context or ""


def convert_result(value_num: Optional[float], ref_low: Optional[float], ref_high: Optional[float],
                   from_unit: Optional[str], to_unit: Optional[str], code: str,
                   conversions: list) -> Optional[tuple[Optional[float], Optional[float], Optional[float]]]:
    """一条结果换到目标指标的标准单位：→（value_std, ref_low, ref_high）；换算不了 → None（不合并）。
    目标没有标准单位、或单位相同：原样。"""
    from app.services.units import convert, normalize_unit
    if not to_unit or normalize_unit(from_unit or "") == normalize_unit(to_unit):
        return value_num, ref_low, ref_high
    if not from_unit:
        return None
    out = []
    for v in (value_num, ref_low, ref_high):
        if v is None:
            out.append(None)
            continue
        c = convert(v, from_unit, to_unit, code, conversions)
        if c is None:
            return None
        out.append(c)
    return out[0], out[1], out[2]


def alias_target(raw_names: list[str], context: Optional[str], index: dict[tuple[str, str], str]) -> Optional[str]:
    """自建指标的各条结果在报告上印的原名，用字典写法（index：(归一化写法, 标本) → 字典编码）查到的指标：
    每个原名都查得到、而且都指向同一个 → 它的编码；有一个查不到或指向不同 → None（不合并）。
    只看报告原名，不看自建指标的名称（那是 AI 译名，如“有核红细胞计数（仪器法）”去掉括号会对到绝对值）。"""
    from app.services.verify import _find, name_variants
    codes = set()
    for n in raw_names:
        c = _find(index, name_variants(n), context or "")
        if c is None:
            return None
        codes.add(c)
    return codes.pop() if len(codes) == 1 else None
