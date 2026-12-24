"""检查单是化验单、影像报告单（B 超、CT…），还是两种都有（体检 PDF）。纯函数，按识别草稿算，不改数据库。

上传入口不分类型（系统按页面内容自动识别）；页面上用它显示小标签、给纯影像单起标题、在列表里筛选。
"""
from __future__ import annotations

import re
from typing import Optional

LAB, IMAGING, BOTH = "lab", "imaging", "both"
LABELS = {LAB: "化验", IMAGING: "影像", BOTH: "化验 + 影像"}
FILTERS = {LAB: "化验", IMAGING: "影像"}   # 列表筛选（“全部”= 不筛）


def counts(draft: Optional[dict]) -> tuple[int, int]:
    """（化验项目数，影像检查数）。删掉的不算。"""
    d = draft or {}
    n_lab = len(d.get("items") or [])
    n_img = sum(1 for e in d.get("imaging") or [] if not e.get("removed"))
    return n_lab, n_img


def kind_of(draft: Optional[dict]) -> str:
    """lab / imaging / both；还没识别出内容的返回空字符串。"""
    n_lab, n_img = counts(draft)
    if n_lab and n_img:
        return BOTH
    if n_img:
        return IMAGING
    if n_lab:
        return LAB
    return ""


def matches(kind: str, wanted: str) -> bool:
    """筛选：选“化验”时也列出化验 + 影像的体检报告，选“影像”同理。"""
    if wanted not in FILTERS:
        return True
    return kind == wanted or kind == BOTH


def clean_filter(value: str) -> str:
    return value if value in FILTERS else ""


_CODE = re.compile(r"\s*[（(][A-Z]{1,4}\d+[)）]")


def short_title(title: str) -> str:
    """去掉医院的收费编码：“甲状腺及颈部淋巴结彩超（CC286）”→“甲状腺及颈部淋巴结彩超”。"""
    return _CODE.sub("", title or "").strip()


def imaging_title(draft: Optional[dict]) -> str:
    """纯影像单的列表标题：检查名称；几项时“第一项 等 N 项”。"""
    names = [short_title(e.get("title") or "") or "影像检查"
             for e in (draft or {}).get("imaging") or [] if not e.get("removed")]
    if not names:
        return ""
    return names[0] if len(names) == 1 else f"{names[0]} 等 {len(names)} 项"
