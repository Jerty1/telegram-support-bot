import pytest

from support_bot.config import Settings
from tests.test_handlers import TEST_TOKEN


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("support_bot.config.load_dotenv", lambda: None)
    monkeypatch.setenv("BOT_TOKEN", TEST_TOKEN)
    monkeypatch.setenv("OPERATOR_IDS", "5000000001,5000000002,5000000001")
    monkeypatch.delenv("DATABASE_URL", raising=False)


def test_settings_deduplicate_ids_and_default_to_sqlite():
    config = Settings.from_env()
    assert config.operator_ids == frozenset({5000000001, 5000000002})
    assert config.database_url == "sqlite+aiosqlite:///data/support.db"
    assert TEST_TOKEN not in repr(config)


@pytest.mark.parametrize("value", ["", "-1", "abc", "123,", "0", "1.5"])
def test_invalid_operator_list(monkeypatch, value):
    monkeypatch.setenv("OPERATOR_IDS", value)
    with pytest.raises(ValueError, match="OPERATOR_IDS"):
        Settings.from_env()


def test_invalid_token_does_not_leak_secret(monkeypatch):
    monkeypatch.setenv("BOT_TOKEN", "invalid-private-value")
    with pytest.raises(ValueError) as error:
        Settings.from_env()
    assert "invalid-private-value" not in str(error.value)


@pytest.mark.parametrize("url", ["postgresql://user:password@db/test", "broken-url"])
def test_invalid_database_url_does_not_leak_password(monkeypatch, url):
    monkeypatch.setenv("DATABASE_URL", url)
    with pytest.raises(ValueError) as error:
        Settings.from_env()
    assert "password" not in str(error.value)


def test_postgres_configuration(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://user:pass@db/test")
    config = Settings.from_env()
    assert config.database_url.startswith("postgresql+asyncpg://")
    assert "pass@" not in repr(config)
