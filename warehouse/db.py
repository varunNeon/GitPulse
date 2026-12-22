import os
import time

import psycopg2
from dotenv import load_dotenv
from sqlalchemy import create_engine, event
from sqlalchemy.engine import URL

from common.logging_config import get_logger


load_dotenv()
logger = get_logger(__name__)

REQUIRED_DB_VARS = ["DB_HOST", "DB_PORT", "DB_NAME", "DB_USER", "DB_PASSWORD"]


def _get_db_settings():
    settings = {key: os.getenv(key) for key in REQUIRED_DB_VARS}
    missing = [key for key, value in settings.items() if not value]
    if missing:
        missing_str = ", ".join(missing)
        raise RuntimeError(f"Missing required database environment variables: {missing_str}")
    return settings


def get_database_url():
    settings = _get_db_settings()
    return URL.create(
        "postgresql",
        settings["DB_USER"],
        settings["DB_PASSWORD"],
        settings["DB_HOST"],
        int(settings["DB_PORT"]),
        settings["DB_NAME"],
    ).render_as_string(hide_password=False)


def _connect_with_retry(dialect, cargs, cparams, attempts):
    """Retry only the transient Supavisor authentication timeout, before SQL runs."""
    for attempt in range(1, attempts + 1):
        try:
            return dialect.connect(*cargs, **cparams)
        except psycopg2.OperationalError as exc:
            message = str(exc).lower()
            transient = (
                "eauthquery" in message and "auth_query secret check timed out" in message
            )
            if not transient or attempt == attempts:
                raise
            delay = 15 * 2 ** (attempt - 1)
            logger.warning(
                "Supavisor authentication timed out (attempt %s/%s); retrying in %ss.",
                attempt,
                attempts,
                delay,
            )
            time.sleep(delay)


def get_engine():
    connection_string = get_database_url()
    connect_args = {"connect_timeout": int(os.getenv("DB_CONNECT_TIMEOUT", "10"))}
    sslmode = os.getenv("DB_SSLMODE")
    if sslmode:
        connect_args["sslmode"] = sslmode

    attempts = int(os.getenv("DB_CONNECT_ATTEMPTS", "1"))
    if not 1 <= attempts <= 5:
        raise ValueError("DB_CONNECT_ATTEMPTS must be between 1 and 5.")

    engine = create_engine(
        connection_string,
        pool_pre_ping=True,
        pool_recycle=int(os.getenv("DB_POOL_RECYCLE", "1800")),
        pool_size=int(os.getenv("DB_POOL_SIZE", "5")),
        max_overflow=int(os.getenv("DB_MAX_OVERFLOW", "10")),
        connect_args=connect_args,
    )

    if attempts > 1:
        @event.listens_for(engine, "do_connect")
        def connect_with_retry(dialect, conn_rec, cargs, cparams):
            return _connect_with_retry(dialect, cargs, cparams, attempts)

    return engine


def test_connection():
    try:
        engine = get_engine()
        with engine.connect():
            logger.info("Database connection successful.")
    except Exception:
        logger.exception("Database connection failed.")
        raise


if __name__ == "__main__":
    test_connection()
