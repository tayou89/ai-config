"""Fake secret values the secret guard tests share, built at run time so no token-shaped literal sits in the source."""

from __future__ import annotations

import string

_ALPHABET = string.ascii_letters + string.digits


def make_fake(length: int, offset: int = 0) -> str:
    """A fake value with letters, digits, and many distinct characters."""
    return "".join(_ALPHABET[(index * 7 + offset) % len(_ALPHABET)] for index in range(length))


FAKE = make_fake(40)
FAKE_SHORT = make_fake(12, 3)
