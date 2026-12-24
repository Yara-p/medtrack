"""影像检查（B 超、CT、X 线、MRI、心电图等）：核对并确认后，每个检查一条，保存原文；每个病灶一条 ImagingFinding。
新表，由 create_all 建立，不需要重建数据库。"""
from datetime import datetime
from typing import Optional

from pydantic import NaiveDatetime
from sqlalchemy import JSON, Column, Text
from sqlmodel import Field, SQLModel

from app.models._common import utcnow


class ImagingExam(SQLModel, table=True):
    __tablename__ = "imaging_exams"

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="users.id", index=True)
    report_id: int = Field(foreign_key="reports.id", index=True)
    member_id: int = Field(foreign_key="family_members.id", index=True)
    # 检查日期：报告上印的本地日期（0 点），和化验的采样日期一样不做 UTC 换算
    exam_date: NaiveDatetime = Field(index=True)
    hospital_name: Optional[str] = Field(default=None, max_length=128)
    modality: str = Field(default="其他", max_length=16)       # 超声 / CT / MRI / X线 / 钼靶 / 骨密度 / 心电图 / 其他
    sites: list[str] = Field(default_factory=list, sa_column=Column(JSON))  # data/imaging_sites.csv 的编码
    title: str = Field(default="", max_length=128)              # 检查名称原文
    findings: str = Field(default="", sa_column=Column(Text))   # 所见原文
    conclusion: str = Field(default="", sa_column=Column(Text))  # 结论 / 提示原文
    image_id: Optional[int] = None                              # 第一页（不是外键：只用来打开原图）
    line_ids: list[int] = Field(default_factory=list, sa_column=Column(JSON))
    was_edited: bool = False
    created_at: datetime = Field(default_factory=utcnow)


class ImagingFinding(SQLModel, table=True):
    """一个病灶（结节、囊肿、斑块…）。文字字段都是报告原文；类型、左右、部位由代码按词表判断；大小换算成毫米。"""

    __tablename__ = "imaging_findings"

    id: Optional[int] = Field(default=None, primary_key=True)
    exam_id: int = Field(foreign_key="imaging_exams.id", index=True)
    member_id: int = Field(foreign_key="family_members.id", index=True)
    exam_date: NaiveDatetime = Field(index=True)
    site: str = Field(default="", max_length=32)            # imaging_sites.csv 编码
    kind: str = Field(default="", max_length=32)            # imaging_terms.csv 的病灶类型
    side: str = Field(default="", max_length=8)             # 左 / 右 / 双侧
    name: str = Field(default="", max_length=200)           # 病灶名称原文（“稍低回声结节”）
    location: str = Field(default="", max_length=200)
    count: str = Field(default="", max_length=200)
    size_raw: str = Field(default="", max_length=200)
    size_mm: list[float] = Field(default_factory=list, sa_column=Column(JSON))
    max_mm: Optional[float] = None
    largest: bool = False                                   # “较大者约…”：只代表最大的那一个
    echo: str = Field(default="", max_length=200)
    margin: str = Field(default="", max_length=200)
    shape: str = Field(default="", max_length=200)
    calcification: str = Field(default="", max_length=200)
    blood_flow: str = Field(default="", max_length=200)
    grade_raw: str = Field(default="", max_length=200)
    grade_system: str = Field(default="", max_length=32)
    grade_value: str = Field(default="", max_length=16)
    grade_num: Optional[float] = None
    quote: str = Field(default="", sa_column=Column(Text))  # 描述这个病灶的原句
    was_edited: bool = False


class ImagingMeasure(SQLModel, table=True):
    """一个器官测量值（颈动脉内中膜厚、骨密度 T 值、甲状腺体积、EF、脂肪肝程度…），编码见 data/imaging_measures.csv。"""

    __tablename__ = "imaging_measures"

    id: Optional[int] = Field(default=None, primary_key=True)
    exam_id: int = Field(foreign_key="imaging_exams.id", index=True)
    member_id: int = Field(foreign_key="family_members.id", index=True)
    exam_date: NaiveDatetime = Field(index=True)
    code: str = Field(max_length=32, index=True)
    side: str = Field(default="", max_length=8)             # 左 / 右 / 空
    value: float
    value_raw: str = Field(default="", max_length=200)      # 原文（“约1.1mm（左）”）
    quote: str = Field(default="", sa_column=Column(Text))
    source: str = Field(default="", max_length=8)           # regex / model / user
    was_edited: bool = False
