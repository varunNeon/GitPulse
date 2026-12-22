from unittest.mock import Mock

import psycopg2
import pytest
from sqlalchemy.engine import make_url

from warehouse import db
from warehouse.db import get_database_url


def test_get_database_url_encodes_reserved_characters(monkeypatch):
    monkeypatch.setenv("DB_HOST", "db.example.com")
    monkeypatch.setenv("DB_PORT", "5432")
    monkeypatch.setenv("DB_NAME", "gitpulse")
    monkeypatch.setenv("DB_USER", "tenant/user")
    monkeypatch.setenv("DB_PASSWORD", "pa:ss/word?x#y")

    parsed = make_url(get_database_url())

    assert parsed.drivername == "postgresql"
    assert parsed.username == "tenant/user"
    assert parsed.password == "pa:ss/word?x#y"
    assert parsed.host == "db.example.com"
    assert parsed.port == 5432
    assert parsed.database == "gitpulse"


def test_get_database_url_raises_for_missing_required_vars(monkeypatch):
    monkeypatch.delenv("DB_HOST", raising=False)
    monkeypatch.delenv("DB_PORT", raising=False)
    monkeypatch.delenv("DB_NAME", raising=False)
    monkeypatch.delenv("DB_USER", raising=False)
    monkeypatch.delenv("DB_PASSWORD", raising=False)

    with pytest.raises(RuntimeError, match="Missing required database environment variables:"):
        get_database_url()


TIMEOUT = "FATAL: (EAUTHQUERY) auth_query secret check timed out"


def test_retry_recovers_from_supavisor_timeout(monkeypatch):
    sleep = Mock()
    monkeypatch.setattr(db.time, "sleep", sleep)
    connection = object()
    dialect = Mock()
    dialect.connect.side_effect = [
        psycopg2.OperationalError(TIMEOUT),
        psycopg2.OperationalError(TIMEOUT),
        connection,
    ]

    assert db._connect_with_retry(dialect, [], {}, attempts=5) is connection
    assert dialect.connect.call_count == 3
    assert [call.args[0] for call in sleep.call_args_list] == [15, 30]


def test_retry_is_bounded(monkeypatch):
    sleep = Mock()
    monkeypatch.setattr(db.time, "sleep", sleep)
    dialect = Mock()
    dialect.connect.side_effect = psycopg2.OperationalError(TIMEOUT)

    with pytest.raises(psycopg2.OperationalError, match="secret check timed out"):
        db._connect_with_retry(dialect, [], {}, attempts=3)
    assert dialect.connect.call_count == 3
    assert sleep.call_count == 2


def test_retry_does_not_repeat_bad_credentials(monkeypatch):
    sleep = Mock()
    monkeypatch.setattr(db.time, "sleep", sleep)
    dialect = Mock()
    dialect.connect.side_effect = psycopg2.OperationalError(
        "FATAL: password authentication failed"
    )

    with pytest.raises(psycopg2.OperationalError, match="password authentication failed"):
        db._connect_with_retry(dialect, [], {}, attempts=5)
    assert dialect.connect.call_count == 1
    sleep.assert_not_called()


def test_configured_engine_retries_initial_connection(monkeypatch):
    from sqlalchemy.exc import OperationalError

    for key, value in {
        "DB_HOST": "db.example.com",
        "DB_PORT": "5432",
        "DB_NAME": "gitpulse",
        "DB_USER": "test",
        "DB_PASSWORD": "test",
        "DB_CONNECT_ATTEMPTS": "3",
    }.items():
        monkeypatch.setenv(key, value)
    sleep = Mock()
    monkeypatch.setattr(db.time, "sleep", sleep)
    engine = db.get_engine()
    connect = Mock(side_effect=[
        psycopg2.OperationalError(TIMEOUT),
        psycopg2.OperationalError("FATAL: password authentication failed"),
    ])
    monkeypatch.setattr(engine.dialect, "connect", connect)
    try:
        with pytest.raises(OperationalError, match="password authentication failed"):
            engine.connect()
        assert connect.call_count == 2
        sleep.assert_called_once_with(15)
    finally:
        engine.dispose()
