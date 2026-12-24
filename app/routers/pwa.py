"""渐进式 Web 应用的安装清单和离线支持。"""
from fastapi import APIRouter
from fastapi.responses import FileResponse, JSONResponse

from app.config import BASE_DIR, settings

router = APIRouter()


@router.get("/manifest.webmanifest", include_in_schema=False)
def manifest():
    icon = "/static/icons/"
    return JSONResponse({
        "name": settings.app_name, "short_name": settings.app_name,
        "description": "家人的检查结果整理在一起，指标变化一眼看清",
        "lang": "zh-CN", "start_url": "/", "scope": "/", "display": "standalone",
        "theme_color": "#053B38", "background_color": "#053B38",
        "icons": [
            {"src": icon + "icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
            {"src": icon + "icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
            {"src": icon + "maskable-192.png", "sizes": "192x192", "type": "image/png", "purpose": "maskable"},
            {"src": icon + "maskable-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
        ],
    }, media_type="application/manifest+json")


@router.get("/sw.js", include_in_schema=False)
def service_worker():
    """从根路径提供，作用范围才是整个网站；no-cache 让浏览器每次检查更新。"""
    return FileResponse(BASE_DIR / "app" / "static" / "sw.js", media_type="application/javascript",
                        headers={"Cache-Control": "no-cache"})
