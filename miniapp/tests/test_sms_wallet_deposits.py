"""Tests for Telebirr 127 SMS auto-crediting flexible wallet deposits and Two-Way Tx ID claims."""

from __future__ import annotations

from sqlalchemy import select

from app.database.connection import write_transaction
from app.database.models import SmsTransaction, User
from app.services.sms import process_incoming_sms
from app.services.wallet import claim_deposit_tx_ref

SAMPLE_TELEBIRR_SMS = (
    "Dear Taddeal \n"
    "You have received ETB 250.00 from Zekaryas Fantahun(2519****4462)  on 02/12/2026 20:23:20. "
    "Your transaction number is MINIAPP250. Your current E-Money Account balance is ETB 618.77.\n"
    "Thank you for using telebirr\n"
    "Ethio telecom"
)


def test_sms_auto_credits_flexible_wallet_amount_and_deduplicates(
    session_factory, test_settings, create_test_user
):
    u = create_test_user(5001, phone_number="+251912344462", main_balance_minor=1000)

    res1 = process_incoming_sms(
        session_factory,
        test_settings,
        sender="127",
        text=SAMPLE_TELEBIRR_SMS,
        sim="sim2",
        sent_stamp_ms=1796512849000,
        received_stamp_ms=1796512850565,
    )
    assert res1.outcome == "matched"
    assert res1.amount_minor == 25_000
    assert res1.new_balance_minor == 26_000

    res2 = process_incoming_sms(
        session_factory, test_settings, sender="127", text=SAMPLE_TELEBIRR_SMS
    )
    assert res2.outcome == "duplicate"

    with session_factory() as session:
        db_user = session.scalar(select(User).where(User.id == u.id))
        assert db_user is not None and db_user.main_balance_minor == 26_000


def test_sms_collision_and_two_way_tx_claim_both_directions(
    session_factory, test_settings, create_test_user
):
    u1 = create_test_user(5002, phone_number="+251911114462", main_balance_minor=0)
    u2 = create_test_user(5003, phone_number="+251922224462", main_balance_minor=0)

    # Direction 1: SMS arrives first, ambiguous across ****4462 -> u1 claims Tx ID
    r_ambig = process_incoming_sms(
        session_factory, test_settings, sender="127", text=SAMPLE_TELEBIRR_SMS
    )
    assert r_ambig.outcome == "ambiguous"

    with session_factory() as session:
        with write_transaction(session):
            dep, sms = claim_deposit_tx_ref(
                session, user_id=u1.id, raw_tx_ref="miniapp250"
            )
            assert sms is not None
            assert dep.status == "approved"
            assert dep.credited_amount_minor == 25_000

    # Direction 2: u2 claims Tx ID first (paid from friend's phone), then SMS arrives
    with session_factory() as session:
        with write_transaction(session):
            dep2, sms2 = claim_deposit_tx_ref(
                session, user_id=u2.id, raw_tx_ref="FRIENDTX99"
            )
            assert sms2 is None
            assert dep2.status == "pending_tx"

    friend_sms = SAMPLE_TELEBIRR_SMS.replace("MINIAPP250", "FRIENDTX99").replace(
        "2519****4462", "2519****9999"
    )
    r_match = process_incoming_sms(
        session_factory, test_settings, sender="127", text=friend_sms
    )
    assert r_match.outcome == "matched"
    assert r_match.credited_user_id == u2.id
    assert r_match.new_balance_minor == 25_000

    # Ignored non-127 sender stores nothing in SmsTransaction
    r_ignored = process_incoming_sms(
        session_factory,
        test_settings,
        sender="+251911130947",
        text="Dkg ,gh \u12A0\u12A8586 686",
    )
    assert r_ignored.outcome == "ignored_sender"
    with session_factory() as session:
        assert session.scalar(
            select(SmsTransaction).where(SmsTransaction.sender == "+251911130947")
        ) is None
