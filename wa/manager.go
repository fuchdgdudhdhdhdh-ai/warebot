package main

import (
	"bytes"
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"net/http"
	"sync"
	"time"

	_ "github.com/lib/pq"
	"go.mau.fi/whatsmeow"
	"go.mau.fi/whatsmeow/appstate"
	"go.mau.fi/whatsmeow/store/sqlstore"
	"go.mau.fi/whatsmeow/types"
	"go.mau.fi/whatsmeow/types/events"
	waLog "go.mau.fi/whatsmeow/util/log"

	"warebot/wa/internal/guard"
)

var (
	ErrSessionExists = errors.New("session already exists")
	ErrTooManySess   = errors.New("too many active sessions")
	ErrNoSession     = errors.New("no session")
)

type session struct {
	mu      sync.Mutex
	tg      int64
	phone   string
	cli     *whatsmeow.Client
	issued  time.Time
	paired  bool
	jid     string
	timer   *time.Timer
	removed bool
}

// Manager хранит по одному клиенту whatsmeow на telegram_id.
type Manager struct {
	cfg       config
	log       *slog.Logger
	db        *sql.DB
	container *sqlstore.Container
	http      *http.Client

	mu       sync.Mutex
	sessions map[int64]*session
}

func NewManager(ctx context.Context, cfg config, log *slog.Logger) (*Manager, error) {
	db, err := sql.Open("postgres", cfg.DatabaseURL)
	if err != nil {
		return nil, err
	}
	container := sqlstore.NewWithDB(db, "postgres", waLog.Stdout("store", "WARN", false))
	if err := container.Upgrade(ctx); err != nil {
		return nil, fmt.Errorf("sqlstore upgrade: %w", err)
	}
	return &Manager{
		cfg: cfg, log: log, db: db, container: container,
		http:     &http.Client{Timeout: 10 * time.Second},
		sessions: map[int64]*session{},
	}, nil
}

// callback отправляет событие в Python-процесс.
func (m *Manager) callback(path string, payload any) {
	body, _ := json.Marshal(payload)
	req, err := http.NewRequest(http.MethodPost, m.cfg.BotURL+path, bytes.NewReader(body))
	if err != nil {
		return
	}
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("X-Internal-Secret", m.cfg.Secret)
	resp, err := m.http.Do(req)
	if err != nil {
		m.log.Warn("callback failed", "path", path, "err", err)
		return
	}
	resp.Body.Close()
}

// Pair создаёт устройство, подключается и запрашивает 8-символьный код привязки.
func (m *Manager) Pair(ctx context.Context, tg int64, phone string) (string, time.Time, error) {
	m.mu.Lock()
	if _, ok := m.sessions[tg]; ok {
		m.mu.Unlock()
		return "", time.Time{}, ErrSessionExists
	}
	if len(m.sessions) >= m.cfg.MaxSessions {
		m.mu.Unlock()
		return "", time.Time{}, ErrTooManySess
	}
	s := &session{tg: tg, phone: phone}
	m.sessions[tg] = s
	m.mu.Unlock()

	fail := func(err error) (string, time.Time, error) {
		m.drop(s)
		return "", time.Time{}, err
	}

	cli := whatsmeow.NewClient(m.container.NewDevice(), waLog.Stdout("wa", "WARN", false))
	s.cli = cli
	cli.AddEventHandler(func(evt any) { m.handleEvent(s, evt) })

	// Канал QR нужен, чтобы дождаться готового соединения перед PairPhone и узнать о таймауте.
	qrCtx, qrCancel := context.WithTimeout(context.Background(), guard.PairTTL+15*time.Second)
	qrCh, err := cli.GetQRChannel(qrCtx)
	if err != nil {
		qrCancel()
		return fail(fmt.Errorf("qr channel: %w", err))
	}
	if err := cli.Connect(); err != nil {
		qrCancel()
		return fail(fmt.Errorf("connect: %w", err))
	}
	select {
	case item, ok := <-qrCh:
		if !ok || item.Event != "code" {
			qrCancel()
			return fail(fmt.Errorf("unexpected first qr event: %q", item.Event))
		}
	case <-time.After(20 * time.Second):
		qrCancel()
		return fail(errors.New("timeout waiting for connection"))
	case <-ctx.Done():
		qrCancel()
		return fail(ctx.Err())
	}

	code, err := cli.PairPhone(ctx, phone, true, whatsmeow.PairClientChrome, "Chrome (Linux)")
	if err != nil {
		qrCancel()
		return fail(fmt.Errorf("pair phone: %w", err))
	}

	s.mu.Lock()
	s.issued = time.Now()
	s.timer = time.AfterFunc(guard.PairTTL, func() { m.expire(s) })
	s.mu.Unlock()

	// Дренируем канал, пока идёт привязка.
	go func() {
		defer qrCancel()
		for item := range qrCh {
			switch item.Event {
			case "success":
				return
			case "timeout":
				m.expire(s)
				return
			case "error", "err-unexpected-state", "err-client-outdated", "err-scanned-without-multidevice":
				m.log.Warn("pairing channel error", "tg", s.tg, "event", item.Event)
			}
		}
	}()
	return guard.FormatCode(code), s.issued.Add(guard.PairTTL), nil
}

func (m *Manager) expire(s *session) {
	s.mu.Lock()
	paired, removed := s.paired, s.removed
	s.mu.Unlock()
	if paired || removed {
		return
	}
	m.drop(s)
	m.callback("/internal/status", map[string]any{"telegram_id": s.tg, "status": "expired"})
}

