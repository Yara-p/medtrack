"""登录 / 注册失败次数限制（外网访问时防猜密码）。只在内存里记，服务重启就清空。纯 Python，便于测试。"""
import threading
import time
from collections import deque
from typing import Optional


class FailureLimiter:
    """同一个 key（IP 或用户名）在 window 秒内失败 max_failures 次后锁住，直到最早那次失败过期。"""

    def __init__(self, max_failures: int = 5, window: float = 15 * 60):
        self.max_failures = max_failures
        self.window = window
        self._fails: dict[str, deque] = {}
        self._lock = threading.Lock()

    def _recent(self, key: str, now: float) -> deque:
        q = self._fails.get(key)
        if q is None:
            return deque()
        while q and q[0] <= now - self.window:
            q.popleft()
        if not q:
            del self._fails[key]
        return q

    def wait_seconds(self, *keys: str, now: Optional[float] = None) -> int:
        """被锁住时返回还要等几秒（取最长的），否则 0。"""
        now = time.time() if now is None else now
        wait = 0.0
        with self._lock:
            for k in keys:
                q = self._recent(k, now)
                if len(q) >= self.max_failures:
                    wait = max(wait, q[0] + self.window - now)
        return int(wait) + 1 if wait > 0 else 0

    def fail(self, *keys: str, now: Optional[float] = None) -> None:
        now = time.time() if now is None else now
        with self._lock:
            for k in keys:
                self._recent(k, now)
                self._fails.setdefault(k, deque()).append(now)

    def reset(self, *keys: str) -> None:
        with self._lock:
            for k in keys:
                self._fails.pop(k, None)


def wait_text(seconds: int) -> str:
    minutes = max(1, -(-seconds // 60))
    return f"尝试次数太多，请 {minutes} 分钟后再试"
