"""外网访问：登录限速、邀请码。"""
from app.services.accounts import invite_ok, registration_mode
from app.services.ratelimit import FailureLimiter, wait_text


def test_locks_after_max_failures_and_expires():
    lim = FailureLimiter(max_failures=3, window=600)
    for t in (0, 10, 20):
        assert lim.wait_seconds("ip:a", now=t) == 0
        lim.fail("ip:a", "user:x", now=t)
    assert lim.wait_seconds("ip:a", now=30) == 571      # 最早一次（t=0）600 秒后过期
    assert lim.wait_seconds("ip:b", "user:x", now=30) > 0  # 换 IP 但同一用户名也锁
    assert lim.wait_seconds("ip:b", now=30) == 0
    assert lim.wait_seconds("ip:a", now=601) == 0        # 过期了一次，剩 2 次
    lim.reset("user:x")
    assert lim.wait_seconds("user:x", now=30) == 0


def test_wait_text():
    assert wait_text(5) == "尝试次数太多，请 1 分钟后再试"
    assert wait_text(571) == "尝试次数太多，请 10 分钟后再试"


def test_registration_mode():
    assert registration_mode("", False) == "open"
    assert registration_mode("", True) == "closed"
    assert registration_mode(" abc ", True) == "invite"
    assert registration_mode("abc", False) == "invite"


def test_invite_ok():
    assert invite_ok(" abc ", "abc")
    assert not invite_ok("abd", "abc")
    assert not invite_ok("", "")
