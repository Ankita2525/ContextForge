"""Demo-only bearer tokens. NOT a production identity provider (no SSO, rotation or MFA).

A token is ``cfs_`` + 256 random bits (URL-safe base64). It is shown once to the operator who
issued it and never stored: only ``SHA-256(token)`` is persisted. Because the token already has
256 bits of entropy an unsalted fast hash is sufficient (there is nothing to brute-force), and the
database lookup is by hash equality, so there is no token-comparison timing oracle.
"""

from __future__ import annotations

import hashlib
import re
import secrets

PREFIX = "cfs_"
_SHAPE = re.compile(r"^cfs_[A-Za-z0-9_-]{43}$")  # token_urlsafe(32) is exactly 43 characters
MAX_TTL_SECONDS = 24 * 3600  # also enforced by a database CHECK constraint


def new_token() -> str:
    return PREFIX + secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def well_formed(token: str | None) -> bool:
    """Reject anything that cannot be one of our tokens before touching the database."""
    return bool(token) and len(token) == 47 and bool(_SHAPE.fullmatch(token))  # type: ignore[arg-type]


def parse_bearer(header: str | None) -> str | None:
    """Extract the token from ``Authorization: Bearer <token>``; None if absent or malformed."""
    if not header or len(header) > 64:
        return None
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "bearer" or not well_formed(value):
        return None
    return value
