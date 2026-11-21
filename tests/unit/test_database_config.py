"""Database URLs must select the PostgreSQL driver installed in the image."""

import pytest
from flask import Flask

from orin.app.config_loader import init_app_config


def _configured_app(monkeypatch, database_url):
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.setenv("FLASK_ENV", "")
    if database_url is None:
        monkeypatch.delenv("DATABASE_URL", raising=False)
    else:
        monkeypatch.setenv("DATABASE_URL", database_url)
    app = Flask(__name__)
    init_app_config(app)
    return app


def test_postgresql_url_keeps_credentials_and_query(monkeypatch):
    suffix = "user:p%40ss%2Fword@[::1]:5432/documents?sslmode=require&application_name=worker"
    app = _configured_app(monkeypatch, "postgresql://" + suffix)
    assert app.config["SQLALCHEMY_DATABASE_URI"] == "postgresql+psycopg2://" + suffix


@pytest.mark.parametrize("database_url", [
    "postgresql+psycopg2://user:password@db/documents?sslmode=require",
    "postgresql+psycopg://user:password@db/documents",
    "postgresql+pg8000://user:password@db/documents",
    "sqlite:///orin.db",
    "sqlite:///:memory:",
])
def test_explicit_drivers_and_other_databases_are_preserved(monkeypatch, database_url):
    app = _configured_app(monkeypatch, database_url)
    assert app.config["SQLALCHEMY_DATABASE_URI"] == database_url
