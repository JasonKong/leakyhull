import pytest

from shop.app import create_app
from shop.config import Settings, load_settings


def test_defaults() -> None:
    assert load_settings({}) == Settings()


def test_reads_every_variable() -> None:
    settings = load_settings(
        {
            "LEAKYHULL_DATABASE_URL": "postgresql+psycopg://u@h/db",
            "LEAKYHULL_ADMIN_TOKEN": "t",
            "LEAKYHULL_ENVIRONMENT": "demo",
            "LEAKYHULL_RELEASE": "abc1234",
            "LEAKYHULL_SIGNALS_ENABLED": "true",
            "LEAKYHULL_SIGNALS_URL": "http://localhost:8080/api/signals",
            "LEAKYHULL_SIGNALS_TOKEN": "s",
        }
    )
    assert settings == Settings(
        database_url="postgresql+psycopg://u@h/db",
        admin_token="t",
        environment="demo",
        release="abc1234",
        signals_enabled=True,
        signals_url="http://localhost:8080/api/signals",
        signals_token="s",
    )


@pytest.mark.parametrize("value", ["", "false", "0", "no"])
def test_signals_flag_is_off_unless_truthy(value: str) -> None:
    assert load_settings({"LEAKYHULL_SIGNALS_ENABLED": value}).signals_enabled is False


def test_app_refuses_to_start_without_admin_token() -> None:
    with pytest.raises(RuntimeError, match="LEAKYHULL_ADMIN_TOKEN"):
        create_app(Settings(database_url="postgresql+psycopg://u@h/db"))


def test_app_refuses_to_start_without_database_url() -> None:
    with pytest.raises(RuntimeError, match="LEAKYHULL_DATABASE_URL"):
        create_app(Settings(admin_token="t"))


def test_app_builds_its_own_database_from_settings() -> None:
    app = create_app(Settings(admin_token="t", database_url="postgresql+psycopg://u@localhost/db"))
    assert app.state.db.engine.pool.size() == 5
