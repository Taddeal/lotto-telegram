"""Isolated per-test SQLite fixtures and Telegram WebApp initData signer."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from pathlib import Path
from typing import Callable
from urllib.parse import urlencode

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
from app.database.models import Room, User
from app.services.registration import register_or_update_user
from app.services.rooms import create_room

TEST_BOT_TOKEN = "999999:TEST_MINIAPP_BOT_TOKEN"


def build_init_data(
    telegram_user_id: int,
    *,
    username: str | None = "player1",
    first_name: str = "Player",
    last_name: str | None = None,
    bot_token: str = TEST_BOT_TOKEN,
    auth_date: int | None = None,
) -> str:
    """Create a valid HMAC-SHA256 signed Telegram WebApp initData query string."""
    user_payload = json.dumps(
        {
            "id": telegram_user_id,
            "username": username,
            "first_name": first_name,
            "last_name": last_name,
        },
        separators=(",", ":"),
    )
    fields = {
        "auth_date": str(auth_date if auth_date is not None else int(time.time())),
        "query_id": "AAHdF6IQAAAAAN0XohDhrOrc",
        "user": user_payload,
    }
    data_check_string = "\n".join(
        f"{k}={v}" for k, v in sorted(fields.items(), key=lambda kv: kv[0])
    )
    secret_key = hmac.new(
        b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256
    ).digest()
    signature = hmac.new(
        secret_key, data_check_string.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    fields["hash"] = signature
    return urlencode(fields)


@pytest.fixture
def make_settings(tmp_path: Path) -> Callable[..., Settings]:
    """Create isolated Mini App Settings backed by a temporary SQLite DB."""

    def _factory(**overrides) -> Settings:
        db_path = tmp_path / overrides.pop("db_name", "miniapp_test.db")
        defaults = {
            "DATABASE_URL": f"sqlite:///{db_path.as_posix()}",
            "BOT_MODE": "disabled",
            "TELEGRAM_BOT_TOKEN": TEST_BOT_TOKEN,
            "TELEGRAM_ANNOUNCEMENT_CHANNEL_ID": "@test_miniapp_channel",
            "MINIAPP_URL": "https://miniapp.example.com",
            "ADMIN_IDS": [999001],
            "ADMIN_API_KEY": "test-admin-key",
            "SMS_WEBHOOK_TOKEN": "shorttok",
            "ALLOWED_SMS_SENDERS": ["127"],
            "TELEBIRR_MERCHANT_PHONE": "0911223344",
            "TELEBIRR_MERCHANT_NAME": "Taddeal Store",
            "WINNER_HASH_SALT": "test-salt",
            "MIN_WITHDRAWAL_MINOR": 50_000,
            "PHONE_RESERVATION_EXPIRY_MINUTES": 10,
            "INIT_DATA_MAX_AGE_SECONDS": 86_400,
        }
        defaults.update(overrides)
        return Settings(**defaults)

    return _factory


@pytest.fixture
def test_settings(make_settings: Callable[..., Settings]) -> Settings:
    return make_settings()


@pytest.fixture
def db_engine(test_settings: Settings) -> Engine:
    engine = create_db_engine(test_settings.DATABASE_URL)
    init_db(engine)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def session_factory(db_engine: Engine) -> sessionmaker[Session]:
    return create_session_factory(db_engine)


@pytest.fixture
def create_test_user(session_factory: sessionmaker[Session]) -> Callable[..., User]:
    def _create(
        telegram_user_id: int,
        *,
        username: str | None = None,
        first_name: str | None = "Player",
        phone_number: str | None = "+251912344462",
        main_balance_minor: int = 0,
    ) -> User:
        with session_factory() as session:
            with write_transaction(session):
                user = register_or_update_user(
                    session,
                    telegram_user_id=telegram_user_id,
                    username=username,
                    first_name=first_name,
                )
                user.phone_number = phone_number
                user.main_balance_minor = main_balance_minor
                session.flush()
                session.expunge(user)
                return user

    return _create


@pytest.fixture
def create_test_room(session_factory: sessionmaker[Session]) -> Callable[..., Room]:
    def _create(
        *,
        title: str = "Quick 50 Jar",
        capacity: int = 50,
        stake_minor: int = 1000,
        prize_tiers: list[dict[str, int]] | None = None,
        max_picks_per_user: int | None = 3,
        duration_minutes: int | None = 30,
        open_immediately: bool = True,
    ) -> Room:
        tiers = prize_tiers or [
            {"rank": 1, "amount_minor": 25_000},
            {"rank": 2, "amount_minor": 15_000},
        ]
        with session_factory() as session:
            with write_transaction(session):
                room = create_room(
                    session,
                    title=title,
                    capacity=capacity,
                    stake_minor=stake_minor,
                    prize_tiers=tiers,
                    max_picks_per_user=max_picks_per_user,
                    duration_minutes=duration_minutes,
                    created_by_telegram_id=999001,
                    open_immediately=open_immediately,
                )
                session.flush()
                session.expunge(room)
                return room

    return _create
