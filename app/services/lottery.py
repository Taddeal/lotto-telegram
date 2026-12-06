"""Lottery lifecycle, admin authorization, demo seeding, and public board queries."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.database.connection import is_sqlite_engine, write_transaction
from app.database.models import (
    Draw,
    Lottery,
    LotteryOrder,
    Ticket,
    User,
    ensure_utc,
    utcnow,
)
from app.services.exceptions import (
    AuthorizationError,
    LotteryClosedError,
    NotFoundError,
    ValidationError,
    format_minor_amount,
    record_audit_event,
)
from app.services.registration import format_winner_public_display


def require_admin(
    session_factory: sessionmaker[Session],
    actor_telegram_id: int,
    settings: Settings,
    *,
    action: str = "admin_action",
    lottery_id: Optional[int] = None,
) -> None:
    """Verify numeric Telegram ID is in ADMIN_IDS; audit unauthorized attempts independently."""
    if actor_telegram_id in settings.ADMIN_IDS:
        return

    with session_factory() as audit_session:
        with write_transaction(audit_session):
            record_audit_event(
                audit_session,
                event_type="unauthorized_admin_attempt",
                actor_type="user",
                actor_telegram_id=actor_telegram_id,
                lottery_id=lottery_id,
                details={"action": action},
            )
    raise AuthorizationError("You are not authorized to perform admin actions.")


def lock_lottery(session: Session, lottery_id: int) -> Lottery:
    """Fetch a Lottery row with dialect-appropriate write lock."""
    stmt = select(Lottery).where(Lottery.id == lottery_id)
    if not is_sqlite_engine(session.get_bind()):
        stmt = stmt.with_for_update()
    lottery = session.scalar(stmt)
    if lottery is None:
        raise NotFoundError(f"Lottery #{lottery_id} not found.")
    return lottery


def create_lottery(
    session: Session,
    *,
    title: str,
    prize_description: str = "",
    prize_amount_minor: int = 0,
    ticket_price_minor: int = 0,
    currency: str = "ETB",
    capacity: int = 25,
    max_tickets_per_user: Optional[int] = 1,
    auto_draw_on_full: bool = True,
    created_by_telegram_id: int,
    open_immediately: bool = False,
) -> Lottery:
    """Create a new lottery in draft or open state."""
    clean_title = title.strip()
    if not clean_title:
        raise ValidationError("Lottery title cannot be empty.")
    if capacity < 1:
        raise ValidationError("Capacity must be >= 1.")
    if ticket_price_minor < 0:
        raise ValidationError("Ticket price must be >= 0.")
    if prize_amount_minor < 0:
        raise ValidationError("Winning prize amount must be >= 0.")
    if max_tickets_per_user is not None and max_tickets_per_user < 1:
        raise ValidationError("max_tickets_per_user must be >= 1 or None.")

    clean_prize_desc = prize_description.strip()
    if not clean_prize_desc:
        clean_prize_desc = format_minor_amount(prize_amount_minor, currency)

    now = utcnow()
    lottery = Lottery(
        title=clean_title,
        prize_description=clean_prize_desc,
        prize_amount_minor=prize_amount_minor,
        ticket_price_minor=ticket_price_minor,
        currency=currency.upper(),
        capacity=capacity,
        tickets_assigned=0,
        max_tickets_per_user=max_tickets_per_user,
        auto_draw_on_full=auto_draw_on_full,
        status="open" if open_immediately else "draft",
        created_by_telegram_id=created_by_telegram_id,
        opened_at=now if open_immediately else None,
    )
    session.add(lottery)
    session.flush()
    record_audit_event(
        session,
        event_type="lottery_created",
        actor_type="admin",
        actor_telegram_id=created_by_telegram_id,
        lottery_id=lottery.id,
        details={
            "title": lottery.title,
            "capacity": lottery.capacity,
            "ticket_price_minor": lottery.ticket_price_minor,
            "prize_amount_minor": lottery.prize_amount_minor,
            "status": lottery.status,
            "auto_draw_on_full": lottery.auto_draw_on_full,
        },
    )
    return lottery


def open_lottery(
    session: Session, *, lottery_id: int, actor_telegram_id: int
) -> Lottery:
    """Transition a draft or un-drawn closed lottery to open."""
    lottery = lock_lottery(session, lottery_id)
    if lottery.status in ("drawn", "cancelled"):
        raise LotteryClosedError(
            f"Lottery #{lottery.id} is {lottery.status} and cannot be reopened."
        )
    if lottery.tickets_assigned >= lottery.capacity:
        raise LotteryClosedError(
            f"Lottery #{lottery.id} is already at full capacity."
        )
    if lottery.status == "open":
        return lottery

    lottery.status = "open"
    lottery.opened_at = lottery.opened_at or utcnow()
    record_audit_event(
        session,
        event_type="lottery_opened",
        actor_type="admin",
        actor_telegram_id=actor_telegram_id,
        lottery_id=lottery.id,
    )
    return lottery


def close_lottery(
    session: Session, *, lottery_id: int, actor_telegram_id: int
) -> Lottery:
    """Close an open lottery to further purchases."""
    lottery = lock_lottery(session, lottery_id)
    if lottery.status == "drawn":
        raise LotteryClosedError(f"Lottery #{lottery.id} has already been drawn.")
    if lottery.status == "cancelled":
        raise LotteryClosedError(f"Lottery #{lottery.id} is cancelled.")
    if lottery.status == "closed":
        return lottery

    lottery.status = "closed"
    lottery.closed_at = utcnow()
    record_audit_event(
        session,
        event_type="lottery_closed",
        actor_type="admin",
        actor_telegram_id=actor_telegram_id,
        lottery_id=lottery.id,
    )
    return lottery


def ensure_demo_lottery(
    session_factory: sessionmaker[Session], settings: Settings
) -> Optional[Lottery]:
    """Optionally seed one open demo lottery when SEED_DEMO_LOTTERY is enabled and DB is empty."""
    if not settings.SEED_DEMO_LOTTERY:
        return None

    with session_factory() as session:
        with write_transaction(session):
            count = session.scalar(select(func.count(Lottery.id))) or 0
            if count > 0:
                return None
            creator_id = settings.ADMIN_IDS[0] if settings.ADMIN_IDS else 0
            lottery = create_lottery(
                session,
                title="Demo Lottery #1",
                prize_description="ETB 1,000.00 Prize",
                prize_amount_minor=100_000,
                ticket_price_minor=5_000,
                capacity=settings.DEFAULT_LOTTERY_CAPACITY,
                max_tickets_per_user=settings.DEFAULT_MAX_TICKETS_PER_USER,
                auto_draw_on_full=True,
                created_by_telegram_id=creator_id,
                open_immediately=True,
            )
            session.flush()
            session.expunge(lottery)
            return lottery


def get_active_lottery(session: Session) -> Optional[Lottery]:
    """Return the latest open lottery (or most recent non-cancelled lottery if none open)."""
    open_lottery_row = session.scalar(
        select(Lottery)
        .where(Lottery.status == "open")
        .order_by(Lottery.id.desc())
    )
    if open_lottery_row is not None:
        return open_lottery_row
    return session.scalar(
        select(Lottery)
        .where(Lottery.status.in_(("closed", "drawn", "draft")))
        .order_by(Lottery.id.desc())
    )


def get_lottery_board(
    session: Session,
    lottery_id: int,
    settings: Settings,
    *,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """Build privacy-safe lottery board status including taken, reserved, and draw proof."""
    current_time = now or utcnow()
    lottery = session.scalar(select(Lottery).where(Lottery.id == lottery_id))
    if lottery is None:
        raise NotFoundError(f"Lottery #{lottery_id} not found.")

    taken_rows = session.scalars(
        select(Ticket.ticket_number).where(
            Ticket.lottery_id == lottery.id, Ticket.status == "active"
        )
    ).all()
    taken_numbers = {int(n) for n in taken_rows}

    pending_orders = session.scalars(
        select(LotteryOrder).where(
            LotteryOrder.lottery_id == lottery.id,
            LotteryOrder.status.in_(("pending", "pending_admin_review")),
        )
    ).all()
    reserved_numbers: set[int] = set()
    for order in pending_orders:
        exp = ensure_utc(order.expires_at)
        if exp is not None and exp > current_time:
            reserved_numbers.update(order.selected_numbers)

    draw_info: Optional[dict[str, Any]] = None
    draw = session.scalar(select(Draw).where(Draw.lottery_id == lottery.id))
    if draw is not None:
        winner = session.scalar(select(User).where(User.id == draw.winner_user_id))
        winner_display = (
            format_winner_public_display(winner, lottery.id, settings.WINNER_HASH_SALT)
            if winner is not None
            else "Unknown"
        )
        draw_info = {
            "draw_id": draw.id,
            "winning_ticket_number": draw.winning_ticket_number,
            "winner_display": winner_display,
            "eligible_ticket_count": draw.eligible_ticket_count,
            "entries_sha256": draw.entries_sha256,
            "algorithm_version": draw.algorithm_version,
            "announcement_sent": draw.announcement_sent,
            "drawn_at": ensure_utc(draw.drawn_at),
        }

    available_count = max(
        0, lottery.capacity - len(taken_numbers) - len(reserved_numbers - taken_numbers)
    )
    return {
        "id": lottery.id,
        "title": lottery.title,
        "prize_description": lottery.prize_description,
        "prize_amount_minor": lottery.prize_amount_minor,
        "ticket_price_minor": lottery.ticket_price_minor,
        "currency": lottery.currency,
        "capacity": lottery.capacity,
        "tickets_assigned": lottery.tickets_assigned,
        "max_tickets_per_user": lottery.max_tickets_per_user,
        "auto_draw_on_full": lottery.auto_draw_on_full,
        "status": lottery.status,
        "taken_numbers": sorted(taken_numbers),
        "reserved_numbers": sorted(reserved_numbers - taken_numbers),
        "available_count": available_count,
        "created_at": ensure_utc(lottery.created_at),
        "opened_at": ensure_utc(lottery.opened_at),
        "closed_at": ensure_utc(lottery.closed_at),
        "drawn_at": ensure_utc(lottery.drawn_at),
        "draw": draw_info,
    }
