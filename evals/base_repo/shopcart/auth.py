"""Signed session tokens and role checks."""

import base64
import hashlib
import hmac
import os


class AuthError(Exception):
    pass


def _secret() -> bytes:
    value = os.environ.get("SHOPCART_SECRET")
    if not value:
        raise AuthError("SHOPCART_SECRET is not set")
    return value.encode()


def sign(user_id: str) -> str:
    sig = hmac.new(_secret(), user_id.encode(), hashlib.sha256).hexdigest()
    raw = f"{user_id}:{sig}".encode()
    return base64.urlsafe_b64encode(raw).decode()


def verify(token: str) -> str:
    """Return the user id in a valid token, or raise AuthError."""
    try:
        user_id, sig = base64.urlsafe_b64decode(token.encode()).decode().rsplit(":", 1)
    except (ValueError, UnicodeDecodeError) as exc:
        raise AuthError("malformed token") from exc
    expected = hmac.new(_secret(), user_id.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        raise AuthError("bad signature")
    return user_id


def require_role(user: dict, role: str) -> None:
    if role not in user.get("roles", []):
        raise AuthError(f"{role} role required")
