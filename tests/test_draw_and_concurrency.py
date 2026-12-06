"""Concurrency, cryptographic SHA-256 draw proof, exactly-once draw, and optional Postgres tests."""

from __future__ import annotations

import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import func, select

from app.database.connection import (
    create_db_engine,
    create_session_factory,
    init_db,
    write_transaction,
)
from app.database.models import Draw, Lottery, Ticket
from app.services.draw import close_and_maybe_draw_if_full, execute_draw_locked
from app.services.exceptions import (
    DomainError,
    DrawAlreadyExecutedError,
    LotteryClosedError,
    TicketAlreadyTakenError,
)
from app.services.lottery import create_lottery, lock_lottery
from app.services.registration import register_or_update_user
from app.services.tickets import issue_ticket_in_transaction


def test_auto_draw_and_sha256_proof(
    session_factory, test_settings, create_test_user, create_test_lottery
):
    u1 = create_test_user(301, phone_number="+251911000301")
    u2 = create_test_user(302, phone_number="+251911000302")
    lot = create_test_lottery(capacity=2, auto_draw_on_full=True)

    with session_factory() as session:
        with write_transaction(session):
            locked = lock_lottery(session, lot.id)
            issue_ticket_in_transaction(session, lottery=locked, user=u1, requested_number=2)
            assert close_and_maybe_draw_if_full(
                session,
                lottery=locked,
                actor_telegram_id=u1.telegram_user_id,
                actor_type="user",
                settings=test_settings,
            ) is None

            issue_ticket_in_transaction(session, lottery=locked, user=u2, requested_number=1)
            draw_res = close_and_maybe_draw_if_full(
                session,
                lottery=locked,
                actor_telegram_id=u2.telegram_user_id,
                actor_type="user",
                settings=test_settings,
            )
            assert draw_res is not None
            assert locked.status == "drawn"

            # Verify canonical JSON + SHA-256 matches frozen entries exactly.
            recomputed = hashlib.sha256(
                draw_res.draw.frozen_entries_json.encode("utf-8")
            ).hexdigest()
            assert recomputed == draw_res.draw.entries_sha256
            entries = json.loads(draw_res.draw.frozen_entries_json)
            assert len(entries) == 2
            assert draw_res.draw.winning_ticket_number in {1, 2}

    # Exactly-once guarantee
    with session_factory() as session:
        with write_transaction(session):
            locked = lock_lottery(session, lot.id)
            with pytest.raises(DrawAlreadyExecutedError):
                execute_draw_locked(
                    session,
                    lottery=locked,
                    actor_telegram_id=999001,
                    actor_type="admin",
                    settings=test_settings,
                )


def test_manual_draw_mode_closes_without_drawing(
    session_factory, test_settings, create_test_user, create_test_lottery
):
    u1 = create_test_user(401, phone_number="+251911000401")
    lot = create_test_lottery(capacity=1, auto_draw_on_full=False)

    with session_factory() as session:
        with write_transaction(session):
            locked = lock_lottery(session, lot.id)
            issue_ticket_in_transaction(session, lottery=locked, user=u1, requested_number=1)
            res = close_and_maybe_draw_if_full(
                session,
                lottery=locked,
                actor_telegram_id=u1.telegram_user_id,
                actor_type="user",
                settings=test_settings,
            )
            assert res is None
            assert locked.status == "closed"

    with session_factory() as session:
        with write_transaction(session):
            locked = lock_lottery(session, lot.id)
            draw_res = execute_draw_locked(
                session,
                lottery=locked,
                actor_telegram_id=999001,
                actor_type="admin",
                settings=test_settings,
            )
            assert draw_res.draw.winning_ticket_number == 1
            assert locked.status == "drawn"


