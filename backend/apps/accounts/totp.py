"""RFC 6238 TOTP (SHA-1, 30-second step, 6 digits) using only the standard library."""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote

STEP_SECONDS = 30
DIGITS = 6
WINDOW = 1


def generate_secret_bytes() -> bytes:
    return secrets.token_bytes(20)


def encode_secret(secret: bytes) -> str:
    return base64.b32encode(secret).decode("ascii").rstrip("=")


def decode_secret(encoded: str) -> bytes:
    padded = encoded.strip().upper() + "=" * ((8 - len(encoded.strip()) % 8) % 8)
    return base64.b32decode(padded, casefold=True)


def provisioning_uri(encoded_secret: str, username: str, issuer: str = "Borrowing") -> str:
    label = quote(f"{issuer}:{username}")
    return (
        f"otpauth://totp/{label}?secret={encoded_secret}"
        f"&issuer={quote(issuer)}&algorithm=SHA1&digits={DIGITS}&period={STEP_SECONDS}"
    )


def _code_for_step(secret: bytes, step: int) -> str:
    digest = hmac.new(secret, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(value % (10 ** DIGITS)).zfill(DIGITS)


def current_step(now: float | None = None) -> int:
    return int((time.time() if now is None else now) // STEP_SECONDS)


def verify_code(encoded_secret: str, code: str, now: float | None = None,
                window: int = WINDOW) -> int | None:
    code = (code or "").strip()
    if len(code) != DIGITS or not code.isdigit():
        return None
    secret = decode_secret(encoded_secret)
    step = current_step(now)
    for candidate in range(step - window, step + window + 1):
        expected = _code_for_step(secret, candidate)
        if hmac.compare_digest(code, expected):
            return candidate
    return None


def code_for_step(secret_bytes: bytes, step: int) -> str:
    return _code_for_step(secret_bytes, step)
