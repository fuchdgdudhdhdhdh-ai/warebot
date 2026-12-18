"""HTTP-клиент к Go-сайдкару (127.0.0.1, X-Internal-Secret)."""
from __future__ import annotations

from typing import Any

import httpx


class WAError(Exception):
    def __init__(self, status: int, key: str):
        super().__init__(f"{status}:{key}")
        self.status, self.key = status, key


class WAClient:
    def __init__(self, base_url: str, secret: str, transport: httpx.AsyncBaseTransport | None = None):
        self._http = httpx.AsyncClient(
            base_url=base_url, headers={"X-Internal-Secret": secret}, timeout=60.0, transport=transport
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _call(self, method: str, path: str, **kw: Any) -> dict[str, Any]:
        try:
            r = await self._http.request(method, path, **kw)
        except httpx.HTTPError as e:
            raise WAError(503, "sidecar_unavailable") from e
        data = r.json() if r.content else {}
        if r.status_code >= 400:
            raise WAError(r.status_code, data.get("error", "unknown"))
        return data

    async def pair(self, tg: int, phone: str) -> dict[str, Any]:
        return await self._call("POST", "/api/pair", json={"telegram_id": tg, "phone": phone})

    async def set_name(self, tg: int, name: str) -> None:
        await self._call("POST", "/api/set-name", json={"telegram_id": tg, "name": name})

    async def logout(self, tg: int) -> None:
        await self._call("POST", "/api/logout", json={"telegram_id": tg})

    async def status(self, tg: int) -> dict[str, Any]:
        return await self._call("GET", f"/api/status/{tg}")
