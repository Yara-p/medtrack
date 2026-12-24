"""Exercise the public routes without starting the database or OCR workers."""
import asyncio

import httpx

from app.main import app


def get(path):
    async def request():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.get(path)

    return asyncio.run(request())


def test_anonymous_home_shows_welcome():
    for path in ("/", "/welcome"):
        response = get(path)
        assert response.status_code == 200
        assert "核对结果" in response.text


def test_manifest_icons_and_service_worker_are_served():
    manifest = get("/manifest.webmanifest")
    assert manifest.headers["content-type"].startswith("application/manifest+json")
    assert manifest.json()["start_url"] == "/"
    for icon in manifest.json()["icons"]:
        assert get(icon["src"]).headers["content-type"] == "image/png"
    worker = get("/sw.js")
    assert worker.status_code == 200
    assert worker.headers["cache-control"] == "no-cache"
    assert "addEventListener" in worker.text
