"""全站共用的模板对象。"""
from datetime import datetime, timezone
from typing import Optional

from fastapi.templating import Jinja2Templates

from app.config import BASE_DIR, settings

templates = Jinja2Templates(directory=BASE_DIR / "app" / "templates")
templates.env.globals["app_name"] = settings.app_name
templates.env.globals["copyright_holder"] = settings.copyright_holder
templates.env.globals["bench_mode"] = settings.bench_mode
templates.env.globals["current_year"] = lambda: datetime.now().year


def localtime(dt: Optional[datetime], fmt: str = "%Y-%m-%d %H:%M") -> str:
    """系统时间存的是 UTC，显示时换成电脑本地时间。SQLite 读回来可能不带时区，按 UTC 处理。"""
    if dt is None:
        return ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone().strftime(fmt)


templates.env.filters["localtime"] = localtime


def _focus_reason(item):  # 核对页：这一行要不要“重点核对”（延迟导入，避免循环引用）
    from app.services.review import focus_reason
    return focus_reason(item)


templates.env.globals["focus_reason"] = _focus_reason


def _row_reasons(item):  # 核对页：这一行为什么高亮（短原因显示在名称下一行）
    from app.services.review import row_reasons
    return row_reasons(item)


templates.env.globals["row_reasons"] = _row_reasons


def _ai_new_name(item):  # 核对页：指标库里没有、本地模型给了中文名的项目，显示中文名（确认时按它新建）
    from app.services.review import ai_new_name
    return ai_new_name(item)


templates.env.globals["ai_new_name"] = _ai_new_name


def _display_unit(item):  # 单位按报告上的写法显示（同一个单位的不同写法）
    from app.services.verify import display_unit
    return display_unit(item)


templates.env.globals["display_unit"] = _display_unit


def _body_info(member, age=None):  # 成员的身高、体重、BMI 和分类（成员列表、指标追踪页）
    from app.services import body
    b = body.bmi(member.height_cm, member.weight_kg)
    return {"height": body.fmt(member.height_cm), "weight": body.fmt(member.weight_kg),
            "bmi": body.fmt(b), "cls": body.bmi_class(b, age)}


templates.env.globals["body_info"] = _body_info


def _meds_dose(dose, unit):
    from app.services.meds import dose_text
    return dose_text(dose, unit)


templates.env.globals["meds_dose"] = _meds_dose


def _lesion_line(les, site_names):  # 一个病灶的一行文字（核对页的草稿 dict，或已入库的 ImagingFinding）
    from app.services.imaging_lesions import summary
    if not isinstance(les, dict):
        les = {"site": les.site, "side": les.side, "location": les.location, "name": les.name, "kind": les.kind,
               "size": les.size_raw, "size_mm": les.size_mm, "largest": les.largest, "grade": les.grade_raw,
               "grade_system": les.grade_system, "grade_value": les.grade_value}
    return summary(les, site_names)


templates.env.globals["lesion_line"] = _lesion_line


def _mm(dims):  # 病灶大小：[13.1, 2.7] → 13.1×2.7 mm
    from app.services.imaging_lesions import fmt_size
    return fmt_size(dims or [])


templates.env.filters["mm"] = _mm


def _measure_value(x, d):  # 测量值显示：数值 + 单位（脂肪肝程度显示轻度/中度/重度）
    from app.services.imaging_measures import fmt_value
    if not isinstance(x, dict):
        x = {"code": x.code, "value": x.value}
    return fmt_value(x, d)


def _measure_status(x, d):  # 和词表里的正常范围比：high / low / ""（只用于显示颜色）
    from app.services.imaging_measures import status
    v = x.get("value") if isinstance(x, dict) else x.value
    return status(float(v), d) if d is not None and isinstance(v, (int, float)) else ""


templates.env.globals["measure_value"] = _measure_value
templates.env.globals["measure_status"] = _measure_status


def _imaging_hints(conclusion):  # 影像结论里提建议的句子（原文）和 ≥4 类分级的固定提示
    from app.services.imaging_measures import hints
    return hints(conclusion or "")


templates.env.globals["imaging_hints"] = _imaging_hints
