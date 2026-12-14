import pytest
from pydantic import ValidationError
from sqlalchemy.pool import QueuePool

from app.core.config import Settings, get_settings
from app.db.session import get_engine, get_session_factory


def test_default_pool_settings_cover_concurrent_workers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("RRM_DB_POOL_SIZE", raising=False)
    monkeypatch.delenv("RRM_DB_MAX_OVERFLOW", raising=False)
    monkeypatch.delenv("RRM_DB_POOL_TIMEOUT", raising=False)

    settings = Settings(_env_file=None)

    assert settings.db_pool_size == 20
    assert settings.db_max_overflow == 30
    assert settings.db_pool_timeout == 30.0
    assert settings.db_pool_size + settings.db_max_overflow >= 40


def test_pool_settings_can_be_overridden_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RRM_DB_POOL_SIZE", "25")
    monkeypatch.setenv("RRM_DB_MAX_OVERFLOW", "35")
    monkeypatch.setenv("RRM_DB_POOL_TIMEOUT", "15.5")

    settings = Settings(_env_file=None)

    assert settings.db_pool_size == 25
    assert settings.db_max_overflow == 35
    assert settings.db_pool_timeout == 15.5


@pytest.mark.parametrize(
    ("env_name", "invalid_value"),
    [
        ("RRM_DB_POOL_SIZE", "0"),
        ("RRM_DB_POOL_SIZE", "-5"),
        ("RRM_DB_MAX_OVERFLOW", "-1"),
        ("RRM_DB_POOL_TIMEOUT", "0"),
        ("RRM_DB_POOL_TIMEOUT", "-10"),
    ],
)
def test_pool_settings_reject_invalid_values(
    monkeypatch: pytest.MonkeyPatch, env_name: str, invalid_value: str
) -> None:
    monkeypatch.setenv(env_name, invalid_value)

    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_get_engine_applies_configured_queue_pool_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RRM_DB_POOL_SIZE", "18")
    monkeypatch.setenv("RRM_DB_MAX_OVERFLOW", "22")
    monkeypatch.setenv("RRM_DB_POOL_TIMEOUT", "12")

    get_settings.cache_clear()
    get_engine.cache_clear()
    get_session_factory.cache_clear()
    try:
        engine = get_engine()
        pool = engine.pool
        assert isinstance(pool, QueuePool)
        assert pool.size() == 18
        assert pool._max_overflow == 22
        assert pool._timeout == 12.0
        engine.dispose()
    finally:
        monkeypatch.delenv("RRM_DB_POOL_SIZE", raising=False)
        monkeypatch.delenv("RRM_DB_MAX_OVERFLOW", raising=False)
        monkeypatch.delenv("RRM_DB_POOL_TIMEOUT", raising=False)
        get_settings.cache_clear()
        get_engine.cache_clear()
        get_session_factory.cache_clear()
