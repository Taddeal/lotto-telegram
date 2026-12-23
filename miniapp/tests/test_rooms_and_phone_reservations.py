"""Tests for room lifecycle, balance-checked purchases, and 10-min admin phone reservations."""

from __future__ import annotations

from datetime import timedelta

import pytest

from app.database.connection import write_transaction
from app.database.models import utcnow
from app.services.exceptions import (
    InsufficientBalanceError,
    InvalidStateError,
    PhoneRequiredError,
    TicketLimitExceededError,
    TicketReservedError,
)
from app.services.rooms import (
    accept_phone_reservation,
    buy_room_tickets,
    create_phone_reservation,
    release_phone_reservation,
    reverify_phone_reservation,
    serialize_room,
)


def test_buy_validates_phone_balance_and_leaves_numbers_unlocked_on_shortfall(
    session_factory, create_test_user, create_test_room
):
    unverified = create_test_user(3001, phone_number=None, main_balance_minor=5000)
    low_bal = create_test_user(3002, phone_number="+251911003002", main_balance_minor=1500)
    funded = create_test_user(3003, phone_number="+251911003003", main_balance_minor=5000)
    room = create_test_room(capacity=10, stake_minor=1000, max_picks_per_user=3)

    with session_factory() as session:
        with write_transaction(session):
            with pytest.raises(PhoneRequiredError):
                buy_room_tickets(
                    session, room_id=room.id, user_id=unverified.id, numbers=[1]
                )

            with pytest.raises(InsufficientBalanceError) as exc_info:
                buy_room_tickets(
                    session, room_id=room.id, user_id=low_bal.id, numbers=[1, 2]
                )
            assert exc_info.value.shortfall_minor == 500

            # Insufficient balance must NOT lock #1 or #2; funded user can buy them immediately!
            updated_room, tickets, updated_user = buy_room_tickets(
                session, room_id=room.id, user_id=funded.id, numbers=[1, 2]
            )
            assert [t.ticket_number for t in tickets] == [1, 2]
            assert updated_user.main_balance_minor == 3000
            assert updated_room.tickets_sold == 2

            with pytest.raises(TicketLimitExceededError):
                buy_room_tickets(
                    session, room_id=room.id, user_id=funded.id, numbers=[3, 4]
                )


def test_admin_phone_reservation_accepted_reverify_and_10min_auto_release(
    session_factory, test_settings, create_test_user, create_test_room
):
    player = create_test_user(3004, phone_number="+251911003004", main_balance_minor=10_000)
    room = create_test_room(capacity=20, stake_minor=1000)
    t0 = utcnow()

    with session_factory() as session:
        with write_transaction(session):
            # 1) Payment Accepted -> immediately sold
            res_ok, issued, _ = create_phone_reservation(
                session,
                settings=test_settings,
                room_id=room.id,
                numbers=[5],
                buyer_name="Abebe",
                buyer_phone="0911223344",
                payment_accepted=True,
                admin_telegram_id=999001,
                now=t0,
            )
            assert res_ok.status == "accepted"
            assert [t.ticket_number for t in issued] == [5]

            # 2) Payment Not Accepted -> 10 min hold blocking regular buyers
            res_hold, held_tickets, _ = create_phone_reservation(
                session,
                settings=test_settings,
                room_id=room.id,
                numbers=[6, 7],
                buyer_name="Chaltu",
                buyer_phone="0911556677",
                payment_accepted=False,
                admin_telegram_id=999001,
                now=t0,
            )
            assert res_hold.status == "pending_payment"
            assert held_tickets == []
            hold_id = res_hold.id

            with pytest.raises(TicketReservedError):
                buy_room_tickets(
                    session, room_id=room.id, user_id=player.id, numbers=[6], now=t0
                )

            # Admin re-verifies at minute 8 -> extends hold to minute 18
            reverified = reverify_phone_reservation(
                session,
                settings=test_settings,
                reservation_id=hold_id,
                admin_telegram_id=999001,
                now=t0 + timedelta(minutes=8),
            )
            assert reverified.reverify_count == 1

            # Still reserved at minute 15
            board_15 = serialize_room(
                session,
                reverified and session.get(type(room), room.id),
                now=t0 + timedelta(minutes=15),
            )
            assert 6 in board_15["reserved_numbers"]

            # Past minute 18 without another verify -> auto-releases #6 and #7!
            board_19 = serialize_room(
                session,
                session.get(type(room), room.id),
                now=t0 + timedelta(minutes=19),
            )
            assert board_19["reserved_numbers"] == []

            with pytest.raises(InvalidStateError):
                accept_phone_reservation(
                    session,
                    reservation_id=hold_id,
                    admin_telegram_id=999001,
                    now=t0 + timedelta(minutes=19),
                )

            # Regular buyer can now buy #6
            _, bought, _ = buy_room_tickets(
                session,
                room_id=room.id,
                user_id=player.id,
                numbers=[6],
                now=t0 + timedelta(minutes=19),
            )
            assert [t.ticket_number for t in bought] == [6]

            # Test immediate accept & release flows
            res_hold2, _, _ = create_phone_reservation(
                session,
                settings=test_settings,
                room_id=room.id,
                numbers=[8],
                buyer_name="Dawit",
                buyer_phone=None,
                payment_accepted=False,
                admin_telegram_id=999001,
                now=t0 + timedelta(minutes=20),
            )
            accepted2, tickets2, _ = accept_phone_reservation(
                session,
                reservation_id=res_hold2.id,
                admin_telegram_id=999001,
                now=t0 + timedelta(minutes=22),
            )
            assert accepted2.status == "accepted"
            assert [t.ticket_number for t in tickets2] == [8]

            res_hold3, _, _ = create_phone_reservation(
                session,
                settings=test_settings,
                room_id=room.id,
                numbers=[9],
                buyer_name="Eden",
                buyer_phone=None,
                payment_accepted=False,
                admin_telegram_id=999001,
                now=t0 + timedelta(minutes=22),
            )
            released3 = release_phone_reservation(
                session,
                reservation_id=res_hold3.id,
                admin_telegram_id=999001,
                now=t0 + timedelta(minutes=23),
            )
            assert released3.status == "released"
