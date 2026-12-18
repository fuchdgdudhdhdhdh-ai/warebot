-- Идемпотентные миграции приложения. Таблицы whatsmeow (sqlstore) создаёт сам сайдкар.
CREATE TABLE IF NOT EXISTS users (
    telegram_id BIGINT PRIMARY KEY,
    phone       TEXT NOT NULL,
    jid         TEXT NOT NULL DEFAULT '',
    push_name   TEXT NOT NULL DEFAULT 'User',
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Выданные коды привязки: активная запись = активная сессия; issued_at нужен для лимита 60 с на повтор.
CREATE TABLE IF NOT EXISTS pair_requests (
    telegram_id BIGINT PRIMARY KEY,
    phone       TEXT NOT NULL,
    attempts    INT  NOT NULL DEFAULT 1,
    issued_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at  TIMESTAMPTZ NOT NULL
);
