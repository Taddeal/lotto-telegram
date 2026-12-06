"""Shared isolated SQLite fixtures for unit, concurrency, API, and bot handler tests."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

import pytest
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.database.connection import (
    create_db_engine,
    create_session_factory,
    init_db,
    write_transaction,
)
from app.database.models import Lottery, User
from app.services.lottery import create_lottery
from app.services.registration import register_or_update_user


@pytest.fixture
def make_settings(tmp_path: Path) -> Callable[..., Settings]:
    """Build isolated Settings instances backed by a temporary SQLite database."""

    def _factory(**overrides) -> Settings:
        db_path = tmp_path / overrides.pop("db_name", "test_lottery.db")
        defaults = {
            "DATABASE_URL": f"sqlite:///{db_path.as_posix()}",
            "BOT_MODE": "disabled",
            "TELEGRAM_BOT_TOKEN": None,
            "TELEGRAM_ANNOUNCEMENT_CHANNEL_ID": "@test_lottery_channel",
            "ADMIN_IDS": [999001],
            "ADMIN_API_KEY": "test-admin-api-key",
            "SMS_WEBHOOK_TOKEN": "shorttok",
            "ALLOWED_SMS_SENDERS": ["127"],
            "TELEBIRR_MERCHANT_PHONE": "0911223344",
            "TELEBIRR_MERCHANT_NAME": "Taddeal Store",
            "TELEBIRR_EXPECTED_RECEIVER_NAME": None,
            "WINNER_HASH_SALT": "test-winner-salt",
            "ORDER_EXPIRY_MINUTES": 10,
            "ADMIN_REVIEW_EXPIRY_MINUTES": 120,
            "LATE_PAYMENT_RECLAIM_MINUTES": 60,
            "MAX_PENDING_ORDERS_PER_USER": 2,
            "SEED_DEMO_LOTTERY": False,
        }
        defaults.update(overrides)
        return Settings(**defaults)

    return _factory


@pytest.fixture
def test_settings(make_settings: Callable[..., Settings]) -> Settings:
    """Default test Settings."""
    return make_settings()


@pytest.fixture
def db_engine(test_settings: Settings) -> Engine:
    """Initialized SQLite engine disposed after test completion."""
    engine = create_db_engine(test_settings.DATABASE_URL)
    init_db(engine)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def session_factory(db_engine: Engine) -> sessionmaker[Session]:
    """SQLAlchemy session factory bound to isolated test DB."""
    return create_session_factory(db_engine)


@pytest.fixture
def create_test_user(session_factory: sessionmaker[Session]) -> Callable[..., User]:
    """Helper fixture to insert a user with optional verified phone number."""

    def _create(
        telegram_user_id: int,
        *,
        username: str | None = None,
        first_name: str | None = "Player",
        last_name: str | None = None,
        phone_number: str | None = "+251912344462",
    ) -> User:
        with session_factory() as session:
            with write_transaction(session):
                user = register_or_update_user(
                    session,
                    telegram_user_id=telegram_user_id,
                    username=username,
                    first_name=first_name,
                    last_name=last_name,
                )
                user.phone_number = phone_number
                session.flush()
                session.expunge(user)
                return user

    return _create


@pytest.fixture
def create_test_lottery(session_factory: sessionmaker[Session]) -> Callable[..., Lottery]:
    """Helper fixture to insert an open (or draft) lottery with pricing and prize."""

    def _create(
        *,
        title: str = "Weekend Jackpot",
        capacity: int = 25,
        ticket_price_minor: int = 5000,
        prize_amount_minor: int = 100_000,
        prize_description: str = "ETB 1,000.00 Cash",
        max_tickets_per_user: int | None = 5,
        auto_draw_on_full: bool = True,
        open_immediately: bool = True,
    ) -> Lottery:
        with session_factory() as session:
            with write_transaction(session):
                lottery = create_lottery(
                    session,
                    title=title,
                    prize_description=prize_description,
                    prize_amount_minor=prize_amount_minor,
                    ticket_price_minor=ticket_price_minor,
                    capacity=capacity,
                    max_tickets_per_user=max_tickets_per_user,
                    auto_draw_on_full=auto_draw_on_full,
                    created_by_telegram_id=999001,
                    open_immediately=open_immediately,
                )
                session.flush()
                session.expunge(lottery)
                return lottery

    return _create
