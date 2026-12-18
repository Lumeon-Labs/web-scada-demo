"""Tiny password + signed-cookie auth. Demo-grade, but done properly:
scrypt hashes with per-user salt, constant-time compare, HMAC-signed expiring cookies.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import time

SCRYPT_N, SCRYPT_R, SCRYPT_P = 2**14, 8, 1
ROLES = ("operator", "admin")
COOKIE = "scada_session"
SESSION_TTL = 8 * 3600


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=32)
    return "scrypt$%d$%d$%d$%s$%s" % (
        SCRYPT_N, SCRYPT_R, SCRYPT_P, base64.b64encode(salt).decode(), base64.b64encode(dk).decode()
    )


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt_b64, dk_b64 = stored.split("$")
        if scheme != "scrypt":
            return False
        salt, expected = base64.b64decode(salt_b64), base64.b64decode(dk_b64)
        dk = hashlib.scrypt(password.encode(), salt=salt, n=int(n), r=int(r), p=int(p),
                            dklen=len(expected))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(dk, expected)


class Sessions:
    """Stateless signed tokens: user|role|expiry|signature."""

    def __init__(self, secret: bytes | None = None, ttl: int = SESSION_TTL):
        self.secret = secret or secrets.token_bytes(32)
        self.ttl = ttl

    def _sig(self, payload: str) -> str:
        return hmac.new(self.secret, payload.encode(), hashlib.sha256).hexdigest()

    def issue(self, user: str, role: str, now: float | None = None) -> str:
        exp = int((now if now is not None else time.time()) + self.ttl)
        payload = f"{user}|{role}|{exp}"
        return base64.urlsafe_b64encode(f"{payload}|{self._sig(payload)}".encode()).decode()

    def read(self, token: str | None, now: float | None = None) -> dict | None:
        if not token:
            return None
        try:
            user, role, exp, sig = base64.urlsafe_b64decode(token.encode()).decode().split("|")
        except (ValueError, UnicodeDecodeError):
            return None
        if not hmac.compare_digest(sig, self._sig(f"{user}|{role}|{exp}")):
            return None
        if int(exp) < (now if now is not None else time.time()) or role not in ROLES:
            return None
        return {"user": user, "role": role}
