"""Database engine, session factory, SQLite BEGIN IMMEDIATE lock, and Neon PgBouncer support."""

from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.database.models import Base

_LOCK_REGISTRY_GUARD = threading.Lock()
_SQLITE_WRITE_LOCKS: dict[int, threading.RLock] = {}
_SQLITE_TX_MODE = threading.local()


def _get_sqlite_lock(engine: Engine) -> threading.RLock:
    key = id(engine)
    with _LOCK_REGISTRY_GUARD:
        lock = _SQLITE_WRITE_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _SQLITE_WRITE_LOCKS[key] = lock
        return lock


def is_sqlite_engine(engine: Engine) -> bool:
    """Return True when engine uses SQLite."""
    return engine.dialect.name == "sqlite"


def create_db_engine(database_url: str) -> Engine:
    """Create configured SQLAlchemy engine for SQLite or PostgreSQL."""
    if database_url.startswith("sqlite"):
        is_memory = ":memory:" in database_url
        kwargs: dict = {
            "connect_args": {"check_same_thread": False, "timeout": 30},
            "future": True,
        }
        if is_memory:
            kwargs["poolclass"] = StaticPool
        engine = create_engine(database_url, **kwargs)

        @event.listens_for(engine, "connect")
        def _on_sqlite_connect(dbapi_connection, _connection_record) -> None:
            dbapi_connection.isolation_level = None
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA busy_timeout=5000")
            if not is_memory:
                cursor.execute("PRAGMA journal_mode=WAL")
                cursor.execute("PRAGMA synchronous=NORMAL")
            cursor.close()

        @event.listens_for(engine, "begin")
        def _on_sqlite_begin(conn) -> None:
            mode = getattr(_SQLITE_TX_MODE, "mode", "BEGIN")
            conn.exec_driver_sql(mode)

        return engine

    pg_connect_args: dict = {}
    if "postgresql+psycopg" in database_url and "-pooler" in database_url:
        pg_connect_args["prepare_threshold"] = None

    return create_engine(
        database_url,
        connect_args=pg_connect_args,
        pool_pre_ping=True,
        pool_recycle=300,
        future=True,
    )


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Create SQLAlchemy session factory."""
    return sessionmaker(
        bind=engine,
        autoflush=False,
        expire_on_commit=False,
        future=True,
    )


@contextmanager
def write_transaction(session: Session) -> Iterator[Session]:
    """Execute atomic write transaction with SQLite BEGIN IMMEDIATE serialization."""
    engine = session.get_bind()
    if is_sqlite_engine(engine):
        lock = _get_sqlite_lock(engine)
        with lock:
            if session.in_transaction():
                yield session
                return
            prev_mode = getattr(_SQLITE_TX_MODE, "mode", "BEGIN")
            _SQLITE_TX_MODE.mode = "BEGIN IMMEDIATE"
            try:
                with session.begin():
                    _SQLITE_TX_MODE.mode = prev_mode
                    yield session
            finally:
                _SQLITE_TX_MODE.mode = prev_mode
        return

    if session.in_transaction():
        yield session
        return

    with session.begin():
        yield session


def init_db(engine: Engine) -> None:
    """Create all schema tables if not present."""
    Base.metadata.create_all(engine)
