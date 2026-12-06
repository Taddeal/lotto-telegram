"""Tests for lottery creation, pricing/prize, admin auth, lifecycle, and ticket limits."""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from app.database.connection import write_transaction
from app.database.models import AuditEvent, Lottery
from app.services.exceptions import (
    AuthorizationError,
    LotteryClosedError,
    TicketAlreadyTakenError,
    TicketLimitExceededError,
)
from app.services.lottery import (
    close_lottery,
    create_lottery,
    ensure_demo_lottery,
    lock_lottery,
    open_lottery,
    require_admin,
)
from app.services.tickets import issue_ticket_in_transaction


def test_demo_lottery_seeding_idempotent(make_settings, session_factory, db_engine):
    cfg = make_settings(SEED_DEMO_LOTTERY=True)
    first = ensure_demo_lottery(session_factory, cfg)
    second = ensure_demo_lottery(session_factory, cfg)
    assert first is not None
    assert second is None
    with session_factory() as session:
        assert session.scalar(select(func.count(Lottery.id))) == 1


def test_require_admin_audits_unauthorized_independently(session_factory, test_settings):
    require_admin(session_factory, 999001, test_settings, action="test_ok")
    with pytest.raises(AuthorizationError):
        require_admin(session_factory, 888888, test_settings, action="admin_draw")

    with session_factory() as session:
        event = session.scalar(
            select(AuditEvent).where(
                AuditEvent.event_type == "unauthorized_admin_attempt",
                AuditEvent.actor_telegram_id == 888888,
            )
        )
        assert event is not None


def test_lottery_pricing_and_lifecycle(session_factory):
    with session_factory() as session:
        with write_transaction(session):
            lot = create_lottery(
                session,
                title="Grand ETB Draw",
                ticket_price_minor=5000,
                prize_amount_minor=100_000,
                prize_description="ETB 1,000 Cash",
                capacity=10,
                max_tickets_per_user=2,
                created_by_telegram_id=999001,
                open_immediately=False,
            )
            assert lot.status == "draft"
            assert lot.ticket_price_minor == 5000
            assert lot.prize_amount_minor == 100_000
            lot_id = lot.id

    with session_factory() as session:
        with write_transaction(session):
            opened = open_lottery(session, lottery_id=lot_id, actor_telegram_id=999001)
            assert opened.status == "open"
            closed = close_lottery(session, lottery_id=lot_id, actor_telegram_id=999001)
            assert closed.status == "closed"
            reopened = open_lottery(session, lottery_id=lot_id, actor_telegram_id=999001)
            assert reopened.status == "open"


def test_ticket_limits_and_number_collisions(
    session_factory, test_settings, create_test_user, create_test_lottery
):
    u1 = create_test_user(101, phone_number="+251911000101")
    u2 = create_test_user(102, phone_number="+251911000102")
    lot = create_test_lottery(capacity=5, max_tickets_per_user=1)

    with session_factory() as session:
        with write_transaction(session):
            locked = lock_lottery(session, lot.id)
            t1 = issue_ticket_in_transaction(
                session, lottery=locked, user=u1, requested_number=3
            )
            assert t1.ticket_number == 3

            with pytest.raises(TicketLimitExceededError):
                issue_ticket_in_transaction(
                    session, lottery=locked, user=u1, requested_number=4
                )

            with pytest.raises(TicketAlreadyTakenError):
                issue_ticket_in_transaction(
                    session, lottery=locked, user=u2, requested_number=3
                )

            t2 = issue_ticket_in_transaction(
                session, lottery=locked, user=u2, requested_number=None
            )
            assert t2.ticket_number == 1


def test_drawn_lottery_cannot_reopen(
    session_factory, test_settings, create_test_user, create_test_lottery
):
    from app.services.draw import execute_draw_locked

    u1 = create_test_user(201, phone_number="+251911000201")
    lot = create_test_lottery(capacity=2, max_tickets_per_user=1)
    with session_factory() as session:
        with write_transaction(session):
            locked = lock_lottery(session, lot.id)
            issue_ticket_in_transaction(session, lottery=locked, user=u1, requested_number=1)
            execute_draw_locked(
                session,
                lottery=locked,
                actor_telegram_id=999001,
                actor_type="admin",
                settings=test_settings,
            )

    with session_factory() as session:
        with write_transaction(session):
            with pytest.raises(LotteryClosedError):
                open_lottery(session, lottery_id=lot.id, actor_telegram_id=999001)
