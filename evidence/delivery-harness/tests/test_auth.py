"""Front door signature check. Contract check 2026-12-15: a retried call reused its webhook-id and got a
401 (Standard Webhooks retries keep the id), so order_status failed output_schema."""
from __future__ import annotations

import base64
import hashlib
import hmac

from harness import auth

SECRET = "whsec_" + base64.b64encode(b"k" * 32).decode()  # gitleaks:allow - fake test key


def _headers(wid: str, ts: int, body: bytes, key: bytes = b"k" * 32) -> dict[str, str]:
    sig = base64.b64encode(hmac.new(key, f"{wid}.{ts}.".encode() + body, hashlib.sha256).digest()).decode()
    return {"webhook-id": wid, "webhook-timestamp": str(ts), "webhook-signature": f"v1,{sig}"}


def test_retry_with_same_webhook_id_passes(monkeypatch):
    seen: set[str] = set()
    monkeypatch.setattr(auth.store, "seen_webhook", lambda w: (w in seen) or seen.add(w) or False)
    body, now = b'{"x":1}', 1_700_000_000
    h = _headers("msg_1", now, body)
    assert auth.verify(h, body, SECRET, now=now) == (True, "standard-webhooks")
    assert auth.verify(h, body, SECRET, now=now + 5) == (True, "standard-webhooks (retry)")


def test_bad_signature_and_stale_timestamp_rejected(monkeypatch):
    monkeypatch.setattr(auth.store, "seen_webhook", lambda w: False)
    body, now = b'{"x":1}', 1_700_000_000
    assert auth.verify(_headers("m", now, body, key=b"z" * 32), body, SECRET, now=now) == (False, "signature mismatch")
    assert auth.verify(_headers("m", now - 301, body), body, SECRET, now=now) == (False, "timestamp outside 300 s")
    assert auth.verify({}, body, SECRET, now=now) == (False, "no signature")
