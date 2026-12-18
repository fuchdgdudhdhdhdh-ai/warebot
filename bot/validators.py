"""Чистые функции валидации ввода."""
from __future__ import annotations

import re

_NON_DIGITS = re.compile(r"\D")
DEFAULT_NAME = "User"


def normalize_phone(raw: str | None) -> str | None:
    """Только цифры, 8–15 знаков, без ведущего 0. Иначе None."""
    digits = _NON_DIGITS.sub("", raw or "")
    if not 8 <= len(digits) <= 15 or digits.startswith("0"):
        return None
    return digits


def validate_name(raw: str | None) -> str | None:
    """Имя 2–25 символов (после strip). Иначе None."""
    name = (raw or "").strip()
    return name if 2 <= len(name) <= 25 else None


def format_code(code: str) -> str:
    c = code.replace("-", "").strip().upper()
    return f"{c[:4]}-{c[4:]}" if len(c) == 8 else c
