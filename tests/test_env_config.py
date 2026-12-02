"""Environment configuration tests: required vars, invalid values and the
optional OWNER_ID / LOGGER_ID handling (fail-closed)."""
from __future__ import annotations

import pytest

import app.config as config_module
from app.config import Config, ConfigError

# Every environment variable the config layer reads.
CONFIG_VARS = [
    "BOT_TOKEN", "API_ID", "API_HASH", "MONGO_URI", "SESSION_ENCRYPTION_KEY",
    "OWNER_ID", "LOGGER_ID", "PROTECT_CUSTOM_EMOJI", "POLL_UPDATES",
    "PORT", "DB_NAME",
]

REQUIRED = {
    "BOT_TOKEN": "123:abc",
    "API_ID": "12345",
    "API_HASH": "0123456789abcdef0123456789abcdef",
    "MONGO_URI": "mongodb+srv://user:pass@cluster.example/test",
    "SESSION_ENCRYPTION_KEY": "unit-test-passphrase",
}


@pytest.fixture
def clean_env(monkeypatch):
    """Deterministic environment: no .env loading, no leftover vars."""
    monkeypatch.setattr(config_module, "_load_dotenv_if_present", lambda: None)
    for name in CONFIG_VARS:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def build_env(clean_env, **extra):
    for name, value in REQUIRED.items():
        clean_env.setenv(name, value)
    for name, value in extra.items():
        clean_env.setenv(name, str(value))


# ----------------------------------------------------------------------
# required variables
# ----------------------------------------------------------------------

@pytest.mark.parametrize("missing", sorted(REQUIRED))
def test_missing_required_variable_raises_config_error(clean_env, missing):
    build_env(clean_env)
    clean_env.delenv(missing)
    with pytest.raises(ConfigError) as excinfo:
        Config.from_env()
    assert missing in str(excinfo.value)


def test_missing_api_id_reported_by_name(clean_env):
    build_env(clean_env)
    clean_env.delenv("API_ID")
    with pytest.raises(ConfigError) as excinfo:
        Config.from_env()
    assert "API_ID" in str(excinfo.value)


def test_invalid_api_id_is_a_config_error(clean_env):
    build_env(clean_env)
    clean_env.setenv("API_ID", "not-a-number")
    with pytest.raises(ConfigError):
        Config.from_env()


def test_valid_environment_parses(clean_env):
    build_env(clean_env)
    config = Config.from_env()
    assert config.BOT_TOKEN == "123:abc"
    assert config.API_ID == 12345
    assert config.PROTECT_CUSTOM_EMOJI is True   # default ON
    assert config.POLL_UPDATES is True           # default: polling process


# ----------------------------------------------------------------------
# OWNER_ID: optional, fail-closed
# ----------------------------------------------------------------------

def test_owner_id_unset_means_disabled(clean_env):
    build_env(clean_env)
    config = Config.from_env()
    assert config.OWNER_ID is None


def test_owner_id_valid_value_is_parsed(clean_env):
    build_env(clean_env, OWNER_ID="987654321")
    config = Config.from_env()
    assert config.OWNER_ID == 987654321


def test_owner_id_invalid_value_is_rejected_safely(clean_env):
    # A typo must never grant owner access to a wrong id nor crash the bot:
    # the value is discarded (fail-closed) with a loud warning.
    build_env(clean_env, OWNER_ID="owner-not-a-number")
    config = Config.from_env()
    assert config.OWNER_ID is None


def test_owner_id_empty_value_means_disabled(clean_env):
    build_env(clean_env, OWNER_ID="   ")
    config = Config.from_env()
    assert config.OWNER_ID is None


# ----------------------------------------------------------------------
# LOGGER_ID: optional, group ids may be negative
# ----------------------------------------------------------------------

def test_logger_id_unset_means_disabled(clean_env):
    build_env(clean_env)
    config = Config.from_env()
    assert config.LOGGER_ID is None


def test_logger_id_negative_group_id_is_parsed(clean_env):
    build_env(clean_env, LOGGER_ID="-1001234567890")
    config = Config.from_env()
    assert config.LOGGER_ID == -1001234567890


def test_logger_id_invalid_value_is_rejected_safely(clean_env):
    build_env(clean_env, LOGGER_ID="@logger-group")
    config = Config.from_env()
    assert config.LOGGER_ID is None


# ----------------------------------------------------------------------
# other optional switches
# ----------------------------------------------------------------------

@pytest.mark.parametrize("raw", ["0", "false", "False", "no", "off"])
def test_protect_custom_emoji_can_be_disabled(clean_env, raw):
    build_env(clean_env, PROTECT_CUSTOM_EMOJI=raw)
    assert Config.from_env().PROTECT_CUSTOM_EMOJI is False


def test_protect_custom_emoji_stays_on_by_default(clean_env):
    build_env(clean_env)
    assert Config.from_env().PROTECT_CUSTOM_EMOJI is True


def test_poll_updates_env_toggle(clean_env):
    build_env(clean_env, POLL_UPDATES="0")
    assert Config.from_env().POLL_UPDATES is False


def test_no_credentials_are_hardcoded():
    """No-hardcode rule: the config module must contain no literal token- or
    connection-string-shaped credentials (regex based, not string equality)."""
    import inspect
    import re

    source = inspect.getsource(config_module)
    # Bot token shape: <digits>:<35-char base64url secret>
    assert not re.search(r"\d{8,12}:[A-Za-z0-9_-]{30,}", source), \
        "token-shaped literal found in config.py"
    # MongoDB connection strings with embedded credentials.
    assert "mongodb+srv://" not in source and "mongodb://" not in source, \
        "connection-string literal found in config.py"
    # Hardcoded owner/logger ids (assignment of a numeric literal).
    assert not re.search(r"OWNER_ID\s*=\s*-?\d+", source), \
        "hardcoded OWNER_ID found in config.py"
    assert not re.search(r"LOGGER_ID\s*=\s*-?\d+", source), \
        "hardcoded LOGGER_ID found in config.py"
