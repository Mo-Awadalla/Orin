"""Exercise the app/worker startup path with the packaged PostgreSQL driver."""

import pytest

from orin.app import create_app
from orin.app.extensions import db


@pytest.mark.parametrize("database_url", [
    None,
    "postgresql://postgres:postgres@db:5432/orin",
    "postgresql+psycopg2://postgres:postgres@db:5432/orin",
])
def test_app_initializes_postgresql_without_connecting(monkeypatch, database_url):
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.setenv("FLASK_ENV", "")
    monkeypatch.setenv("AUTO_CREATE_DB", "0")
    if database_url is None:
        monkeypatch.delenv("DATABASE_URL", raising=False)
    else:
        monkeypatch.setenv("DATABASE_URL", database_url)

    app = create_app()
    with app.app_context():
        try:
            assert db.engine.dialect.driver == "psycopg2"
            assert db.engine.dialect.dbapi.__name__ == "psycopg2"
        finally:
            db.engine.dispose()
