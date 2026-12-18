// Команда wa — Go-сайдкар: управляет клиентами whatsmeow, слушает только 127.0.0.1.
package main

import (
	"context"
	"crypto/subtle"
	"encoding/json"
	"errors"
	"log/slog"
	"net/http"
	"os"
	"os/signal"
	"strconv"
	"syscall"
	"time"

	"warebot/wa/internal/guard"
)

type config struct {
	Listen      string
	Secret      string
	DatabaseURL string
	BotURL      string
	MaxSessions int
}

func loadConfig() config {
	max, _ := strconv.Atoi(getenv("WA_MAX_SESSIONS", "200"))
	return config{
		Listen:      getenv("WA_LISTEN", "127.0.0.1:8081"),
		Secret:      os.Getenv("INTERNAL_SECRET"),
		DatabaseURL: os.Getenv("DATABASE_URL"),
		BotURL:      getenv("BOT_URL", "http://127.0.0.1:8000"),
		MaxSessions: max,
	}
}

func getenv(k, d string) string {
	if v := os.Getenv(k); v != "" {
		return v
	}
	return d
}

func writeJSON(w http.ResponseWriter, code int, v any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(code)
	_ = json.NewEncoder(w).Encode(v)
}

func errJSON(w http.ResponseWriter, code int, key string) {
	writeJSON(w, code, map[string]string{"error": key})
}

func main() {
	log := slog.New(slog.NewJSONHandler(os.Stdout, nil))
	cfg := loadConfig()
	if cfg.Secret == "" || cfg.DatabaseURL == "" {
		log.Error("INTERNAL_SECRET and DATABASE_URL are required")
		os.Exit(1)
	}
	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer stop()

	mgr, err := NewManager(ctx, cfg, log)
	if err != nil {
		log.Error("manager init failed", "err", err)
		os.Exit(1)
	}
	go mgr.Restore(ctx)

	srv := &http.Server{Addr: cfg.Listen, Handler: routes(mgr, cfg), ReadHeaderTimeout: 5 * time.Second}
	go func() {
		log.Info("wa sidecar listening", "addr", cfg.Listen)
		if err := srv.ListenAndServe(); err != nil && !errors.Is(err, http.ErrServerClosed) {
			log.Error("listen failed", "err", err)
			stop()
		}
	}()

	<-ctx.Done()
	shutdownCtx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	_ = srv.Shutdown(shutdownCtx)
	mgr.Close()
	log.Info("wa sidecar stopped")
}

func routes(mgr *Manager, cfg config) http.Handler {
	mux := http.NewServeMux()

	mux.HandleFunc("GET /healthz", func(w http.ResponseWriter, r *http.Request) {
		writeJSON(w, 200, map[string]string{"status": "ok"})
	})

	mux.HandleFunc("POST /api/pair", func(w http.ResponseWriter, r *http.Request) {
		var req struct {
			TelegramID int64  `json:"telegram_id"`
			Phone      string `json:"phone"`
		}
		if json.NewDecoder(r.Body).Decode(&req) != nil || req.TelegramID == 0 {
			errJSON(w, 400, "bad_request")
			return
		}
		phone, err := guard.NormalizePhone(req.Phone)
		if err != nil {
			errJSON(w, 400, "bad_phone")
			return
		}
		ctx, cancel := context.WithTimeout(r.Context(), 45*time.Second)
		defer cancel()
		code, exp, err := mgr.Pair(ctx, req.TelegramID, phone)
		switch {
		case errors.Is(err, ErrSessionExists):
			errJSON(w, 409, "session_exists")
		case errors.Is(err, ErrTooManySess):
			errJSON(w, 429, "too_many_sessions")
		case err != nil:
			mgr.log.Warn("pair failed", "tg", req.TelegramID, "err", err)
			errJSON(w, 502, "pair_failed")
		default:
			writeJSON(w, 200, map[string]any{"code": code, "expires_at": exp.UTC().Format(time.RFC3339), "ttl": int(guard.PairTTL.Seconds())})
		}
	})

	mux.HandleFunc("POST /api/set-name", func(w http.ResponseWriter, r *http.Request) {
		var req struct {
			TelegramID int64  `json:"telegram_id"`
			Name       string `json:"name"`
		}
		if json.NewDecoder(r.Body).Decode(&req) != nil {
			errJSON(w, 400, "bad_request")
			return
		}
		ctx, cancel := context.WithTimeout(r.Context(), 30*time.Second)
		defer cancel()
		switch err := mgr.SetName(ctx, req.TelegramID, req.Name); {
		case errors.Is(err, guard.ErrNameLength):
			errJSON(w, 400, "bad_name")
		case errors.Is(err, ErrNoSession):
			errJSON(w, 404, "no_session")
		case err != nil:
			mgr.log.Warn("set-name failed", "tg", req.TelegramID, "err", err)
			errJSON(w, 502, "set_name_failed")
		default:
			writeJSON(w, 200, map[string]string{"status": "ok"})
		}
	})

	mux.HandleFunc("POST /api/logout", func(w http.ResponseWriter, r *http.Request) {
		var req struct {
			TelegramID int64 `json:"telegram_id"`
		}
		if json.NewDecoder(r.Body).Decode(&req) != nil {
			errJSON(w, 400, "bad_request")
			return
		}
		ctx, cancel := context.WithTimeout(r.Context(), 20*time.Second)
		defer cancel()
		if err := mgr.Logout(ctx, req.TelegramID); errors.Is(err, ErrNoSession) {
			errJSON(w, 404, "no_session")
			return
		}
		writeJSON(w, 200, map[string]string{"status": "ok"})
	})

	mux.HandleFunc("GET /api/status/{id}", func(w http.ResponseWriter, r *http.Request) {
		id, err := strconv.ParseInt(r.PathValue("id"), 10, 64)
		if err != nil {
			errJSON(w, 400, "bad_request")
			return
		}
		writeJSON(w, 200, mgr.Status(id))
	})

	return secretMiddleware(cfg.Secret, mux)
}

func secretMiddleware(secret string, next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/healthz" &&
			subtle.ConstantTimeCompare([]byte(r.Header.Get("X-Internal-Secret")), []byte(secret)) != 1 {
			errJSON(w, 401, "unauthorized")
			return
		}
		next.ServeHTTP(w, r)
	})
}
