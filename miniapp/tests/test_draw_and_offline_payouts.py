"""Tests for admin-entered winning numbers, offline payouts, and YouTube/Telegram video evidence."""

from __future__ import annotations

import pytest

from app.database.connection import write_transaction
from app.services.draw import (
    attach_draw_video,
    execute_admin_draw,
    extract_youtube_embed_id,
    mark_offline_ticket_paid,
)
from app.services.exceptions import ValidationError
from app.services.rooms import buy_room_tickets, create_phone_reservation


def test_youtube_id_extraction():
    assert extract_youtube_embed_id("https://www.youtube.com/watch?v=dQw4w9WgXcQ") == "dQw4w9WgXcQ"
    assert extract_youtube_embed_id("https://youtu.be/dQw4w9WgXcQ") == "dQw4w9WgXcQ"
    assert extract_youtube_embed_id("https://youtube.com/shorts/dQw4w9WgXcQ") == "dQw4w9WgXcQ"
    assert extract_youtube_embed_id("https://cdn.example.com/draw.mp4") is None


def test_admin_draw_credits_wallet_and_flags_offline_payout_needed(
    session_factory, test_settings, create_test_user, create_test_room
):
    u1 = create_test_user(4001, username="winner1", main_balance_minor=5000)
    u2 = create_test_user(4002, username="loser2", main_balance_minor=5000)
    room = create_test_room(
        capacity=10,
        stake_minor=1000,
        prize_tiers=[
            {"rank": 1, "amount_minor": 25_000},
            {"rank": 2, "amount_minor": 15_000},
        ],
    )

    with session_factory() as session:
        with write_transaction(session):
            buy_room_tickets(session, room_id=room.id, user_id=u1.id, numbers=[3])
            buy_room_tickets(session, room_id=room.id, user_id=u2.id, numbers=[4])
            create_phone_reservation(
                session,
                settings=test_settings,
                room_id=room.id,
                numbers=[7],
                buyer_name="Phone Winner",
                buyer_phone="0911778899",
                payment_accepted=True,
                admin_telegram_id=999001,
            )

            # Unsold ticket rejected
            with pytest.raises(ValidationError):
                execute_admin_draw(
                    session,
                    settings=test_settings,
                    room_id=room.id,
                    winning_assignments=[
                        {"rank": 1, "ticket_number": 9},
                        {"rank": 2, "ticket_number": 3},
                    ],
                    admin_telegram_id=999001,
                )

            # Valid draw: Rank #1 = Wallet user #3 (250 Br), Rank #2 = Phone buyer #7 (150 Br)
            outcome = execute_admin_draw(
                session,
                settings=test_settings,
                room_id=room.id,
                winning_assignments=[
                    {"rank": 1, "ticket_number": 3},
                    {"rank": 2, "ticket_number": 7},
                ],
                admin_telegram_id=999001,
                video_url="https://youtu.be/dQw4w9WgXcQ",
            )
            assert outcome.room.status == "drawn"
            assert outcome.winner_records[0]["payout_status"] == "credited_wallet"
            assert outcome.winner_records[1]["payout_status"] == "offline_payout_needed"
            offline_ticket_id = outcome.winner_records[1]["ticket_id"]

            # Wallet winner balance updated (5000 - 1000 + 25000 = 29000)
            from sqlalchemy import select
            from app.database.models import Ticket, User

            db_u1 = session.scalar(select(User).where(User.id == u1.id))
            db_u2_ticket = session.scalar(
                select(Ticket).where(Ticket.room_id == room.id, Ticket.ticket_number == 4)
            )
            assert db_u1 is not None and db_u1.main_balance_minor == 29_000
            assert db_u2_ticket is not None and db_u2_ticket.status == "lost"

            # Mark offline phone winner paid
            paid_ticket = mark_offline_ticket_paid(
                session, ticket_id=offline_ticket_id, admin_telegram_id=999001
            )
            assert paid_ticket.payout_status == "offline_paid"

            # Update/replace video link afterward
            updated_room = attach_draw_video(
                session,
                room_id=room.id,
                admin_telegram_id=999001,
                video_url="https://www.youtube.com/watch?v=abc123XYZ",
            )
            assert updated_room.video_url == "https://www.youtube.com/watch?v=abc123XYZ"