def test_sqlite_10_thread_concurrent_issuance_and_auto_draw(
    session_factory, test_settings, create_test_user, create_test_lottery
):
    users = [
        create_test_user(1000 + i, phone_number=f"+25191100100{i}")
        for i in range(10)
    ]
    lot = create_test_lottery(capacity=10, max_tickets_per_user=1, auto_draw_on_full=True)

    def _worker(idx: int) -> tuple[int, bool]:
        user = users[idx]
        with session_factory() as session:
            with write_transaction(session):
                locked = lock_lottery(session, lot.id)
                ticket = issue_ticket_in_transaction(
                    session, lottery=locked, user=user, requested_number=None
                )
                draw_res = close_and_maybe_draw_if_full(
                    session,
                    lottery=locked,
                    actor_telegram_id=user.telegram_user_id,
                    actor_type="user",
                    settings=test_settings,
                )
                return ticket.ticket_number, draw_res is not None

    with ThreadPoolExecutor(max_workers=10) as pool:
        results = list(pool.map(_worker, range(10)))

    assigned_numbers = [num for num, _ in results]
    draw_triggers = [triggered for _, triggered in results if triggered]
    assert sorted(assigned_numbers) == list(range(1, 11))
    assert len(draw_triggers) == 1

    with session_factory() as session:
        assert session.scalar(select(func.count(Draw.id)).where(Draw.lottery_id == lot.id)) == 1
        db_lot = session.scalar(select(Lottery).where(Lottery.id == lot.id))
        assert db_lot is not None
        assert db_lot.tickets_assigned == 10
        assert db_lot.status == "drawn"


def test_sqlite_10_thread_same_number_contention_race(
    session_factory, create_test_user, create_test_lottery
):
    users = [
        create_test_user(2000 + i, phone_number=f"+25191100200{i}")
        for i in range(10)
    ]
    lot = create_test_lottery(capacity=10, max_tickets_per_user=1)

    def _try_pick_7(idx: int) -> str:
        user = users[idx]
        try:
            with session_factory() as session:
                with write_transaction(session):
                    locked = lock_lottery(session, lot.id)
                    issue_ticket_in_transaction(
                        session, lottery=locked, user=user, requested_number=7
                    )
                    return "ok"
        except (TicketAlreadyTakenError, LotteryClosedError):
            return "conflict"

    with ThreadPoolExecutor(max_workers=10) as pool:
        outcomes = list(pool.map(_try_pick_7, range(10)))

    assert outcomes.count("ok") == 1
    assert outcomes.count("conflict") == 9


@pytest.mark.skipif(
    not os.getenv("TEST_POSTGRES_URL"),
    reason="Set TEST_POSTGRES_URL to run PostgreSQL row-lock concurrency integration test.",
)
def test_postgres_concurrent_issuance(test_settings):
    pg_url = os.environ["TEST_POSTGRES_URL"]
    engine = create_db_engine(pg_url)
    init_db(engine)
    sf = create_session_factory(engine)
    try:
        with sf() as session:
            with write_transaction(session):
                lot = create_lottery(
                    session,
                    title="PG Concurrency Test",
                    ticket_price_minor=5000,
                    prize_amount_minor=50_000,
                    capacity=10,
                    max_tickets_per_user=1,
                    auto_draw_on_full=True,
                    created_by_telegram_id=999001,
                    open_immediately=True,
                )
                lot_id = lot.id
                user_ids = []
                for i in range(10):
                    u = register_or_update_user(
                        session, telegram_user_id=90000 + i, username=f"pg{i}"
                    )
                    u.phone_number = f"+25191109000{i}"
                    session.flush()
                    user_ids.append(u.id)

        def _pg_worker(user_id: int) -> int:
            with sf() as session:
                with write_transaction(session):
                    locked = lock_lottery(session, lot_id)
                    u = session.scalar(
                        select(Ticket).where(False)
                    )  # type check placeholder
                    from app.database.models import User

                    user = session.scalar(select(User).where(User.id == user_id))
                    assert user is not None
                    t = issue_ticket_in_transaction(session, lottery=locked, user=user)
                    close_and_maybe_draw_if_full(
                        session,
                        lottery=locked,
                        actor_telegram_id=user.telegram_user_id,
                        actor_type="user",
                        settings=test_settings,
                    )
                    return t.ticket_number

        with ThreadPoolExecutor(max_workers=10) as pool:
            nums = list(pool.map(_pg_worker, user_ids))
        assert sorted(nums) == list(range(1, 11))
    finally:
        engine.dispose()
