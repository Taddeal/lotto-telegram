"""Tests for Telebirr SMS parser, deduplication, exact amount, Two-Way Tx ID, collisions, and Option A late reclaim."""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select

from app.database.connection import write_transaction
from app.database.models import AuditEvent, SmsTransaction, utcnow
from app.services.lottery import get_lottery_board
from app.services.orders import claim_order_tx_ref, create_order, expire_stale_orders
from app.services.sms import parse_telebirr_credit_sms, process_incoming_sms

SAMPLE_TELEBIRR_SMS = (
    "Dear Taddeal \n"
    "You have received ETB 50.00 from Zekaryas Fantahun(2519****4462)  on 02/12/2026 20:23:20. "
    "Your transaction number is DL241J0ZDQ. Your current E-Money Account balance is ETB 618.77.\n"
    "Thank you for using telebirr\n"
    "Ethio telecom"
)


def test_parse_telebirr_sms_sample_and_comma_amount():
    parsed = parse_telebirr_credit_sms(
        sender="127",
        text=SAMPLE_TELEBIRR_SMS,
        sim="sim2",
        sent_stamp_ms=1796512849000,
        received_stamp_ms=1796512850565,
    )
    assert parsed is not None
    assert parsed.receiver_name == "Taddeal"
    assert parsed.payer_name == "Zekaryas Fantahun"
    assert parsed.payer_masked_phone == "2519****4462"
    assert parsed.amount_minor == 5000
    assert parsed.currency == "ETB"
    assert parsed.tx_number == "DL241J0ZDQ"

    comma_sms = (
        "Dear Taddeal\n"
        "You have received ETB 1,000.00 from Abebe Kebede(2517****1234) on 02/12/2026 20:23:20. "
        "Your transaction number is TX1000COMA. Your current E-Money Account balance is ETB 2,000.00."
    )
    parsed_comma = parse_telebirr_credit_sms(sender="127", text=comma_sms)
    assert parsed_comma is not None
    assert parsed_comma.amount_minor == 100_000
    assert parsed_comma.payer_masked_phone == "2517****1234"


def test_ignores_personal_sms_without_storing_text(session_factory, test_settings):
    result = process_incoming_sms(
        session_factory,
        test_settings,
        sender="+251911130947",
        text="Dkg ,gh \u12A0\u12A8586 686",
        sent_stamp_ms=1796512849000,
        received_stamp_ms=1796512850565,
        sim="sim2",
    )
    assert result.outcome == "ignored_sender"

    with session_factory() as session:
        assert session.scalars(select(SmsTransaction)).all() == []
        ev = session.scalar(
            select(AuditEvent).where(AuditEvent.event_type == "sms_ignored_sender")
        )
        assert ev is not None
        assert "Dkg" not in ev.details_json
        assert "586" not in ev.details_json


def test_ignores_non_credit_127_and_receiver_mismatch(
    make_settings, session_factory
):
    cfg = make_settings(TELEBIRR_EXPECTED_RECEIVER_NAME="Taddeal")
    non_credit = process_incoming_sms(
        session_factory,
        cfg,
        sender="127",
        text="Your verification code is 445566.",
    )
    assert non_credit.outcome == "ignored_non_credit"

    wrong_receiver_sms = SAMPLE_TELEBIRR_SMS.replace("Dear Taddeal", "Dear SomeoneElse")
    mismatch = process_incoming_sms(
        session_factory,
        cfg,
        sender="127",
        text=wrong_receiver_sms,
    )
    assert mismatch.outcome == "ignored_receiver_mismatch"


def test_sms_auto_confirms_exact_amount_and_deduplicates(
    session_factory, test_settings, create_test_user, create_test_lottery
):
    u = create_test_user(601, phone_number="+251912344462")
    lot = create_test_lottery(capacity=5, ticket_price_minor=5000, auto_draw_on_full=True)

    with session_factory() as session:
        with write_transaction(session):
            order, _ = create_order(
                session,
                settings=test_settings,
                lottery_id=lot.id,
                user_id=u.id,
                numbers=[3],
            )
            order_code = order.order_code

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
    assert res1.confirmation is not None
    assert res1.confirmation.order.order_code == order_code
    assert [t.ticket_number for t in res1.confirmation.tickets] == [3]

    # Duplicate webhook delivery must be idempotent.
    res2 = process_incoming_sms(
        session_factory,
        test_settings,
        sender="127",
        text=SAMPLE_TELEBIRR_SMS,
    )
    assert res2.outcome == "duplicate"
    assert res2.tx_number == "DL241J0ZDQ"


def test_exact_amount_enforced_mismatched_ignored(
    session_factory, test_settings, create_test_user, create_test_lottery
):
    u = create_test_user(602, phone_number="+251912344462")
    lot = create_test_lottery(capacity=5, ticket_price_minor=5000)

    with session_factory() as session:
        with write_transaction(session):
            create_order(
                session,
                settings=test_settings,
                lottery_id=lot.id,
                user_id=u.id,
                numbers=[2],
            )

    wrong_amount_sms = SAMPLE_TELEBIRR_SMS.replace("ETB 50.00", "ETB 49.00")
    res = process_incoming_sms(
        session_factory, test_settings, sender="127", text=wrong_amount_sms
    )
    assert res.outcome == "ignored_amount_mismatch"
    assert res.confirmation is None

    with session_factory() as session:
        board = get_lottery_board(session, lot.id, test_settings)
        assert board["taken_numbers"] == []


