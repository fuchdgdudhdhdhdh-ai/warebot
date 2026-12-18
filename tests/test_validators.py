import pytest

from bot.ratelimit import RateLimiter
from bot.validators import format_code, normalize_phone, validate_name


@pytest.mark.parametrize("raw,want", [
    ("+7 (999) 123-45-67", "79991234567"),
    ("48 600 100 200", "48600100200"),
    ("12345678", "12345678"),
    ("123456789012345", "123456789012345"),
])
def test_phone_ok(raw, want):
    assert normalize_phone(raw) == want


@pytest.mark.parametrize("raw", ["", None, "1234567", "0791234567", "+0 123 456 789", "1234567890123456", "abc"])
def test_phone_bad(raw):
    assert normalize_phone(raw) is None


def test_name():
    assert validate_name("  Ян ") == "Ян"
    assert validate_name("a") is None
    assert validate_name("x" * 25) == "x" * 25
    assert validate_name("x" * 26) is None
    assert validate_name(None) is None


def test_format_code():
    assert format_code("abcd1234") == "ABCD-1234"
    assert format_code("ABCD-1234") == "ABCD-1234"


def test_rate_limiter():
    t = [0.0]
    rl = RateLimiter(5, 60, clock=lambda: t[0])
    assert all(rl.allow(1) for _ in range(5))
    assert not rl.allow(1)
    assert rl.allow(2)  # другой пользователь
    t[0] = 61
    assert rl.allow(1)
