"""枚举类型。单独放在这里，不依赖数据库，便于纯逻辑模块和测试引用。"""
from enum import Enum


class Gender(str, Enum):
    male = "male"
    female = "female"


class ResultType(str, Enum):
    numeric = "numeric"          # 数值型：5.6
    qualitative = "qualitative"  # 定性型：阴性 / 阳性 / 弱阳性 / + / ++
    range = "range"              # 区间型：<0.5、>1000
    text = "text"                # 文本型：尿沉渣描述等


class Comparator(str, Enum):
    lt = "<"
    le = "<="
    gt = ">"
    ge = ">="


class FlagDirection(str, Enum):
    high = "high"
    low = "low"
    abnormal = "abnormal"  # 异常但无方向（如 *、阳性）
    none = "none"


class ReportStatus(str, Enum):
    uploaded = "uploaded"              # 已上传，待处理
    processing = "processing"          # OCR / LLM 处理中
    pending_review = "pending_review"  # 待用户确认
    confirmed = "confirmed"            # 已确认入库
    failed = "failed"                  # 处理失败


class ValidationStatus(str, Enum):
    ok = "ok"                          # 数值在原图 OCR 文本中找到
    not_found = "not_found"            # 未在原图中找到（红色）
    low_confidence = "low_confidence"  # OCR 置信度低（黄色）
