"""Tests for user registration, phone verification, E.164 normalization, mask matching, and winner privacy."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.database.connection import write_transaction
from app.database.models import AuditEvent
from app.services.exceptions import AuthorizationError, ValidationError
from app.services.registration import (
    format_winner_public_display,
    match_ethiopian_phone_mask,
    normalize_phone_e164,
    register_or_update_user,
    update_user_phone,
)


def test_register_or_update_user_idempotent(session_factory):
    with session_factory() as session:
        with write_transaction(session):
            u1 = register_or_update_user(
                session,
                telegram_user_id=1001,
                username="zekaryas",
                first_name="Zekaryas",
            )
            uid = u1.id

    with session_factory() as session:
        with write_transaction(session):
            u2 = register_or_update_user(
                session,
                telegram_user_id=1001,
                username="zekaryas_new",
                first_name="Zekaryas",
                last_name="F",
            )
            assert u2.id == uid
            assert u2.username == "zekaryas_new"
            assert u2.last_name == "F"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("0912344462", "+251912344462"),
        ("0712344462", "+251712344462"),
        ("912344462", "+251912344462"),
        ("251912344462", "+251912344462"),
        ("+251 91-234-4462", "+251912344462"),
        ("00251912344462", "+251912344462"),
        ("+14155552671", "+14155552671"),
    ],
)
def test_normalize_phone_e164_valid(raw: str, expected: str):
    assert normalize_phone_e164(raw) == expected


@pytest.mark.parametrize("raw", ["", "123", "abc", "+0123456789"])
def test_normalize_phone_e164_invalid(raw: str):
    with pytest.raises(ValidationError):
        normalize_phone_e164(raw)


def test_update_user_phone_rejects_spoofed_contact(session_factory):
    with pytest.raises(AuthorizationError):
        update_user_phone(
            session_factory,
            actor_telegram_id=1111,
            contact_user_id=2222,
            raw_phone="0912344462",
        )

    with session_factory() as session:
        spoof_event = session.scalar(
            select(AuditEvent).where(AuditEvent.event_type == "phone_spoof_attempt")
        )
        assert spoof_event is not None
        assert spoof_event.actor_telegram_id == 1111


def test_update_user_phone_accepts_own_contact(session_factory):
    user = update_user_phone(
        session_factory,
        actor_telegram_id=1111,
        contact_user_id=1111,
        raw_phone="0912344462",
        username="zekaryas",
    )
    assert user.phone_number == "+251912344462"


def test_ethiopian_phone_mask_matching():
    assert match_ethiopian_phone_mask("+251912344462", "2519****4462") is True
    assert match_ethiopian_phone_mask("+251912344462", "09****4462") is True
    assert match_ethiopian_phone_mask("+251712344462", "2517****4462") is True
    assert match_ethiopian_phone_mask("+251712344462", "2519****4462") is False
    assert match_ethiopian_phone_mask("+251912349999", "2519****4462") is False
    assert match_ethiopian_phone_mask("+14155552671", "2519****2671") is False


def test_winner_public_display_privacy(create_test_user):
    with_uname = create_test_user(5001, username="lucky_player", phone_number="+251911000001")
    without_uname = create_test_user(
        5002, username=None, first_name="SecretName", phone_number="+251911000002"
    )

    assert format_winner_public_display(with_uname, 1, "salt") == "@lucky_player"
    masked = format_winner_public_display(without_uname, 1, "salt")
    assert masked.startswith("Participant #")
    assert len(masked) == len("Participant #") + 8
    assert "5002" not in masked
    assert "SecretName" not in masked
    assert "0911" not in masked
    # Salted per lottery_id so same user gets a different alias across lotteries.
    assert masked != format_winner_public_display(without_uname, 2, "salt")
