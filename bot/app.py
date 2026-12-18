"""FastAPI-приложение: webhook Telegram, /healthz, /internal/*, управление Go-сайдкаром."""
from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import sys
import time
from contextlib import asynccontextmanager

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import Update
from fastapi import FastAPI, Header, HTTPException, Request
from pydantic import BaseModel

from . import handlers
from .config import Settings
from .handlers import Services
from .ratelimit import RateLimiter
from .repo import PgRepo
from .wa_client import WAClient

log = logging.getLogger("bot")


class JsonFormatter(logging.Formatter):
    def format(self, record):
        d = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created)), "level": record.levelname,
             "logger": record.name, "msg": record.getMessage()}
        for k in ("tg", "status"):
            if hasattr(record, k):
                d[k] = getattr(record, k)
        return json.dumps(d, ensure_ascii=False)


def setup_logging() -> None:
    h = logging.StreamHandler(sys.stdout)
    h.setFormatter(JsonFormatter())
    logging.basicConfig(level=logging.INFO, handlers=[h], force=True)
    for noisy in ("httpx", "httpcore", "aiogram.event"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


class PairedIn(BaseModel):
    telegram_id: int
    jid: str
    phone: str


class StatusIn(BaseModel):
    telegram_id: int
    status: str


async def _supervise(settings: Settings, stop: asyncio.Event) -> None:
    """Запускает Go-сайдкар и перезапускает его при падении."""
    env = {**os.environ, "WA_LISTEN": f"127.0.0.1:{settings.wa_port}", "INTERNAL_SECRET": settings.internal_secret,
           "DATABASE_URL": settings.database_url, "BOT_URL": settings.bot_url}
    delay = 1.0
    while not stop.is_set():
        proc = await asyncio.create_subprocess_exec(settings.wa_bin, env=env)
        started = time.monotonic()
        waiter = asyncio.create_task(proc.wait())
        stopper = asyncio.create_task(stop.wait())
        await asyncio.wait({waiter, stopper}, return_when=asyncio.FIRST_COMPLETED)
        if stop.is_set():
            if proc.returncode is None:
                proc.terminate()  # SIGTERM → graceful shutdown сайдкара
                try:
                    await asyncio.wait_for(proc.wait(), 15)
                except asyncio.TimeoutError:
                    proc.kill()
            return
        stopper.cancel()
        log.warning("wa sidecar exited, restarting", extra={"status": str(proc.returncode)})
        delay = 1.0 if time.monotonic() - started > 60 else min(delay * 2, 30)
        await asyncio.sleep(delay)


def create_app(settings: Settings | None = None, *, bot: Bot | None = None, repo=None, wa: WAClient | None = None) -> FastAPI:
    settings = settings or Settings()
    storage = MemoryStorage()  # один инстанс на Render free; см. «Допущения»
    dp = Dispatcher(storage=storage)
    limiter = RateLimiter(settings.rate_limit, settings.rate_window)
    dp.include_router(handlers.build_router(limiter))

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        setup_logging()
        nonlocal bot, repo, wa
        stop = asyncio.Event()
        task = None
        bot = bot or Bot(settings.bot_token, default=DefaultBotProperties(parse_mode=None))
        owns_repo = repo is None
        if owns_repo:
            repo = await PgRepo.connect(settings.database_url, settings.migrations_path)
        wa = wa or WAClient(settings.wa_url, settings.internal_secret)
        svc = Services(repo=repo, wa=wa, limiter=limiter, cooldown=settings.resend_cooldown,
                       pair_ttl=settings.pair_ttl, bot=bot, storage=storage)
        app.state.svc = svc
        dp.workflow_data["svc"] = svc
        if settings.start_sidecar:
            task = asyncio.create_task(_supervise(settings, stop))
        if settings.use_webhook and settings.public_url:
            await bot.set_webhook(f"{settings.public_url}/webhook", secret_token=settings.webhook_secret,
                                  drop_pending_updates=True, allowed_updates=["message", "callback_query"])
            log.info("webhook set")
        try:
            yield
        finally:
            stop.set()
            if task:
                await task
            await wa.aclose()
            if owns_repo:
                await repo.close()
            await bot.session.close()

    app = FastAPI(lifespan=lifespan)
    app.state.dp = dp

    def _check_secret(value: str | None) -> None:
        if not value or not hmac.compare_digest(value, settings.internal_secret):
            raise HTTPException(401, "unauthorized")

    @app.get("/healthz")
    async def healthz():
        return {"status": "ok"}

    @app.post("/webhook")
    async def webhook(request: Request, x_telegram_bot_api_secret_token: str | None = Header(default=None)):
        if not settings.webhook_secret or not x_telegram_bot_api_secret_token or not hmac.compare_digest(
                x_telegram_bot_api_secret_token, settings.webhook_secret):
            raise HTTPException(403, "forbidden")
        update = Update.model_validate(await request.json(), context={"bot": bot})
        await dp.feed_update(bot, update)
        return {"ok": True}

    @app.post("/internal/paired")
    async def internal_paired(body: PairedIn, x_internal_secret: str | None = Header(default=None)):
        _check_secret(x_internal_secret)
        await handlers.on_paired(app.state.svc, body.telegram_id, body.jid, body.phone)
        return {"ok": True}

    @app.post("/internal/status")
    async def internal_status(body: StatusIn, x_internal_secret: str | None = Header(default=None)):
        _check_secret(x_internal_secret)
        await handlers.on_status(app.state.svc, body.telegram_id, body.status)
        return {"ok": True}

    return app
