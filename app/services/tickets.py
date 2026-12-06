"""Concurrency-safe ticket availability checks and atomic issuance."""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.database.models import Lottery, LotteryOrder, Ticket, User, ensure_utc, utcnow
from app.services.exceptions import (
    LotteryClosedError,
    LotteryFullError,
    TicketAlreadyTakenError,
    TicketLimitExceededError,
    TicketReservedError,
    ValidationError,
    record_audit_event,
)


def get_unavailable_numbers(
    session: Session,
    lottery_id: int,
    *,
    now: Optional[datetime] = None,
    exclude_order_id: Optional[int] = None,
) -> tuple[set[int], set[int]]:
    """Return (taken_numbers, active_reserved_numbers) for a lottery."""
    current_time = now or utcnow()
    taken = {
        int(num)
        for num in session.scalars(
            select(Ticket.ticket_number).where(
                Ticket.lottery_id == lottery_id, Ticket.status == "active"
            )
        ).all()
    }

    orders_stmt = select(LotteryOrder).where(
        LotteryOrder.lottery_id == lottery_id,
        LotteryOrder.status.in_(("pending", "pending_admin_review")),
    )
    if exclude_order_id is not None:
        orders_stmt = orders_stmt.where(LotteryOrder.id != exclude_order_id)

    reserved: set[int] = set()
    for order in session.scalars(orders_stmt).all():
        exp = ensure_utc(order.expires_at)
        if exp is not None and exp > current_time:
            reserved.update(order.selected_numbers)

    return taken, reserved - taken


def count_user_committed_tickets(
    session: Session,
    lottery_id: int,
    user_id: int,
    *,
    now: Optional[datetime] = None,
    exclude_order_id: Optional[int] = None,
) -> int:
    """Count user's active tickets plus unexpired reserved tickets in a lottery."""
    current_time = now or utcnow()
    active_count = (
        session.scalar(
            select(func.count(Ticket.id)).where(
                Ticket.lottery_id == lottery_id,
                Ticket.user_id == user_id,
                Ticket.status == "active",
            )
        )
        or 0
    )

    orders_stmt = select(LotteryOrder).where(
        LotteryOrder.lottery_id == lottery_id,
        LotteryOrder.user_id == user_id,
        LotteryOrder.status.in_(("pending", "pending_admin_review")),
    )
    if exclude_order_id is not None:
        orders_stmt = orders_stmt.where(LotteryOrder.id != exclude_order_id)

    reserved_count = 0
    for order in session.scalars(orders_stmt).all():
        exp = ensure_utc(order.expires_at)
        if exp is not None and exp > current_time:
            reserved_count += order.ticket_count

    return int(active_count) + reserved_count


def issue_ticket_in_transaction(
    session: Session,
    *,
    lottery: Lottery,
    user: User,
    requested_number: Optional[int] = None,
    order_id: Optional[int] = None,
    actor_type: str = "system",
    now: Optional[datetime] = None,
) -> Ticket:
    """Issue a single ticket within an already-locked lottery transaction."""
    current_time = now or utcnow()
    if lottery.status != "open":
        raise LotteryClosedError(
            f"Lottery #{lottery.id} is '{lottery.status}' and not accepting tickets."
        )

    taken, reserved = get_unavailable_numbers(
        session, lottery.id, now=current_time, exclude_order_id=order_id
    )
    if lottery.tickets_assigned + len(reserved) + 1 > lottery.capacity:
        raise LotteryFullError(f"Lottery #{lottery.id} has no unreserved slots left.")

    if lottery.max_tickets_per_user is not None:
        committed = count_user_committed_tickets(
            session,
            lottery.id,
            user.id,
            now=current_time,
            exclude_order_id=order_id,
        )
        if committed + 1 > lottery.max_tickets_per_user:
            raise TicketLimitExceededError(
                f"Maximum {lottery.max_tickets_per_user} ticket(s) per user reached."
            )

    if requested_number is not None:
        if requested_number < 1 or requested_number > lottery.capacity:
            raise ValidationError(
                f"Ticket number must be between 1 and {lottery.capacity}."
            )
        if requested_number in taken:
            raise TicketAlreadyTakenError(
                f"Ticket #{requested_number} is already taken."
            )
        if requested_number in reserved:
            raise TicketReservedError(
                f"Ticket #{requested_number} is currently reserved."
            )
        chosen_number = requested_number
    else:
        unavailable = taken | reserved
        chosen_number = next(
            (n for n in range(1, lottery.capacity + 1) if n not in unavailable),
            None,
        )
        if chosen_number is None:
            raise LotteryFullError(f"Lottery #{lottery.id} is full.")

    update_result = session.execute(
        update(Lottery)
        .where(
            Lottery.id == lottery.id,
            Lottery.status == "open",
            Lottery.tickets_assigned < Lottery.capacity,
        )
        .values(tickets_assigned=Lottery.tickets_assigned + 1)
    )
    if update_result.rowcount != 1:
        raise LotteryFullError(f"Lottery #{lottery.id} is full or closed.")

    session.refresh(lottery)

    ticket = Ticket(
        lottery_id=lottery.id,
        user_id=user.id,
        order_id=order_id,
        ticket_number=chosen_number,
        status="active",
        issued_at=current_time,
    )
    session.add(ticket)
    session.flush()

    record_audit_event(
        session,
        event_type="ticket_issued",
        actor_type=actor_type,
        actor_telegram_id=user.telegram_user_id,
        lottery_id=lottery.id,
        details={
            "ticket_id": ticket.id,
            "ticket_number": ticket.ticket_number,
            "order_id": order_id,
        },
    )
    return ticket
