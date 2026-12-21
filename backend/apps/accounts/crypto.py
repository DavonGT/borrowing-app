"""Application-key encryption for TOTP secrets (stdlib authenticated stream cipher).

Format: version(1) || nonce(16) || ciphertext || tag(32), where ciphertext is
secret XOR HMAC-SHA256(enc_key, nonce || counter) keystream and tag is
HMAC-SHA256(mac_key, version || nonce || ciphertext) in encrypt-then-MAC order.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets

from django.conf import settings

_VERSION = b"\x01"
_NONCE_LEN = 16
_TAG_LEN = 32
_CHUNK = 32


def _keys():
    material = str(settings.MFA_ENCRYPTION_KEY).encode("utf-8")
    if len(material) < 32:
        raise ValueError("MFA_ENCRYPTION_KEY must be at least 32 bytes.")
    enc_key = hashlib.sha256(b"mfa-enc:" + material).digest()
    mac_key = hashlib.sha256(b"mfa-mac:" + material).digest()
    return enc_key, mac_key


def _keystream(enc_key, nonce, length):
    output = bytearray()
    counter = 0
    while len(output) < length:
        output.extend(
            hmac.new(enc_key, nonce + counter.to_bytes(8, "big"), hashlib.sha256).digest()
        )
        counter += 1
    return bytes(output[:length])


def encrypt_secret(plaintext: bytes) -> bytes:
    enc_key, mac_key = _keys()
    nonce = secrets.token_bytes(_NONCE_LEN)
    ciphertext = bytes(a ^ b for a, b in zip(plaintext, _keystream(enc_key, nonce, len(plaintext))))
    body = _VERSION + nonce + ciphertext
    tag = hmac.new(mac_key, body, hashlib.sha256).digest()
    return body + tag


def decrypt_secret(blob: bytes) -> bytes:
    enc_key, mac_key = _keys()
    blob = bytes(blob)
    if len(blob) < 1 + _NONCE_LEN + _TAG_LEN or blob[:1] != _VERSION:
        raise ValueError("Invalid encrypted MFA secret.")
    body, tag = blob[:-_TAG_LEN], blob[-_TAG_LEN:]
    expected = hmac.new(mac_key, body, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected):
        raise ValueError("Invalid encrypted MFA secret.")
    nonce = body[1:1 + _NONCE_LEN]
    ciphertext = body[1 + _NONCE_LEN:]
    return bytes(a ^ b for a, b in zip(ciphertext, _keystream(enc_key, nonce, len(ciphertext))))
