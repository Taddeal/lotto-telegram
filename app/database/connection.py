"""Database engine, session management, SQLite write serialization, and schema init."""

from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import Engine, create_engine, event, inspect, text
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
    """Return True when the engine dialect is SQLite."""
    return engine.dialect.name == "sqlite"


def create_db_engine(database_url: str) -> Engine:
    """Create a configured SQLAlchemy engine for PostgreSQL or SQLite."""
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
            # Explicit BEGIN handling avoids pysqlite implicit transaction mismatches.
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
        # Neon's -pooler runs PgBouncer in transaction pooling mode; disable psycopg prepared statements.
        pg_connect_args["prepare_threshold"] = None

    return create_engine(
        database_url,
        connect_args=pg_connect_args,
        pool_pre_ping=True,
        pool_recycle=300,
        future=True,
    )


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Create configured SQLAlchemy session factory."""
    return sessionmaker(
        bind=engine,
        autoflush=False,
        expire_on_commit=False,
        future=True,
    )


@contextmanager
def write_transaction(session: Session) -> Iterator[Session]:
    """Execute an atomic write transaction with dialect-appropriate write locking.

    On SQLite, serializes writers across threads via a per-engine RLock and begins
    transactions with BEGIN IMMEDIATE to prevent WAL snapshot upgrade SQLITE_BUSY errors.
    On PostgreSQL, starts/joins a transaction where queries use SELECT ... FOR UPDATE.
    """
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


def _ensure_additive_columns(engine: Engine) -> None:
    """Safely add new columns to pre-existing tables without destructive alters."""
    inspector = inspect(engine)
    existing_tables = set(inspector.get_table_names())

    additive_specs: dict[str, list[tuple[str, str]]] = {
        "users": [
            ("phone_number", "VARCHAR(32)"),
        ],
        "lotteries": [
            ("prize_amount_minor", "INTEGER NOT NULL DEFAULT 0"),
            ("ticket_price_minor", "INTEGER NOT NULL DEFAULT 0"),
            ("currency", "VARCHAR(8) NOT NULL DEFAULT 'ETB'"),
            ("auto_draw_on_full", "BOOLEAN NOT NULL DEFAULT 1"),
        ],
        "tickets": [
            ("order_id", "INTEGER"),
        ],
        "lottery_orders": [
            ("currency", "VARCHAR(8) NOT NULL DEFAULT 'ETB'"),
            ("payment_method", "VARCHAR(32) NOT NULL DEFAULT 'telebirr_sms'"),
            ("claimed_tx_ref", "VARCHAR(64)"),
            ("verified_tx_ref", "VARCHAR(64)"),
            ("screenshot_file_id", "VARCHAR(256)"),
            ("screenshot_file_type", "VARCHAR(32)"),
            ("screenshot_caption", "TEXT"),
            ("screenshot_submitted_at", "TIMESTAMP"),
            ("confirmed_by", "VARCHAR(64)"),
            ("reviewed_by_telegram_id", "BIGINT"),
            ("review_note", "TEXT"),
            ("reviewed_at", "TIMESTAMP"),
        ],
    }

    with engine.begin() as conn:
        for table_name, columns in additive_specs.items():
            if table_name not in existing_tables:
                continue
            current_cols = {col["name"] for col in inspector.get_columns(table_name)}
            for col_name, col_ddl in columns:
                if col_name not in current_cols:
                    ddl = col_ddl
                    if not is_sqlite_engine(engine):
                        ddl = ddl.replace("DEFAULT 1", "DEFAULT TRUE")
                    conn.execute(
                        text(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {ddl}")
                    )


def init_db(engine: Engine) -> None:
    """Create missing tables and apply safe additive column upgrades."""
    Base.metadata.create_all(engine)
    _ensure_additive_columns(engine)
