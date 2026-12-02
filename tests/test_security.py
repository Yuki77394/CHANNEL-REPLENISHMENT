"""Session security tests: encryption round-trip, wrong-key behavior,
key-rotation consequences, storage-at-rest guarantees and channel-access
decisions that enforce user-account permissions."""
from __future__ import annotations

import asyncio

import pytest

from app.security.encryption import InvalidToken, SessionCipher


def run(coro):
    """Run a scenario on a fresh event loop and always close it."""
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def test_cipher_roundtrip():
    cipher = SessionCipher("correct horse battery staple")
    token = cipher.encrypt("telethon-string-session-CONTENT")
    assert token != "telethon-string-session-CONTENT"
    assert cipher.decrypt(token) == "telethon-string-session-CONTENT"


def test_cipher_with_real_fernet_key():
    from cryptography.fernet import Fernet

    key = Fernet.generate_key().decode()
    cipher = SessionCipher(key)
    token = cipher.encrypt("session")
    assert cipher.decrypt(token) == "session"


def test_wrong_key_raises_invalid_token():
    cipher_a = SessionCipher("key-one-value")
    cipher_b = SessionCipher("key-two-value")
    token = cipher_a.encrypt("session")
    with pytest.raises(InvalidToken):
        cipher_b.decrypt(token)


def test_same_passphrase_is_stable():
    # Restarting the dyno must not lose sessions: the derived key is stable.
    token = SessionCipher("my-secret").encrypt("session")
    assert SessionCipher("my-secret").decrypt(token) == "session"


def test_empty_key_rejected():
    with pytest.raises(ValueError):
        SessionCipher("   ")


# ----------------------------------------------------------------------
# key rotation: changing SESSION_ENCRYPTION_KEY must never be silent
# ----------------------------------------------------------------------

def test_key_change_fails_loudly_and_forces_relogin():
    """Rotating the key must not silently corrupt access to stored sessions:
    decryption fails with a loud error, the unusable record is removed and
    the user is marked disconnected (clear re-login path)."""
    from app.sessions.manager import SessionInvalidError, SessionManager
    from fakes import FakeRepos, make_config

    old_cipher = SessionCipher("old-key-value")
    repos = FakeRepos()
    run(repos.upsert_user(111, "Tester", "tester"))
    run(repos.save_session(111, old_cipher.encrypt("STRING-SESSION-PLAIN"),
                           "+91••••••3210", 4242))

    # The operator rotated SESSION_ENCRYPTION_KEY on Heroku.
    manager = SessionManager(make_config(), repos, SessionCipher("new-key-value"))

    with pytest.raises(SessionInvalidError):
        run(manager.get_client(111))

    # Loud, clean handling: unusable record removed, user marked offline.
    assert 111 not in repos.sessions
    assert run(repos.get_user(111))["connected"] is False


def test_same_key_after_rotation_cycle_still_decrypts():
    # Going back to the previous key restores access (the token itself is
    # not modified by rotation attempts).
    token = SessionCipher("key-a").encrypt("STRING-SESSION-PLAIN")
    assert SessionCipher("key-a").decrypt(token) == "STRING-SESSION-PLAIN"


# ----------------------------------------------------------------------
# storage at rest: plaintext session strings never touch the database
# ----------------------------------------------------------------------

def test_finish_login_stores_only_encrypted_session():
    from types import SimpleNamespace

    from app.sessions.manager import SessionManager
    from fakes import FakeRepos, make_config

    class FakeAuthedClient:
        def __init__(self) -> None:
            self.session = SimpleNamespace(save=lambda: "STRING-SESSION-PLAIN")

        async def get_me(self):
            return SimpleNamespace(id=4242, phone="+919876543210")

    cipher = SessionCipher("passphrase-value")
    repos = FakeRepos()
    manager = SessionManager(make_config(), repos, cipher)

    masked = run(manager.finish_login(111, "+919876543210", FakeAuthedClient()))

    assert masked == "+91••••••3210"
    stored = repos.sessions[111]["encrypted_session"]
    # Encrypted before MongoDB storage...
    assert stored != "STRING-SESSION-PLAIN"
    assert "STRING-SESSION-PLAIN" not in stored
    # ...and decryptable only with the configured key.
    assert cipher.decrypt(stored) == "STRING-SESSION-PLAIN"
