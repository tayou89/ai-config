"""Fake secret values the secret guard tests share, built at run time so no token-shaped literal sits in the source."""

from __future__ import annotations

import hashlib
import string

_ALPHABET = string.ascii_letters + string.digits


def make_fake(length: int, offset: int = 0) -> str:
    """A fake value with letters, digits, and many distinct characters."""
    return "".join(_ALPHABET[(index * 7 + offset) % len(_ALPHABET)] for index in range(length))


FAKE = make_fake(40)
FAKE_SHORT = make_fake(12, 3)
_CAPTURE_HEX = hashlib.sha256(b"fake capture").hexdigest()
CAPTURE_ID = "-".join(_CAPTURE_HEX[start:end] for start, end in ((0, 8), (8, 12), (12, 16), (16, 20), (20, 32)))
CAPTURE_PATH = f"figma.com/api/mcp/asset/{CAPTURE_ID}"
CAPTURE_ADDRESS = f"https://www.{CAPTURE_PATH}"
DESIGN_LINK = "https://www.figma.com/design/Bq7rTm2XkLp9WzN4sVd8Hc/Board?node-id=12-34"
