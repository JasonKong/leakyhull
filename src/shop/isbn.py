"""ISBN-13 normalisation and validation."""

from __future__ import annotations

WEIGHTS = (3, 1)


def normalise(raw: str) -> str:
    """Drop hyphens and spaces: ``978-0-306-40615-7`` becomes ``9780306406157``."""
    return raw.replace("-", "").replace(" ", "")


def check_digit(first_twelve: str) -> int:
    """The check digit for the first twelve digits of an ISBN-13."""
    total = sum(int(digit) * WEIGHTS[i % 2] for i, digit in enumerate(first_twelve))
    return (10 - total % 10) % 10


def is_valid(raw: str) -> bool:
    """True when ``raw`` is 13 digits after normalisation, with a correct check digit."""
    digits = normalise(raw)
    if len(digits) != 13 or not digits.isascii() or not digits.isdigit():
        return False
    return check_digit(digits[:12]) == int(digits[12])
