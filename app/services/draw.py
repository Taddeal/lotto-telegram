"""Cryptographically secure, exactly-once draw execution and proof generation."""

from __future__ import annotations

import hashlib
import json
import secrets
from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.database.connection import write_transaction
from app.database.models import Draw, Lottery, Ticket, User, utcnow
from app.services.exceptions import (
    DrawAlreadyExecutedError,
    LotteryClosedError,
    NoEligibleTicketsError,
    record_audit_event,
)
from app.services.registration import format_winner_public_display


@dataclass
class DrawResult:
    """Outcome of a completed lottery draw."""

    draw: Draw
    lottery: Lottery
    winner_user: User
    winning_ticket: Ticket
    winner_public_display: str


def execute_draw_locked(
    session: Session,
    *,
    lottery: Lottery,
    actor_telegram_id: Optional[int],
    actor_type: str,
    settings: Settings,
    now: Optional[datetime] = None,
) -> DrawResult:
    """Execute an exactly-once draw under an active Lottery row/write lock."""
    current_time = now or utcnow()
    existing_draw = session.scalar(select(Draw).where(Draw.lottery_id == lottery.id))
    if existing_draw is not None:
        raise DrawAlreadyExecutedError(f"Lottery #{lottery.id} has already been drawn.")
    if lottery.status not in ("open", "closed"):
        raise LotteryClosedError(
            f"Lottery #{lottery.id} cannot be drawn in status '{lottery.status}'."
        )

    tickets = session.scalars(
        select(Ticket)
        .where(Ticket.lottery_id == lottery.id, Ticket.status == "active")
        .order_by(Ticket.id.asc(), Ticket.ticket_number.asc())
    ).all()
    if not tickets:
        raise NoEligibleTicketsError(
            f"Lottery #{lottery.id} has no active tickets eligible for draw."
        )

    entries = [
        {
            "ticket_id": t.id,
            "ticket_number": t.ticket_number,
            "user_id": t.user_id,
        }
        for t in tickets
    ]
    frozen_json = json.dumps(entries, sort_keys=True, separators=(",", ":"))
    entries_sha256 = hashlib.sha256(frozen_json.encode("utf-8")).hexdigest()

    chosen_entry = secrets.choice(entries)
    winning_ticket = next(t for t in tickets if t.id == chosen_entry["ticket_id"])
    winner_user = session.scalar(select(User).where(User.id == winning_ticket.user_id))
    assert winner_user is not None

    draw = Draw(
        lottery_id=lottery.id,
        winning_ticket_id=winning_ticket.id,
        winning_ticket_number=winning_ticket.ticket_number,
        winner_user_id=winner_user.id,
        eligible_ticket_count=len(entries),
        frozen_entries_json=frozen_json,
        entries_sha256=entries_sha256,
        algorithm_version="secrets.choice-v1-sha256-canonical-json",
        announcement_sent=False,
        drawn_at=current_time,
    )
    session.add(draw)

    lottery.status = "drawn"
    lottery.closed_at = lottery.closed_at or current_time
    lottery.drawn_at = current_time
    session.flush()

    winner_public = format_winner_public_display(
        winner_user, lottery.id, settings.WINNER_HASH_SALT
    )
    record_audit_event(
        session,
        event_type="draw_completed",
        actor_type=actor_type,
        actor_telegram_id=actor_telegram_id,
        lottery_id=lottery.id,
        details={
            "draw_id": draw.id,
            "winning_ticket_number": draw.winning_ticket_number,
            "eligible_ticket_count": draw.eligible_ticket_count,
            "entries_sha256": draw.entries_sha256,
            "winner_public_display": winner_public,
        },
    )
    return DrawResult(
        draw=draw,
        lottery=lottery,
        winner_user=winner_user,
        winning_ticket=winning_ticket,
        winner_public_display=winner_public,
    )


def close_and_maybe_draw_if_full(
    session: Session,
    *,
    lottery: Lottery,
    actor_telegram_id: Optional[int],
    actor_type: str,
    settings: Settings,
    now: Optional[datetime] = None,
) -> Optional[DrawResult]:
    """Close lottery when full and immediately run draw in the same transaction if auto_draw_on_full."""
    if lottery.tickets_assigned < lottery.capacity:
        return None

    current_time = now or utcnow()
    if lottery.status == "open":
        lottery.status = "closed"
        lottery.closed_at = lottery.closed_at or current_time
        record_audit_event(
            session,
            event_type="lottery_auto_closed",
            actor_type=actor_type,
            actor_telegram_id=actor_telegram_id,
            lottery_id=lottery.id,
            details={"tickets_assigned": lottery.tickets_assigned},
        )

    if not lottery.auto_draw_on_full:
        return None

    return execute_draw_locked(
        session,
        lottery=lottery,
        actor_telegram_id=actor_telegram_id,
        actor_type=actor_type,
        settings=settings,
        now=current_time,
    )


def mark_draw_announcement_sent(
    session_factory: sessionmaker[Session], draw_id: int
) -> None:
    """Persist announcement delivery timestamp after Telegram channel post succeeds."""
    with session_factory() as session:
        with write_transaction(session):
            draw = session.scalar(select(Draw).where(Draw.id == draw_id))
            if draw is not None and not draw.announcement_sent:
                draw.announcement_sent = True
                draw.announcement_sent_at = utcnow()
