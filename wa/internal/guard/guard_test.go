package guard

import (
	"testing"
	"time"
)

func TestNormalizePhone(t *testing.T) {
	ok := map[string]string{
		"+7 (999) 123-45-67": "79991234567",
		"48 600 100 200":     "48600100200",
		"12345678":           "12345678",
	}
	for in, want := range ok {
		got, err := NormalizePhone(in)
		if err != nil || got != want {
			t.Errorf("NormalizePhone(%q) = %q, %v; want %q", in, got, err, want)
		}
	}
	bad := []string{"", "1234567", "0791234567", "1234567890123456", "abc"}
	for _, in := range bad {
		if _, err := NormalizePhone(in); err == nil {
			t.Errorf("NormalizePhone(%q) expected error", in)
		}
	}
}

func TestFormatCode(t *testing.T) {
	if got := FormatCode("abcd1234"); got != "ABCD-1234" {
		t.Fatalf("got %q", got)
	}
	if got := FormatCode("ABCD-1234"); got != "ABCD-1234" {
		t.Fatalf("got %q", got)
	}
}

func TestExpired(t *testing.T) {
	t0 := time.Unix(1000, 0)
	if Expired(t0, t0.Add(159*time.Second), PairTTL) {
		t.Fatal("must not be expired at 159s")
	}
	if !Expired(t0, t0.Add(160*time.Second), PairTTL) {
		t.Fatal("must be expired at 160s")
	}
}

func TestValidName(t *testing.T) {
	if _, err := ValidName("a"); err == nil {
		t.Fatal("1 char must fail")
	}
	if n, err := ValidName("  Иван "); err != nil || n != "Иван" {
		t.Fatalf("got %q %v", n, err)
	}
	long := "ффффффффффффффффффффффффф" // 25 рун
	if _, err := ValidName(long); err != nil {
		t.Fatalf("25 runes must pass: %v", err)
	}
	if _, err := ValidName(long + "ф"); err == nil {
		t.Fatal("26 runes must fail")
	}
}
