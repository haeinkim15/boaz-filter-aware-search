from os import environ

from sqlalchemy import create_engine
from sqlalchemy.engine import URL, Engine, make_url


def database_url() -> URL | None:
    value = environ.get("DATABASE_URL")
    if not value:
        return None
    url = make_url(value)
    if url.drivername not in {"postgresql", "postgresql+psycopg"}:
        raise ValueError("DATABASE_URL must use postgresql or postgresql+psycopg.")
    return url.set(drivername="postgresql+psycopg")


def open_engine(url: URL) -> Engine:
    return create_engine(url, pool_pre_ping=True, connect_args={"connect_timeout": 5})
