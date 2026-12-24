"""Exact QR payload and asset-code grammar (QR_SPECIFICATION.md §3, §4)."""

import re

from apps.inventory.constants import IDENTIFIER_ASSET_CODE, IDENTIFIER_QR

QR_PREFIX = "BORROW:ITEM:"
QR_VALUE_RE = re.compile(r"^[0-9A-F]{32}$")
QR_PAYLOAD_RE = re.compile(r"^BORROW:ITEM:[0-9A-F]{32}$")
ASSET_CODE_RE = re.compile(r"^ITEM-[0-9]{4,}$")


class CodeFormatError(ValueError):
    """Raised when input does not match the exact approved identifier grammar."""


def format_qr_payload(qr_value):
    if not isinstance(qr_value, str) or not QR_VALUE_RE.fullmatch(qr_value):
        raise CodeFormatError("QR identifier must be 32 uppercase hexadecimal characters.")
    return f"{QR_PREFIX}{qr_value}"


def parse_qr_payload(payload):
    """Return the 32-character QR value, or raise CodeFormatError. No repair is performed."""
    if not isinstance(payload, str) or not QR_PAYLOAD_RE.fullmatch(payload):
        raise CodeFormatError("Invalid QR payload.")
    return payload[len(QR_PREFIX):]


def normalize_asset_code(raw):
    """Manual entry is trimmed and uppercased before exact grammar validation."""
    if not isinstance(raw, str):
        raise CodeFormatError("Invalid asset code.")
    if "\n" in raw or "\r" in raw:
        raise CodeFormatError("Invalid asset code.")
    value = raw.strip().upper()
    if not ASSET_CODE_RE.fullmatch(value):
        raise CodeFormatError("Invalid asset code.")
    return value


def format_asset_code(sequence):
    if isinstance(sequence, bool) or not isinstance(sequence, int) or sequence < 1:
        raise CodeFormatError("Asset-code sequence must be a positive integer.")
    return f"ITEM-{sequence:04d}"


def detect_code_type(raw):
    """Return (code_type, normalized_value) or ('UNKNOWN', None) for AUTO input."""
    if not isinstance(raw, str):
        return "UNKNOWN", None
    # A QR-looking prefix is never repaired or uppercased; it is classified by QR grammar.
    if raw.startswith(QR_PREFIX):
        return IDENTIFIER_QR, raw
    asset_candidate = raw.strip().upper()
    if ASSET_CODE_RE.fullmatch(asset_candidate) or asset_candidate.startswith("ITEM-"):
        return IDENTIFIER_ASSET_CODE, asset_candidate
    return "UNKNOWN", None