// drop отключает и забывает не завершённую привязку.
func (m *Manager) drop(s *session) {
	s.mu.Lock()
	s.removed = true
	if s.timer != nil {
		s.timer.Stop()
	}
	cli := s.cli
	s.mu.Unlock()
	if cli != nil {
		cli.Disconnect()
	}
	m.mu.Lock()
	if m.sessions[s.tg] == s {
		delete(m.sessions, s.tg)
	}
	m.mu.Unlock()
}

func (m *Manager) handleEvent(s *session, evt any) {
	switch e := evt.(type) {
	case *events.PairSuccess:
		s.mu.Lock()
		s.paired = true
		s.jid = e.ID.String()
		if s.timer != nil {
			s.timer.Stop()
		}
		s.mu.Unlock()
		m.callback("/internal/paired", map[string]any{"telegram_id": s.tg, "jid": e.ID.String(), "phone": s.phone})
	case *events.PairError:
		m.log.Warn("pair error", "tg", s.tg, "err", e.Error)
		m.callback("/internal/status", map[string]any{"telegram_id": s.tg, "status": "pair_error"})
	case *events.LoggedOut:
		m.drop(s)
		m.callback("/internal/status", map[string]any{"telegram_id": s.tg, "status": "logged_out"})
	case *events.Connected:
		m.callback("/internal/status", map[string]any{"telegram_id": s.tg, "status": "connected"})
	case *events.Disconnected:
		m.callback("/internal/status", map[string]any{"telegram_id": s.tg, "status": "disconnected"})
	case *events.TemporaryBan:
		m.callback("/internal/status", map[string]any{"telegram_id": s.tg, "status": "temp_ban"})
	case *events.ClientOutdated:
		m.callback("/internal/status", map[string]any{"telegram_id": s.tg, "status": "client_outdated"})
	}
}

// SetName задаёт push name (после привязки app state может быть ещё не готов — несколько попыток).
func (m *Manager) SetName(ctx context.Context, tg int64, name string) error {
	n, err := guard.ValidName(name)
	if err != nil {
		return err
	}
	s := m.get(tg)
	if s == nil {
		return ErrNoSession
	}
	var last error
	for i := 0; i < 5; i++ {
		if last = s.cli.SendAppState(ctx, appstate.BuildSettingPushName(n)); last == nil {
			return nil
		}
		select {
		case <-time.After(2 * time.Second):
		case <-ctx.Done():
			return ctx.Err()
		}
	}
	return last
}

// Logout отменяет незавершённую привязку или выходит из WhatsApp.
func (m *Manager) Logout(ctx context.Context, tg int64) error {
	s := m.get(tg)
	if s == nil {
		return ErrNoSession
	}
	s.mu.Lock()
	paired := s.paired
	s.mu.Unlock()
	if paired {
		if err := s.cli.Logout(ctx); err != nil {
			m.log.Warn("logout failed, deleting device", "tg", tg, "err", err)
			_ = m.container.DeleteDevice(ctx, s.cli.Store)
		}
	}
	m.drop(s)
	return nil
}

type Status struct {
	Exists    bool   `json:"exists"`
	Paired    bool   `json:"paired"`
	Connected bool   `json:"connected"`
	LoggedIn  bool   `json:"logged_in"`
	JID       string `json:"jid,omitempty"`
}

func (m *Manager) Status(tg int64) Status {
	s := m.get(tg)
	if s == nil {
		return Status{}
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	return Status{Exists: true, Paired: s.paired, Connected: s.cli.IsConnected(), LoggedIn: s.cli.IsLoggedIn(), JID: s.jid}
}

func (m *Manager) get(tg int64) *session {
	m.mu.Lock()
	defer m.mu.Unlock()
	return m.sessions[tg]
}

// Restore переподключает устройства из таблицы users.
func (m *Manager) Restore(ctx context.Context) {
	rows, err := m.db.QueryContext(ctx, `SELECT telegram_id, jid, phone FROM users WHERE jid IS NOT NULL AND jid <> ''`)
	if err != nil {
		m.log.Warn("restore: query users failed", "err", err)
		return
	}
	defer rows.Close()
	for rows.Next() {
		var tg int64
		var jidStr, phone string
		if err := rows.Scan(&tg, &jidStr, &phone); err != nil {
			continue
		}
		jid, err := types.ParseJID(jidStr)
		if err != nil {
			m.log.Warn("restore: bad jid", "tg", tg)
			continue
		}
		dev, err := m.container.GetDevice(ctx, jid)
		if err != nil || dev == nil {
			m.log.Warn("restore: device not found", "tg", tg)
			continue
		}
		s := &session{tg: tg, phone: phone, paired: true, jid: jidStr}
		cli := whatsmeow.NewClient(dev, waLog.Stdout("wa", "WARN", false))
		s.cli = cli
		cli.AddEventHandler(func(evt any) { m.handleEvent(s, evt) })
		if err := cli.Connect(); err != nil {
			m.log.Warn("restore: connect failed", "tg", tg, "err", err)
			continue
		}
		m.mu.Lock()
		m.sessions[tg] = s
		m.mu.Unlock()
	}
}

// Close отключает всех клиентов и закрывает БД (sqlstore).
func (m *Manager) Close() {
	m.mu.Lock()
	all := make([]*session, 0, len(m.sessions))
	for _, s := range m.sessions {
		all = append(all, s)
	}
	m.mu.Unlock()
	for _, s := range all {
		if s.cli != nil {
			s.cli.Disconnect()
		}
	}
	if err := m.container.Close(); err != nil {
		m.log.Warn("sqlstore close", "err", err)
	}
}
