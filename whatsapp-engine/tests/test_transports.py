"""Transport: signature verification (constant-time HMAC)."""
from __future__ import annotations

from app.transports import verify_signature


def test_verify_signature_valid():
    """A correct signature should verify."""
    import hmac, hashlib
    secret = "test-secret"
    body = b'{"foo": "bar"}'
    expected = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    signature = f"sha256={expected}"
    assert verify_signature(body, signature, secret) is True


def test_verify_signature_empty_secret():
    """Empty secret refuses everything."""
    assert verify_signature(b'{"foo": "bar"}', "sha256=abc", "") is False


def test_verify_signature_missing_secret():
    """No header at all refuses."""
    assert verify_signature(b'{"foo": "bar"}', None, "secret") is False


def test_verify_signature_wrong_secret():
    """Wrong secret rejects."""
    assert verify_signature(b'{"foo": "bar"}', "sha256=abc", "correct-secret") is False


def test_verify_signature_bad_prefix():
    """Signature without sha256= prefix is rejected."""
    assert verify_signature(b'{"foo": "bar"}', "md5=abc", "secret") is False