"""注册与家庭成员表单校验。纯 Python，便于测试。"""
from dataclasses import dataclass
from datetime import date
from typing import Optional

from app.enums import Gender
from app.services import body

RELATION_SUGGESTIONS = ["本人", "配偶", "父亲", "母亲", "儿子", "女儿",
                        "祖父", "祖母", "外祖父", "外祖母", "兄弟", "姐妹"]
SELF_RELATIONS = ("本人", "自己")


def holder_name(members: list[tuple[str, Optional[str]]], username: str = "") -> str:
    """家庭成员的“关系”都是相对账户主人说的（2026-11-26 用户要求写明“与XX的关系”）。
    主人 = 关系是“本人”的成员；没有时用用户名（像邮箱的、太长的不用）；都不行就是“你”。"""
    for name, relation in members:
        if (relation or "").strip() in SELF_RELATIONS and name:
            return name
    u = (username or "").strip()
    return u if u and "@" not in u and len(u) <= 12 else "你"


def relation_label(holder: str) -> str:
    return f"与{holder or '你'}的关系"


def validate_registration(username: str, password: str, confirm: str) -> dict[str, str]:
    errors: dict[str, str] = {}
    u = username.strip()
    if not 1 <= len(u) <= 32:
        errors["username"] = "请填写用户名（最多 32 个字符）"
    elif any(c.isspace() for c in u):
        errors["username"] = "用户名不能包含空格"
    if len(password) < 6:
        errors["password"] = "密码至少 6 位"
    elif password != confirm:
        errors["confirm"] = "两次输入的密码不一致"
    return errors


@dataclass
class MemberForm:
    name: str = ""
    gender: Optional[Gender] = None
    birth_date: Optional[date] = None
    relation: str = ""
    height_cm: Optional[float] = None
    weight_kg: Optional[float] = None


def parse_member_form(name: str, gender: str, birth_date: str, relation: str,
                      today: Optional[date] = None, height: str = "", weight: str = "") -> tuple[MemberForm, dict[str, str]]:
    today = today or date.today()
    form = MemberForm(name=name.strip(), relation=relation.strip())
    errors: dict[str, str] = {}

    if not form.name:
        errors["name"] = "请填写姓名，需与检查单上的姓名一致"
    elif len(form.name) > 64:
        errors["name"] = "姓名过长"

    try:
        form.gender = Gender(gender)
    except ValueError:
        errors["gender"] = "请选择性别"

    if birth_date.strip():
        try:
            form.birth_date = date.fromisoformat(birth_date.strip())
            if form.birth_date > today:
                errors["birth_date"] = "出生日期不能晚于今天"
            elif form.birth_date.year < 1900:
                errors["birth_date"] = "请检查出生年份"
        except ValueError:
            errors["birth_date"] = "日期格式应为 年-月-日"

    if len(form.relation) > 32:
        errors["relation"] = "关系描述过长"

    form.height_cm, err = body.parse_number(height, *body.HEIGHT_RANGE)
    if err:
        errors["height"] = err
    form.weight_kg, err = body.parse_number(weight, *body.WEIGHT_RANGE)
    if err:
        errors["weight"] = err
    return form, errors


# —— 注册方式（外网访问时用邀请码挡住陌生人）——
def registration_mode(invite_code: str, public_mode: bool) -> str:
    """"invite" = 要填邀请码；"closed" = 外网模式又没设邀请码，不开放注册；"open" = 局域网照旧。"""
    if invite_code.strip():
        return "invite"
    return "closed" if public_mode else "open"


def invite_ok(given: str, code: str) -> bool:
    import hmac
    code = code.strip()
    return bool(code) and hmac.compare_digest(given.strip().encode(), code.encode())
