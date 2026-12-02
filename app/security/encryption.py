"""Symmetric encryption for Telethon sessions at rest.

Telethon session strings are encrypted with Fernet (AES-128-CBC + HMAC-SHA256)
before being stored in MongoDB. The key material comes from the
SESSION_ENCRYPTION_KEY config var:

- If the value is already a valid Fernet key (url-safe base64 of 32 bytes),
  it is used directly.
- Otherwise a Fernet key is derived from the value with SHA-256, so any
  sufficiently strong passphrase works too.
"""
from __future__ import annotations

import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken


class SessionCipher:
    """Encrypts / decrypts Telethon session strings."""

    def __init__(self, key_material: str) -> None:
        if not key_material or not key_material.strip():
            raise ValueError("SESSION_ENCRYPTION_KEY must not be empty.")
        key = key_material.strip().encode("utf-8")
        try:
            # Validate that the value is a proper Fernet key.
            Fernet(key)
            fernet_key = key
        except Exception:
            # Derive a stable key from an arbitrary passphrase.
            digest = hashlib.sha256(key).digest()
            fernet_key = base64.urlsafe_b64encode(digest)
        self._fernet = Fernet(fernet_key)

    def encrypt(self, plaintext: str) -> str:
        """Encrypt a session string and return a portable token string."""
        return self._fernet.encrypt(plaintext.encode("utf-8")).decode("ascii")

    def decrypt(self, token: str) -> str:
        """Decrypt a stored token. Raises cryptography.fernet.InvalidToken
        when the key does not match (caller forces a re-login)."""
        return self._fernet.decrypt(token.encode("ascii")).decode("utf-8")


__all__ = ["SessionCipher", "InvalidToken"]
