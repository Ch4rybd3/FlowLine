"""API tokens: generation, hashing and scopes.

Tokens carry 256 bits of randomness, so a plain SHA-256 is a sufficient,
non-reversible storage form (no slow password hash needed). The clear token is
shown once at creation and never stored or logged.
"""

from __future__ import annotations

import hashlib
import re
import secrets
from enum import StrEnum

TOKEN_PREFIX = "flt_"  # noqa: S105 - public prefix, not a secret
TOKEN_PATTERN = re.compile(r"^flt_[A-Za-z0-9_-]{43}$")


class Scope(StrEnum):
    READ = "read"
    WRITE = "write"
    ADMIN = "admin"


# A scope grants itself and every scope listed here.
_IMPLIES: dict[Scope, frozenset[Scope]] = {
    Scope.READ: frozenset({Scope.READ}),
    Scope.WRITE: frozenset({Scope.READ, Scope.WRITE}),
    Scope.ADMIN: frozenset({Scope.READ, Scope.WRITE, Scope.ADMIN}),
}


def generate_token() -> str:
    return TOKEN_PREFIX + secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def is_well_formed(token: str) -> bool:
    return TOKEN_PATTERN.fullmatch(token) is not None


def effective_scopes(scopes: list[str]) -> frozenset[Scope]:
    granted: set[Scope] = set()
    for value in scopes:
        try:
            granted |= _IMPLIES[Scope(value)]
        except ValueError:
            continue  # unknown scope stored: grants nothing
    return frozenset(granted)
