"""密码加密与登录状态。只用 Python 标准库，不需要额外安装依赖。"""
import hashlib
import hmac
import secrets
import time
from typing import Optional

PBKDF2_ITERATIONS = 600_000
SESSION_COOKIE = "session"
MEMBER_COOKIE = "member_id"
SESSION_MAX_AGE = 30 * 24 * 3600  # 30 天免登录


def cookie_opts(secure: Optional[bool] = None, httponly: bool = True) -> dict:
    """set_cookie 的公共参数。开 HTTPS 时（.env 里 COOKIE_SECURE=1）加 secure，cookie 只走加密连接。"""
    if secure is None:
        from app.config import settings
        secure = settings.cookie_secure
    return {"httponly": httponly, "samesite": "lax", "secure": secure}


def security_headers(https: bool) -> dict[str, str]:
    """每个响应都加的安全头。iframe 只允许同站（医迹AI 小窗嵌的是本站页面）。HSTS 只在 HTTPS 下发。"""
    h = {
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "SAMEORIGIN",
        "Referrer-Policy": "same-origin",
    }
    if https:
        h["Strict-Transport-Security"] = "max-age=31536000"
    return h


def secret_key_problem(key: str) -> Optional[str]:
    """SECRET_KEY 太弱时返回提示文字（启动时打印），否则 None。"""
    if key in ("", "change-me", "请替换为一串随机字符"):
        return "SECRET_KEY 还是默认值"
    if len(key) < 32:
        return f"SECRET_KEY 只有 {len(key)} 个字符，太短（至少 32 个）"
    return None


def _secret() -> bytes:
    from app.config import settings
    return settings.secret_key.encode()


# —— 密码 ——
def hash_password(password: str, iterations: int = PBKDF2_ITERATIONS) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    return f"pbkdf2_sha256${iterations}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iters, salt_hex, hash_hex = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt_hex), int(iters))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(dk.hex(), hash_hex)


# —— 登录 Cookie：用户ID:签发时间:签名 ——
def _sign(msg: str, secret: Optional[bytes]) -> str:
    return hmac.new(secret or _secret(), msg.encode(), hashlib.sha256).hexdigest()


def make_session_token(user_id: int, now: Optional[float] = None, secret: Optional[bytes] = None) -> str:
    msg = f"{user_id}:{int(now if now is not None else time.time())}"
    return f"{msg}:{_sign(msg, secret)}"


def read_session_token(token: str, now: Optional[float] = None, secret: Optional[bytes] = None) -> Optional[int]:
    """签名正确且未过期时返回用户ID，否则返回 None。"""
    try:
        uid, issued, sig = token.split(":")
        issued_at = int(issued)
        user_id = int(uid)
    except (ValueError, AttributeError):
        return None
    if not hmac.compare_digest(sig, _sign(f"{uid}:{issued}", secret)):
        return None
    if (now if now is not None else time.time()) - issued_at > SESSION_MAX_AGE:
        return None
    return user_id


def safe_next(url: Optional[str]) -> str:
    """登录后跳转地址只允许本站路径，防止被引到外部网站。"""
    if not url or not url.startswith("/") or url.startswith("//") or "\\" in url:
        return "/"
    return url
