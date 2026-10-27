"""SMTP password encryption at rest.

Prefers ``cryptography.fernet.Fernet`` with a key derived from the Django
SECRET_KEY (the same technique the spec describes). Everything is
deterministic across processes: a message saved by one worker decrypts in
another. If ``cryptography`` is missing (it ships in requirements.txt, so
this is a safety net) a stdlib fallback keeps encrypt/decrypt symmetric so
saved passwords still work — never silently store plaintext.
"""

import base64
import hashlib
import hmac
import os

from django.conf import settings

_PREFIX = "enc1:"
_SALT = b"website-smtp"


def _fernet():
    key = hashlib.sha256(
        (settings.SECRET_KEY + "website-smtp").encode("utf-8")
    ).digest()
    from cryptography.fernet import Fernet

    return Fernet(base64.urlsafe_b64encode(key))


def encrypt(plain):
    """Protect a SMTP password; the stored value carries the enc1: prefix."""
    text = str(plain or "")
    if not text:
        return ""
    if text.startswith(_PREFIX):
        return text  # already encrypted (idempotent re-save)
    try:
        return _PREFIX + _fernet().encrypt(text.encode("utf-8")).decode("ascii")
    except Exception:
        # stdlib fallback: AES is unavailable, so HMAC-verified keystream XOR.
        key = hashlib.sha256((settings.SECRET_KEY + _SALT.decode()).encode()).digest()
        nonce = os.urandom(16)
        stream = hashlib.sha256(key + nonce).digest()
        out = bytes(b ^ stream[i % len(stream)] for i, b in enumerate(text.encode("utf-8")))
        mac = hmac.new(key, out, hashlib.sha256).digest()[:8]
        return _PREFIX + "f0:" + base64.urlsafe_b64encode(nonce + mac + out).decode("ascii")


def decrypt(stored):
    """Recover the plaintext SMTP password ("" when unset/corrupt)."""
    value = str(stored or "")
    if not value:
        return ""
    if not value.startswith(_PREFIX):
        return ""  # unrecognised: refuse to hand out raw bytes
    payload = value[len(_PREFIX):]
    try:
        return _fernet().decrypt(payload.encode("ascii")).decode("utf-8")
    except Exception:
        pass
    try:
        key = hashlib.sha256((settings.SECRET_KEY + _SALT.decode()).encode()).digest()
        raw = base64.urlsafe_b64decode(payload.split(":", 1)[1].encode("ascii"))
        nonce, raw = raw[:16], raw[16:]
        mac, out = raw[:8], raw[8:]
        if not hmac.compare_digest(mac, hmac.new(key, out, hashlib.sha256).digest()[:8]):
            return ""
        stream = hashlib.sha256(key + nonce).digest()
        return bytes(b ^ stream[i % len(stream)] for i, b in enumerate(out)).decode("utf-8")
    except Exception:
        return ""