def test_phone_mask_collision_resolved_via_two_way_tx_id(
    session_factory, test_settings, create_test_user, create_test_lottery
):
    # Two distinct users share 2519****4462!
    u1 = create_test_user(603, phone_number="+251911114462")
    u2 = create_test_user(604, phone_number="+251922224462")
    lot = create_test_lottery(capacity=5, ticket_price_minor=5000)

    with session_factory() as session:
        with write_transaction(session):
            o1, _ = create_order(
                session,
                settings=test_settings,
                lottery_id=lot.id,
                user_id=u1.id,
                numbers=[1],
            )
            create_order(
                session,
                settings=test_settings,
                lottery_id=lot.id,
                user_id=u2.id,
                numbers=[2],
            )
            o1_id = o1.id

    # SMS arrives first -> collision detected -> ambiguous, neither auto-confirmed.
    sms_res = process_incoming_sms(
        session_factory, test_settings, sender="127", text=SAMPLE_TELEBIRR_SMS
    )
    assert sms_res.outcome == "ambiguous"
    assert sms_res.confirmation is None

    # User 1 enters Tx ID DL241J0ZDQ -> resolves immediately!
    with session_factory() as session:
        with write_transaction(session):
            order, outcome = claim_order_tx_ref(
                session,
                settings=test_settings,
                order_id=o1_id,
                user_id=u1.id,
                raw_tx_ref="dl241j0zdq",
            )
            assert outcome is not None
            assert order.status == "confirmed"
            assert [t.ticket_number for t in outcome.tickets] == [1]


def test_two_way_tx_claim_first_from_different_phone(
    session_factory, test_settings, create_test_user, create_test_lottery
):
    # User registered with 0911000001, but pays from friend's phone 2519****4462.
    u = create_test_user(605, phone_number="+251911000001")
    lot = create_test_lottery(capacity=5, ticket_price_minor=5000)

    with session_factory() as session:
        with write_transaction(session):
            order, _ = create_order(
                session,
                settings=test_settings,
                lottery_id=lot.id,
                user_id=u.id,
                numbers=[4],
            )
            claimed_order, outcome = claim_order_tx_ref(
                session,
                settings=test_settings,
                order_id=order.id,
                user_id=u.id,
                raw_tx_ref="DL241J0ZDQ",
            )
            assert outcome is None
            assert claimed_order.claimed_tx_ref == "DL241J0ZDQ"

    res = process_incoming_sms(
        session_factory, test_settings, sender="127", text=SAMPLE_TELEBIRR_SMS
    )
    assert res.outcome == "matched"
    assert res.confirmation is not None
    assert [t.ticket_number for t in res.confirmation.tickets] == [4]


def test_option_a_late_sms_reclaim_and_conflict(
    session_factory, test_settings, create_test_user, create_test_lottery
):
    u1 = create_test_user(606, phone_number="+251912344462")
    u2 = create_test_user(607, phone_number="+251933339999")
    lot = create_test_lottery(capacity=5, ticket_price_minor=5000)

    t0 = utcnow() - timedelta(minutes=20)
    with session_factory() as session:
        with write_transaction(session):
            o1, _ = create_order(
                session,
                settings=test_settings,
                lottery_id=lot.id,
                user_id=u1.id,
                numbers=[5],
                now=t0,
            )
            expire_stale_orders(
                session, lottery_id=lot.id, now=t0 + timedelta(minutes=11)
            )
            o1_id = o1.id

    # Number 5 is still free -> Option A auto-reclaims cleanly!
    res1 = process_incoming_sms(
        session_factory,
        test_settings,
        sender="127",
        text=SAMPLE_TELEBIRR_SMS,
        now=t0 + timedelta(minutes=15),
    )
    assert res1.outcome == "matched_reclaimed"
    assert res1.confirmation is not None
    assert res1.confirmation.reclaimed_from_expired is True
    assert [t.ticket_number for t in res1.confirmation.tickets] == [5]

    # Now test Option A conflict: u1's order expires, u2 buys #1, then u1's late SMS arrives.
    t1 = utcnow() - timedelta(minutes=20)
    with session_factory() as session:
        with write_transaction(session):
            o2, _ = create_order(
                session,
                settings=test_settings,
                lottery_id=lot.id,
                user_id=u1.id,
                numbers=[1],
                now=t1,
            )
            expire_stale_orders(
                session, lottery_id=lot.id, now=t1 + timedelta(minutes=11)
            )
            # u2 grabs #1 before u1's SMS arrives.
            create_order(
                session,
                settings=test_settings,
                lottery_id=lot.id,
                user_id=u2.id,
                numbers=[1],
                now=t1 + timedelta(minutes=12),
            )
            o2_code = o2.order_code

    late_sms = SAMPLE_TELEBIRR_SMS.replace("DL241J0ZDQ", "LATECONFLICT1")
    res2 = process_incoming_sms(
        session_factory,
        test_settings,
        sender="127",
        text=late_sms,
        now=t1 + timedelta(minutes=14),
    )
    assert res2.outcome == "late_conflict_needs_review"
    assert res2.conflict_order_code == o2_code
    assert res2.conflict_user_telegram_id == u1.telegram_user_id
