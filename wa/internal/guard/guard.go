// Package guard содержит чистую логику сайдкара без внешних зависимостей:
// нормализацию номера, формат кода привязки, TTL и валидацию имени.
package guard

import (
	"errors"
	"regexp"
	"strings"
	"time"
	"unicode/utf8"
)

// PairTTL — время жизни кода привязки (QR-каналы WhatsApp закрываются через ~160 с).
const PairTTL = 160 * time.Second

var (
	ErrPhoneLength   = errors.New("phone must contain 8-15 digits")
	ErrPhoneLeadZero = errors.New("phone must be in international format (no leading 0)")
	ErrNameLength    = errors.New("name must be 2-25 characters")
)

var nonDigits = regexp.MustCompile(`\D`)

// NormalizePhone оставляет только цифры, проверяет длину 8–15 и отклоняет ведущий 0.
func NormalizePhone(raw string) (string, error) {
	d := nonDigits.ReplaceAllString(raw, "")
	if len(d) < 8 || len(d) > 15 {
		return "", ErrPhoneLength
	}
	if strings.HasPrefix(d, "0") {
		return "", ErrPhoneLeadZero
	}
	return d, nil
}

// FormatCode приводит 8-символьный код к виду XXXX-XXXX.
func FormatCode(code string) string {
	c := strings.ToUpper(strings.ReplaceAll(strings.TrimSpace(code), "-", ""))
	if len(c) != 8 {
		return c
	}
	return c[:4] + "-" + c[4:]
}

// Expired сообщает, истёк ли код, выданный в issued.
func Expired(issued, now time.Time, ttl time.Duration) bool {
	return !now.Before(issued.Add(ttl))
}

// ValidName проверяет имя (2–25 символов, считаем руны).
func ValidName(name string) (string, error) {
	n := strings.TrimSpace(name)
	l := utf8.RuneCountInString(n)
	if l < 2 || l > 25 {
		return "", ErrNameLength
	}
	return n, nil
}
