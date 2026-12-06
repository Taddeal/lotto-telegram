"""Tests for unified orders, phone gate, reservation TTL, anti-hoarding, and manual admin review."""

from __future__ import annotations

from datetime import timedelta

import pytest

from app.database.connection import write_transaction
from app.database.models import ensure_utc, utcnow
from app.services.exceptions import (
    OrderExpiredError,
    PhoneRequiredError,
    TicketLimitExceededError,
    TicketReservedError,
)
from app.services.lottery import get_lottery_board
from app.services.orders import (
    approve_order_manually,
    cancel_order,
    create_order,
    expire_stale_orders,
    reject_order_manually,
    submit_order_screenshot,
)


def test_order_requires_verified_phone(
    session_factory, test_settings, create_test_user, create_test_lottery
):
    u = create_test_user(501, phone_number=None)
    lot = create_test_lottery(ticket_price_minor=5000)

    with session_factory() as session:
        with write_transaction(session):
            with pytest.raises(PhoneRequiredError):
                create_order(
                    session,
                    settings=test_settings,
                    lottery_id=lot.id,
                    user_id=u.id,
                    numbers=[1],
                )


def test_multi_number_order_no_self_collision_and_manual_approve(
    session_factory, test_settings, create_test_user, create_test_lottery
):
    u1 = create_test_user(502, phone_number="+251912344462")
    u2 = create_test_user(503, phone_number="+251912340000")
    lot = create_test_lottery(
        capacity=10,
        ticket_price_minor=5000,
        max_tickets_per_user=3,
    )

    with session_factory() as session:
        with write_transaction(session):
            order, outcome = create_order(
                session,
                settings=test_settings,
                lottery_id=lot.id,
                user_id=u1.id,
                numbers=[2, 4, 6],
            )
            assert outcome is None
            assert order.total_amount_minor == 15_000
            assert order.status == "pending"
            order_id = order.id

            # Other user cannot reserve a number held by u1.
            with pytest.raises(TicketReservedError):
                create_order(
                    session,
                    settings=test_settings,
                    lottery_id=lot.id,
                    user_id=u2.id,
                    numbers=[4],
                )

    with session_factory() as session:
        board = get_lottery_board(session, lot.id, test_settings)
        assert board["reserved_numbers"] == [2, 4, 6]

    # Submit screenshot extends TTL and moves to pending_admin_review.
    with session_factory() as session:
        with write_transaction(session):
            updated = submit_order_screenshot(
                session,
                settings=test_settings,
                order_id=order_id,
                user_id=u1.id,
                file_id="photo-file-id-1",
                file_type="photo",
                caption="Telebirr receipt",
            )
            assert updated.status == "pending_admin_review"
            assert ensure_utc(updated.expires_at) > utcnow() + timedelta(minutes=60)

    # Admin manually approves: must NOT self-collide against u1's own hold or max_tickets=3.
    with session_factory() as session:
        with write_transaction(session):
            confirm_outcome = approve_order_manually(
                session,
                settings=test_settings,
                order_id=order_id,
                admin_telegram_id=999001,
                review_note="Verified receipt",
            )
            assert [t.ticket_number for t in confirm_outcome.tickets] == [2, 4, 6]
            assert confirm_outcome.order.status == "confirmed"


def test_order_expiry_cancel_reject_and_pending_cap(
    session_factory, test_settings, create_test_user, create_test_lottery
):
    u = create_test_user(504, phone_number="+251911555555")
    lot = create_test_lottery(
        capacity=25, ticket_price_minor=5000, max_tickets_per_user=None
    )
    t0 = utcnow()

    with session_factory() as session:
        with write_transaction(session):
            o1, _ = create_order(
                session,
                settings=test_settings,
                lottery_id=lot.id,
                user_id=u.id,
                numbers=[1],
                now=t0,
            )
            o2, _ = create_order(
                session,
                settings=test_settings,
                lottery_id=lot.id,
                user_id=u.id,
                numbers=[2],
                now=t0,
            )
            # 3rd simultaneous pending order blocked by MAX_PENDING_ORDERS_PER_USER=2.
            with pytest.raises(TicketLimitExceededError):
                create_order(
                    session,
                    settings=test_settings,
                    lottery_id=lot.id,
                    user_id=u.id,
                    numbers=[3],
                    now=t0,
                )

            # Cancel o2 frees slot for new order.
            cancelled = cancel_order(session, order_id=o2.id, user_id=u.id, now=t0)
            assert cancelled.status == "cancelled"

            o3, _ = create_order(
                session,
                settings=test_settings,
                lottery_id=lot.id,
                user_id=u.id,
                numbers=[3],
                now=t0,
            )
            rejected = reject_order_manually(
                session,
                order_id=o3.id,
                admin_telegram_id=999001,
                review_note="Bad screenshot",
                now=t0,
            )
            assert rejected.status == "rejected"

            # Advance time past 10-minute TTL -> o1 expires and releases #1.
            after_expiry = t0 + timedelta(minutes=11)
            expired_count = expire_stale_orders(
                session, lottery_id=lot.id, now=after_expiry
            )
            assert expired_count == 1

            with pytest.raises(OrderExpiredError):
                submit_order_screenshot(
                    session,
                    settings=test_settings,
                    order_id=o1.id,
                    user_id=u.id,
                    file_id="late-pic",
                    file_type="photo",
                    now=after_expiry,
                )

            board = get_lottery_board(session, lot.id, test_settings, now=after_expiry)
            assert board["reserved_numbers"] == []
