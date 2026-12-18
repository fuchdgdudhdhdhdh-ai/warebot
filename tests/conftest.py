import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bot.handlers import Services  # noqa: E402
from bot.ratelimit import RateLimiter  # noqa: E402
from bot.repo import MemoryRepo  # noqa: E402
from bot.wa_client import WAError  # noqa: E402


class FakeWA:
    def __init__(self):
        self.calls: list[tuple] = []
        self.pair_error: str | None = None
        self.name_error = False

    async def pair(self, tg, phone):
        self.calls.append(("pair", tg, phone))
        if self.pair_error:
            raise WAError(502, self.pair_error)
        return {"code": "ABCD-1234", "ttl": 160}

    async def logout(self, tg):
        self.calls.append(("logout", tg))

    async def set_name(self, tg, name):
        self.calls.append(("set_name", tg, name))
        if self.name_error:
            raise WAError(502, "set_name_failed")

    async def status(self, tg):
        return {"connected": True, "logged_in": True}

    async def aclose(self):
        pass


def make_bot():
    bot = SimpleNamespace(id=12345, send_message=AsyncMock(), session=SimpleNamespace(close=AsyncMock()))
    return bot


@pytest.fixture
def storage():
    return MemoryStorage()


@pytest.fixture
def svc(storage):
    return Services(repo=MemoryRepo(), wa=FakeWA(), limiter=RateLimiter(5, 60), cooldown=60, pair_ttl=160,
                    bot=make_bot(), storage=storage)


@pytest.fixture
def state(storage):
    return FSMContext(storage=storage, key=StorageKey(bot_id=12345, chat_id=1, user_id=1))


def make_msg(text="", uid=1):
    return SimpleNamespace(from_user=SimpleNamespace(id=uid), text=text, answer=AsyncMock())


def make_cb(data, uid=1):
    return SimpleNamespace(from_user=SimpleNamespace(id=uid), data=data, answer=AsyncMock(),
                           message=SimpleNamespace(answer=AsyncMock()))
