"""Доступ к Postgres (asyncpg) и in-memory реализация для тестов."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Protocol

import asyncpg


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Repo(Protocol):
    async def get_user(self, tg: int) -> dict[str, Any] | None: ...
    async def upsert_user(self, tg: int, phone: str, jid: str) -> None: ...
    async def set_push_name(self, tg: int, name: str) -> None: ...
    async def delete_user(self, tg: int) -> None: ...
    async def get_pair_request(self, tg: int) -> dict[str, Any] | None: ...
    async def save_pair_request(self, tg: int, phone: str, ttl: int) -> None: ...
    async def clear_pair_request(self, tg: int) -> None: ...


class PgRepo:
    def __init__(self, pool: asyncpg.Pool):
        self.pool = pool

    @classmethod
    async def connect(cls, dsn: str, migrations_path: str) -> "PgRepo":
        pool = await asyncpg.create_pool(dsn, min_size=1, max_size=5)
        async with pool.acquire() as con:
            await con.execute(Path(migrations_path).read_text(encoding="utf-8"))
        return cls(pool)

    async def close(self) -> None:
        await self.pool.close()

    async def get_user(self, tg):
        row = await self.pool.fetchrow("SELECT * FROM users WHERE telegram_id=$1", tg)
        return dict(row) if row else None

    async def upsert_user(self, tg, phone, jid):
        await self.pool.execute(
            """INSERT INTO users(telegram_id, phone, jid) VALUES($1,$2,$3)
               ON CONFLICT (telegram_id) DO UPDATE SET phone=EXCLUDED.phone, jid=EXCLUDED.jid""",
            tg, phone, jid,
        )

    async def set_push_name(self, tg, name):
        await self.pool.execute("UPDATE users SET push_name=$2 WHERE telegram_id=$1", tg, name)

    async def delete_user(self, tg):
        await self.pool.execute("DELETE FROM users WHERE telegram_id=$1", tg)

    async def get_pair_request(self, tg):
        row = await self.pool.fetchrow("SELECT * FROM pair_requests WHERE telegram_id=$1", tg)
        return dict(row) if row else None

    async def save_pair_request(self, tg, phone, ttl):
        await self.pool.execute(
            """INSERT INTO pair_requests(telegram_id, phone, attempts, issued_at, expires_at)
               VALUES($1,$2,1,now(), now() + make_interval(secs => $3))
               ON CONFLICT (telegram_id) DO UPDATE SET phone=EXCLUDED.phone,
                 attempts=pair_requests.attempts+1, issued_at=now(), expires_at=EXCLUDED.expires_at""",
            tg, phone, float(ttl),
        )

    async def clear_pair_request(self, tg):
        await self.pool.execute("DELETE FROM pair_requests WHERE telegram_id=$1", tg)


class MemoryRepo:
    """Для тестов."""

    def __init__(self):
        self.users: dict[int, dict] = {}
        self.pairs: dict[int, dict] = {}

    async def get_user(self, tg):
        return self.users.get(tg)

    async def upsert_user(self, tg, phone, jid):
        self.users[tg] = {"telegram_id": tg, "phone": phone, "jid": jid, "push_name": "User"}

    async def set_push_name(self, tg, name):
        self.users[tg]["push_name"] = name

    async def delete_user(self, tg):
        self.users.pop(tg, None)

    async def get_pair_request(self, tg):
        return self.pairs.get(tg)

    async def save_pair_request(self, tg, phone, ttl):
        now = utcnow()
        prev = self.pairs.get(tg)
        self.pairs[tg] = {"telegram_id": tg, "phone": phone, "issued_at": now,
                          "expires_at": now + timedelta(seconds=ttl),
                          "attempts": (prev["attempts"] + 1) if prev else 1}

    async def clear_pair_request(self, tg):
        self.pairs.pop(tg, None)
