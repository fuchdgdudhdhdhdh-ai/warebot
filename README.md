# warebot

Telegram-бот (aiogram 3 + FastAPI + Postgres) и Go-сайдкар на [whatsmeow](https://github.com/tulir/whatsmeow).
Пользователь вводит номер **своего существующего** WhatsApp, бот выдаёт 8-символьный код (`XXXX-XXXX`), который вводится в
WhatsApp → «Связанные устройства» → «Привязать по номеру телефона». Один web-сервис, порт из `$PORT`, webhook, `/healthz`.

## Архитектура

```
Telegram ──webhook──▶ FastAPI (bot/, $PORT) ──HTTP + X-Internal-Secret──▶ Go-сайдкар (wa/, 127.0.0.1:$WA_PORT)
                          ▲                                                    │
                          └──── /internal/paired, /internal/status ◀───────────┘
                    Postgres: users, pair_requests (бот) + таблицы whatsmeow (sqlstore, создаёт сайдкар)
```

Python-процесс запускает сайдкар как subprocess, перезапускает при падении и на shutdown шлёт SIGTERM
(сайдкар делает `Disconnect()` клиентов и закрывает sqlstore).

Сценарий: `/start` → номер → код → пользователь вводит код в WhatsApp → `/internal/paired` → бот просит имя
(2–25 символов, «Пропустить» = `User`) → «Готово». Команды: `/status`, `/logout`, `/cancel`.
Кнопки: «Код не пришёл» (новый код, не чаще раза в 60 с; счётчик попыток `pair_requests.attempts`), «Отмена».

## Переменные окружения

См. `.env.example`. Обязательные: `BOT_TOKEN`, `DATABASE_URL`, `INTERNAL_SECRET`, `WEBHOOK_SECRET`.
Публичный URL берётся из `WEBHOOK_BASE_URL` или `RENDER_EXTERNAL_URL` (на Render задаётся сам).

## Деплой на Render

1. Репозиторий уже содержит `render.yaml` (web-сервис docker, `healthCheckPath: /healthz`, managed Postgres `warebot-db`).
2. Render → New → Blueprint → выбрать репозиторий. `INTERNAL_SECRET` и `WEBHOOK_SECRET` сгенерируются сами.
3. Задать `BOT_TOKEN` (sync: false). Webhook выставляется при старте на `$RENDER_EXTERNAL_URL/webhook`.

## Локальный запуск и тесты

```bash
pip install -r requirements-dev.txt
pytest                       # нормализация, FSM, rate limit, internal API, /healthz
(cd wa && go test ./internal/...)   # без внешних зависимостей
```

## Допущения

- **Регистрация нового номера не реализована.** В публичном API whatsmeow нет `RequestCode`/`Register` (проверено по
  `request.go`, `client.go`, `internals.go`, `pair-code.go`, `notification.go` ветки `main`); писать собственный клиент
  регистрации по SMS/звонку я не стал. Поэтому нет `wa/register.go`, кнопок `SMS`/`Звонок` и `pair-primary.go`
  (эмуляция основного телефона не поддерживается библиотекой и нужна только для регистрации). Вместо этого используется
  штатный `PairPhone` (привязка существующего аккаунта кодом).
- FSM: `phone → waiting_link → name` (шаг «метод доставки» отсутствует по причине выше). Код действует 160 с
  (TTL QR-каналов WhatsApp); по истечении бот пишет «Код устарел, начни заново».
- Лимит «4 устройства» принудительно выставляет сам WhatsApp (ошибка придёт как `pair_error`); локально ограничено только
  число одновременных сессий (`WA_MAX_SESSIONS`, по умолчанию 200).
- В `users` вместо `device_id UUID` хранится `jid TEXT`: sqlstore ищет устройство по JID (`GetDevice`), а UUID у
  `NewDevice()` в БД не появляется.
- Таблица `link_requests` заменена на `pair_requests` (активная запись = активная сессия; `issued_at` для лимита 60 с).
- Rate limit 5 действий/мин и FSM-хранилище — в памяти процесса (`MemoryStorage`): рассчитано на один инстанс Render.
  После рестарта незавершённый ввод имени сбросится.
- Free-план Render усыпляет сервис без трафика, а бесплатный Postgres имеет срок жизни — для продакшена нужен платный план.
- Логи JSON; коды, токены и номера в логи не пишутся.

## Что не проверено (честно)

В среде разработки закрыт `proxy.golang.org` и нет работающего Docker-демона, поэтому:

- `wa/main.go` (все функции: `main`, `routes`, `secretMiddleware`, `loadConfig`) и `wa/manager.go`
  (`NewManager`, `Pair`, `expire`, `drop`, `handleEvent`, `SetName`, `Logout`, `Status`, `Restore`, `Close`) **не компилировались**:
  прошёл только `gofmt -e` (синтаксис). Сигнатуры whatsmeow сверены по исходникам ветки `main`
  (`sqlstore.NewWithDB`, `Container.Upgrade/GetDevice/NewDevice/DeleteDevice/Close`, `Client.PairPhone/GetQRChannel/
  SendAppState/Logout/IsConnected/IsLoggedIn`, `appstate.BuildSettingPushName`, `events.PairSuccess/PairError/LoggedOut/…`).
- Фактическая привязка к WhatsApp (`Manager.Pair` → `PairPhone`, приход `events.PairSuccess`) не запускалась.
- `go.mod`/`go.sum` для зависимостей не сгенерированы (`go mod tidy` невозможен без доступа к модулям), `wa/vendor/` нет.
  Dockerfile разрешает зависимости при сборке (`go get … && go mod tidy`); текущий whatsmeow требует Go ≥ 1.26 (образ `golang:1.27`).
  Если появится сеть: `cd wa && go get go.mau.fi/whatsmeow@latest github.com/lib/pq@latest && go mod tidy && go mod vendor`,
  закоммитить `vendor/` — Dockerfile автоматически соберёт с `-mod=vendor`.
- `docker build .` и ответ `/healthz` в контейнере не проверялись (локально `/healthz` проверен тестом без сайдкара).
- `PgRepo` (asyncpg, SQL в `bot/repo.py`) и `db/migrations.sql` не запускались на реальном Postgres; в тестах используется `MemoryRepo`.
- `bot.app._supervise` (запуск и перезапуск subprocess) и установка webhook (`set_webhook`) в тестах отключены.
