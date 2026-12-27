"""HMAC-SHA256 webhook signature generation and constant-time verification."""

import hashlib
import hmac
import time

from app.core.exceptions import UnauthorizedError


def parse_signature_header(header_value: str | None) -> tuple[int, str]:
    """Parse 't=<unix>,v1=<hex>' header into (timestamp, signature_hex)."""
    if not header_value or not header_value.strip():
        raise UnauthorizedError("Missing X-Signature header", code="MISSING_SIGNATURE")

    parts: dict[str, str] = {}
    for segment in header_value.split(","):
        segment = segment.strip()
        if "=" not in segment:
            continue
        k, v = segment.split("=", 1)
        parts[k.strip()] = v.strip()

    t_raw = parts.get("t")
    v1_raw = parts.get("v1")
    if not t_raw or not v1_raw:
        raise UnauthorizedError("Malformed X-Signature header", code="INVALID_SIGNATURE")

    try:
        timestamp = int(t_raw)
    except ValueError as exc:
        raise UnauthorizedError("Invalid signature timestamp", code="INVALID_SIGNATURE") from exc

    return timestamp, v1_raw.lower()


def compute_hmac_sha256(secret: str, timestamp: int, raw_body: bytes) -> str:
    """Compute HMAC-SHA256(secret, '<t>.<raw body>') as lowercase hex."""
    signed_payload = f"{timestamp}.".encode("utf-8") + raw_body
    return hmac.new(
        secret.encode("utf-8"),
        signed_payload,
        hashlib.sha256,
    ).hexdigest()


def verify_webhook_signature(
    header_value: str | None,
    raw_body: bytes,
    secret: str,
    tolerance_seconds: int = 300,
    now: int | None = None,
) -> int:
    """Validate signature header, timestamp freshness, and HMAC digest."""
    timestamp, provided_sig = parse_signature_header(header_value)
    current_ts = int(time.time()) if now is None else int(now)

    if abs(current_ts - timestamp) > tolerance_seconds:
        raise UnauthorizedError(
            "Webhook timestamp outside allowed tolerance",
            code="EXPIRED_SIGNATURE",
        )

    expected_sig = compute_hmac_sha256(secret, timestamp, raw_body)
    if not hmac.compare_digest(expected_sig, provided_sig):
        raise UnauthorizedError("Invalid webhook signature", code="INVALID_SIGNATURE")

    return timestamp


def build_signature_header(
    secret: str,
    raw_body: bytes,
    timestamp: int | None = None,
) -> str:
    """Construct a valid X-Signature header value."""
    ts = int(time.time()) if timestamp is None else int(timestamp)
    sig = compute_hmac_sha256(secret, ts, raw_body)
    return f"t={ts},v1={sig}"
