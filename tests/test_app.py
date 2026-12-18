from fastapi.testclient import TestClient

from bot.app import create_app
from bot.config import Settings

from .conftest import FakeWA, make_bot
from bot.repo import MemoryRepo

SECRET = "s3cret"


def make_client():
    settings = Settings(bot_token="1:x", database_url="", internal_secret=SECRET, webhook_secret="wh",
                        start_sidecar=False, use_webhook=False)
    app = create_app(settings, bot=make_bot(), repo=MemoryRepo(), wa=FakeWA())
    return TestClient(app)


def test_healthz():
    with make_client() as c:
        r = c.get("/healthz")
        assert r.status_code == 200 and r.json() == {"status": "ok"}


def test_internal_requires_secret():
    with make_client() as c:
        body = {"telegram_id": 1, "status": "expired"}
        assert c.post("/internal/status", json=body).status_code == 401
        assert c.post("/internal/status", json=body, headers={"X-Internal-Secret": "bad"}).status_code == 401
        assert c.post("/internal/status", json=body, headers={"X-Internal-Secret": SECRET}).status_code == 200


def test_internal_paired_creates_user():
    with make_client() as c:
        r = c.post("/internal/paired", json={"telegram_id": 7, "jid": "1:1@s.whatsapp.net", "phone": "48600100200"},
                   headers={"X-Internal-Secret": SECRET})
        assert r.status_code == 200
        svc = c.app.state.svc
        svc.bot.send_message.assert_awaited()


def test_webhook_rejects_wrong_token():
    with make_client() as c:
        assert c.post("/webhook", json={}).status_code == 403
        assert c.post("/webhook", json={}, headers={"X-Telegram-Bot-Api-Secret-Token": "no"}).status_code == 403


async def test_rate_limit_middleware():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from bot.handlers import RateLimitMiddleware
    from bot.ratelimit import RateLimiter

    mw = RateLimitMiddleware(RateLimiter(5, 60))
    inner = AsyncMock(return_value="ok")
    ev = SimpleNamespace(from_user=SimpleNamespace(id=9), answer=AsyncMock())
    for _ in range(5):
        assert await mw(inner, ev, {}) == "ok"
    assert await mw(inner, ev, {}) is None
    assert inner.await_count == 5
