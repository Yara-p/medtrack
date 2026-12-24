"""导入所有数据表，保证 SQLModel.metadata 完整。"""
from app.models.assistant import AssistantChat, AssistantMessage
from app.models.favorite import FavoriteItem
from app.models.feedback import Feedback
from app.models.imaging import ImagingExam, ImagingFinding, ImagingMeasure
from app.models.medication import HealthEvent, Medication
from app.models.item import ItemAlias, ItemCategory, ItemCategoryLink, TestItemMaster, UnitConversion
from app.models.report import Report, ReportImage
from app.models.result import TestResult
from app.models.user import FamilyMember, User

__all__ = [
    "User",
    "FamilyMember",
    "Report",
    "ReportImage",
    "TestItemMaster",
    "ItemCategory",
    "ItemCategoryLink",
    "ItemAlias",
    "UnitConversion",
    "TestResult",
    "Feedback",
    "FavoriteItem",
    "AssistantChat",
    "AssistantMessage",
    "Medication",
    "HealthEvent",
    "ImagingExam",
    "ImagingFinding",
    "ImagingMeasure",
]
