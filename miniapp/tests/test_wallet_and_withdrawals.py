"""Tests for wallet ledger, minimum 500 Br withdrawal reserves, manual reviews, and concurrency."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import select

from app.database.connection import write_transaction
from app.database.models import User, WalletLedgerTx
from app.services.exceptions import (
    InsufficientBalanceError,
    InvalidStateError,
    ValidationError,
)
from app.services.registration import lock_user
from app.services.wallet import (
    approve_deposit_manually,
    approve_withdrawal_manually,
    create_screenshot_deposit,
    create_withdrawal_request,
    debit_user_wallet_locked,
    reject_withdrawal_manually,
)


def test_withdrawal_500_min_reserve_approve_and_reject(
    session_factory, test_settings, create_test_user
):
    u = create_test_user(2001, main_balance_minor=120_000)

    with session_factory() as session:
        with write_transaction(session):
            # Below configured 500 Br (50,000 minor) fails
            with pytest.raises(ValidationError):
                create_withdrawal_request(
                    session, settings=test_settings, user_id=u.id, amount_minor=40_000
                )

            # Request 500 Br moves main -> reserved
            wd1, user_after = create_withdrawal_request(
                session, settings=test_settings, user_id=u.id, amount_minor=50_000
            )
            assert user_after.main_balance_minor == 70_000
            assert user_after.reserved_balance_minor == 50_000
            wd1_id = wd1.id

            # Request another 600 Br
            wd2, user_after2 = create_withdrawal_request(
                session, settings=test_settings, user_id=u.id, amount_minor=60_000
            )
            assert user_after2.main_balance_minor == 10_000
            assert user_after2.reserved_balance_minor == 110_000
            wd2_id = wd2.id

            # Approve wd1 clears reserved
            paid_wd, user_paid = approve_withdrawal_manually(
                session,
                withdrawal_id=wd1_id,
                admin_telegram_id=999001,
                payout_tx_ref="PAYOUT01",
            )
            assert paid_wd.status == "paid"
            assert user_paid.reserved_balance_minor == 60_000
            assert user_paid.main_balance_minor == 10_000

            with pytest.raises(InvalidStateError):
                approve_withdrawal_manually(
                    session, withdrawal_id=wd1_id, admin_telegram_id=999001
                )

            # Reject wd2 returns reserved -> main
            rej_wd, user_rej = reject_withdrawal_manually(
                session,
                withdrawal_id=wd2_id,
                admin_telegram_id=999001,
                review_note="Invalid account",
            )
            assert rej_wd.status == "rejected"
            assert user_rej.reserved_balance_minor == 0
            assert user_rej.main_balance_minor == 70_000


def test_screenshot_deposit_manual_approval(session_factory, create_test_user):
    u = create_test_user(2002, main_balance_minor=0)

    with session_factory() as session:
        with write_transaction(session):
            dep = create_screenshot_deposit(
                session,
                user_id=u.id,
                screenshot_file_id="tg_photo_1",
                expected_amount_minor=25_000,
            )
            dep_id = dep.id

    with session_factory() as session:
        with write_transaction(session):
            approved, buyer = approve_deposit_manually(
                session,
                deposit_id=dep_id,
                amount_minor=25_000,
                admin_telegram_id=999001,
            )
            assert approved.status == "approved"
            assert buyer.main_balance_minor == 25_000


def test_concurrent_wallet_debits_never_overdraw(session_factory, create_test_user):
    u = create_test_user(2003, main_balance_minor=5000)

    def _try_debit(_idx: int) -> str:
        try:
            with session_factory() as session:
                with write_transaction(session):
                    locked = lock_user(session, u.id)
                    debit_user_wallet_locked(
                        session,
                        user=locked,
                        amount_minor=1000,
                        tx_type="ticket_purchase",
                    )
                    return "ok"
        except InsufficientBalanceError:
            return "insufficient"

    with ThreadPoolExecutor(max_workers=10) as pool:
        outcomes = list(pool.map(_try_debit, range(10)))

    assert outcomes.count("ok") == 5
    assert outcomes.count("insufficient") == 5

    with session_factory() as session:
        db_user = session.scalar(select(User).where(User.id == u.id))
        assert db_user is not None
        assert db_user.main_balance_minor == 0
        txs = session.scalars(
            select(WalletLedgerTx).where(WalletLedgerTx.user_id == u.id)
        ).all()
        assert len(txs) == 5
