from __future__ import annotations

import os
from dataclasses import dataclass, field


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


@dataclass
class Settings:
    bot_token: str = field(default_factory=lambda: os.environ.get("BOT_TOKEN", ""))
    database_url: str = field(default_factory=lambda: os.environ.get("DATABASE_URL", ""))
    internal_secret: str = field(default_factory=lambda: os.environ.get("INTERNAL_SECRET", ""))
    webhook_secret: str = field(default_factory=lambda: os.environ.get("WEBHOOK_SECRET", ""))
    public_url: str = field(default_factory=lambda: (os.environ.get("WEBHOOK_BASE_URL") or os.environ.get("RENDER_EXTERNAL_URL") or "").rstrip("/"))
    port: int = field(default_factory=lambda: _int("PORT", 8000))
    wa_port: int = field(default_factory=lambda: _int("WA_PORT", 8081))
    wa_bin: str = field(default_factory=lambda: os.environ.get("WA_BIN", "/app/wa-sidecar"))
    migrations_path: str = field(default_factory=lambda: os.environ.get("MIGRATIONS_PATH", "db/migrations.sql"))
    rate_limit: int = 5
    rate_window: float = 60.0
    resend_cooldown: int = 60  # секунд между выдачами кода
    pair_ttl: int = 160
    start_sidecar: bool = True
    use_webhook: bool = True

    @property
    def wa_url(self) -> str:
        return f"http://127.0.0.1:{self.wa_port}"

    @property
    def bot_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"
