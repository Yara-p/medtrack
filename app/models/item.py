"""标准项目字典：标准项目、分类（多对多）、别名、单位换算。"""
from datetime import datetime
from typing import TYPE_CHECKING, Optional

from sqlalchemy import UniqueConstraint
from sqlmodel import Field, Relationship, SQLModel

from app.enums import ResultType
from app.models._common import utcnow

if TYPE_CHECKING:
    from app.models.result import TestResult


class ItemCategoryLink(SQLModel, table=True):
    """一个项目可以属于多个分类。"""

    __tablename__ = "item_category_links"

    item_id: int = Field(foreign_key="test_items.id", primary_key=True)
    category_id: int = Field(foreign_key="item_categories.id", primary_key=True)


class ItemCategory(SQLModel, table=True):
    __tablename__ = "item_categories"

    id: Optional[int] = Field(default=None, primary_key=True)
    code: str = Field(max_length=32, unique=True, index=True)  # blood_routine, liver …
    name_cn: str = Field(max_length=32)
    sort_order: int = 0

    items: list["TestItemMaster"] = Relationship(
        back_populates="categories", link_model=ItemCategoryLink
    )


class TestItemMaster(SQLModel, table=True):
    """标准项目。所有医院的同一指标最终映射到这里。"""

    __tablename__ = "test_items"

    id: Optional[int] = Field(default=None, primary_key=True)
    code: str = Field(max_length=48, unique=True, index=True)  # 内部唯一编码，如 ALT、HS_CRP
    name_cn: str = Field(max_length=64)                         # 丙氨酸氨基转移酶
    abbr: Optional[str] = Field(default=None, max_length=32)    # ALT
    std_unit: Optional[str] = Field(default=None, max_length=32)
    default_result_type: ResultType = ResultType.numeric
    loinc: Optional[str] = Field(default=None, max_length=16)
    # 样本语境：""=血液等通用，"urine"=尿液，"stool"=粪便。尿常规的“白细胞”与血常规的“白细胞”靠它区分
    context: str = Field(default="", max_length=16)
    # 偏高/阳性反而是好事的项目（如乙肝表面抗体），不判为异常
    high_is_normal: bool = False
    sort_order: int = 0

    # —— 指标解释（点击指标时显示）——
    description: Optional[str] = None   # 3–5 句说明
    high_meaning: Optional[str] = None  # 偏高（定性项目为阳性）意味着
    low_meaning: Optional[str] = None   # 偏低（定性项目为阴性）意味着
    explanation_source: Optional[str] = Field(default=None, max_length=16)  # curated / user
    # 用户在确认页“新建”的项目
    is_custom: bool = False
    created_by_user_id: Optional[int] = Field(default=None, foreign_key="users.id")
    # 在核对页“手动创建新单位和范围”建的：从哪个字典项目建的（只在那个项目的单位下拉框里出现）、默认参考范围
    base_item_id: Optional[int] = Field(default=None, foreign_key="test_items.id")
    ref_text: Optional[str] = Field(default=None, max_length=128)
    created_at: datetime = Field(default_factory=utcnow)

    categories: list[ItemCategory] = Relationship(
        back_populates="items", link_model=ItemCategoryLink
    )
    aliases: list["ItemAlias"] = Relationship(back_populates="item")
    results: list["TestResult"] = Relationship(back_populates="item")


class ItemAlias(SQLModel, table=True):
    """别名。alias_norm 是归一化后的写法，用于查找（全角半角、大小写、标点不敏感）。
    同一写法在不同样本语境下可指向不同项目，所以唯一约束是 (alias_norm, context, user_id)。
    user_id 为空 = 字典自带（所有账户共用）；用户保存的别名只属于该账户，别的账户看不到。"""

    __tablename__ = "item_aliases"
    __table_args__ = (UniqueConstraint("alias_norm", "context", "user_id", name="uq_alias_context_user"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    item_id: int = Field(foreign_key="test_items.id", index=True)
    alias: str = Field(max_length=64)
    alias_norm: str = Field(max_length=64, index=True)
    context: str = Field(default="", max_length=16)
    hospital_name: Optional[str] = Field(default=None, max_length=128)  # 某医院特有写法
    source: str = Field(default="seed", max_length=16)  # seed / user
    user_id: Optional[int] = Field(default=None, foreign_key="users.id", index=True)
    created_at: datetime = Field(default_factory=utcnow)

    item: Optional[TestItemMaster] = Relationship(back_populates="aliases")


class UnitConversion(SQLModel, table=True):
    """标准值 = 原值 × factor + offset。item_id 为空表示通用换算。"""

    __tablename__ = "unit_conversions"
    __table_args__ = (UniqueConstraint("item_id", "from_unit", "to_unit", name="uq_unit_conv"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    item_id: Optional[int] = Field(default=None, foreign_key="test_items.id", index=True)
    from_unit: str = Field(max_length=32)
    to_unit: str = Field(max_length=32)
    factor: float
    offset: float = 0.0
