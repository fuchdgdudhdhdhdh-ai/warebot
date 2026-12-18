# syntax=docker/dockerfile:1
ARG GO_VERSION=1.27

# ---- Go-сайдкар ----
FROM golang:${GO_VERSION} AS wa-build
WORKDIR /src/wa
COPY wa/ ./
ENV CGO_ENABLED=0
# Если в wa/vendor лежит vendor-каталог — сборка идёт без сети (-mod=vendor).
# Иначе зависимости разрешаются при сборке (go.sum генерируется tidy, в репозитории его нет).
RUN if [ -d vendor ]; then \
      GOFLAGS=-mod=vendor go build -trimpath -o /out/wa-sidecar . ; \
    else \
      go get go.mau.fi/whatsmeow@latest github.com/lib/pq@latest && go mod tidy && \
      go build -trimpath -o /out/wa-sidecar . ; \
    fi && go test ./internal/...

# ---- Python-приложение ----
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY bot/ bot/
COPY db/ db/
COPY --from=wa-build /out/wa-sidecar /app/wa-sidecar
RUN useradd -r -u 10001 app && chown -R app /app
USER app
ENV WA_BIN=/app/wa-sidecar MIGRATIONS_PATH=/app/db/migrations.sql
# Порт берётся из $PORT (Render его задаёт)
CMD ["python", "-m", "bot.main"]
