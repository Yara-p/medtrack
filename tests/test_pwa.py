"""第 11 步：service worker 只缓存静态文件，绝不缓存含医疗数据的页面和图片接口。"""
from pathlib import Path

SW = (Path(__file__).resolve().parent.parent / "app" / "static" / "sw.js").read_text(encoding="utf-8")


def test_sw_only_caches_static():
    assert SW.count("cache.put(") == 1
    put = SW.index("cache.put(")
    static = SW.index('url.pathname.startsWith("/static/")')
    navigate = SW.index('req.mode === "navigate"')
    assert static < put < navigate  # 唯一一处写缓存在 /static/ 分支里
    assert "/reports" not in SW and "/assistant" not in SW


def test_offline_page_and_icons_exist():
    static = Path(__file__).resolve().parent.parent / "app" / "static"
    assert (static / "offline.html").exists()
    for f in ("icon-192.png", "icon-512.png", "maskable-192.png", "maskable-512.png", "apple-touch-icon.png"):
        assert (static / "icons" / f).exists()
