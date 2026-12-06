"""Unified reservation orders, Tx ID claiming, manual screenshots, and order settlement."""

from __future__ import annotations

import json
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.database.models import (
    Lottery,
    LotteryOrder,
    SmsTransaction,
    Ticket,
    User,
    ensure_utc,
    utcnow,
)
from app.services.draw import DrawResult, close_and_maybe_draw_if_full
from app.services.exceptions import (
    LotteryClosedError,
    LotteryFullError,
    NotFoundError,
    OrderExpiredError,
    OrderStateError,
    PhoneRequiredError,
    TicketAlreadyTakenError,
    TicketLimitExceededError,
    TicketReservedError,
    ValidationError,
    format_minor_amount,
    record_audit_event,
)
from app.services.lottery import lock_lottery
from app.services.tickets import (
    count_user_committed_tickets,
    get_unavailable_numbers,
    issue_ticket_in_transaction,
)

_TX_REF_RE = re.compile(r"^[A-Z0-9]{4,32}$")


@dataclass
class OrderConfirmationOutcome:
    """Result returned when an order is confirmed and tickets are issued."""

    order: LotteryOrder
    lottery: Lottery
    user: User
    tickets: list[Ticket]
    draw_result: Optional[DrawResult]
    reclaimed_from_expired: bool = False


def normalize_tx_ref(raw_tx_ref: str) -> str:
    """Normalize and validate an entered Telebirr transaction reference."""
    cleaned = (raw_tx_ref or "").strip().upper()
    if not _TX_REF_RE.match(cleaned):
        raise ValidationError(
            "Invalid transaction ID format. Enter the alphanumeric ID (e.g. DL241J0ZDQ)."
        )
    return cleaned


def _generate_order_code(session: Session) -> str:
    for _ in range(10):
        code = f"ORD-{secrets.token_hex(3).upper()}"
        exists = session.scalar(
            select(LotteryOrder.id).where(LotteryOrder.order_code == code)
        )
        if exists is None:
            return code
    return f"ORD-{secrets.token_hex(5).upper()}"


def expire_stale_orders(
    session: Session,
    *,
    lottery_id: Optional[int] = None,
    now: Optional[datetime] = None,
) -> int:
    """Mark overdue pending/review orders as expired, freeing their number holds."""
    current_time = now or utcnow()
    stmt = select(LotteryOrder).where(
        LotteryOrder.status.in_(("pending", "pending_admin_review"))
    )
    if lottery_id is not None:
        stmt = stmt.where(LotteryOrder.lottery_id == lottery_id)

    expired_count = 0
    for order in session.scalars(stmt).all():
        exp = ensure_utc(order.expires_at)
        if exp is not None and exp <= current_time:
            order.status = "expired"
            expired_count += 1
            record_audit_event(
                session,
                event_type="order_expired",
                actor_type="system",
                lottery_id=order.lottery_id,
                details={"order_id": order.id, "order_code": order.order_code},
            )
    if expired_count:
        session.flush()
    return expired_count


def confirm_order_locked(
    session: Session,
    *,
    order: LotteryOrder,
    lottery: Lottery,
    settings: Settings,
    confirmed_by: str,
    verified_tx_ref: Optional[str] = None,
    now: Optional[datetime] = None,
    allow_reclaim: bool = False,
) -> OrderConfirmationOutcome:
    """Confirm an order and issue all selected tickets under an active lottery lock."""
    current_time = now or utcnow()
    if lottery.status != "open":
        raise LotteryClosedError(
            f"Lottery #{lottery.id} is '{lottery.status}' and cannot confirm orders."
        )

    was_expired = order.status == "expired"
    if was_expired and not allow_reclaim:
        raise OrderExpiredError(f"Order {order.order_code} has expired.")

    if not was_expired:
        if order.status not in ("pending", "pending_admin_review"):
            raise OrderStateError(
                f"Order {order.order_code} cannot be confirmed from status '{order.status}'."
            )
        exp = ensure_utc(order.expires_at)
        if exp is not None and exp <= current_time:
            if not allow_reclaim:
                order.status = "expired"
                raise OrderExpiredError(f"Order {order.order_code} has expired.")
            was_expired = True

    numbers = order.selected_numbers
    taken, reserved = get_unavailable_numbers(
        session, lottery.id, now=current_time, exclude_order_id=order.id
    )
    for num in numbers:
        if num in taken:
            raise TicketAlreadyTakenError(f"Ticket #{num} has already been taken.")
        if num in reserved:
            raise TicketReservedError(f"Ticket #{num} is reserved by another user.")

    if lottery.tickets_assigned + len(reserved) + len(numbers) > lottery.capacity:
        raise LotteryFullError(f"Lottery #{lottery.id} lacks enough open numbers.")

    user = session.scalar(select(User).where(User.id == order.user_id))
    assert user is not None

    if lottery.max_tickets_per_user is not None:
        committed = count_user_committed_tickets(
            session,
            lottery.id,
            user.id,
            now=current_time,
            exclude_order_id=order.id,
        )
        if committed + len(numbers) > lottery.max_tickets_per_user:
            raise TicketLimitExceededError(
                f"Maximum {lottery.max_tickets_per_user} ticket(s) per user reached."
            )

    # Transition status BEFORE issuing tickets so tickets.py sees our own hold released.
    order.status = "confirmed"
    order.confirmed_at = current_time
    order.confirmed_by = confirmed_by
    if verified_tx_ref:
        order.verified_tx_ref = verified_tx_ref
    session.flush()

    issued_tickets: list[Ticket] = []
    for num in numbers:
        ticket = issue_ticket_in_transaction(
            session,
            lottery=lottery,
            user=user,
            requested_number=num,
            order_id=order.id,
            actor_type=confirmed_by,
            now=current_time,
        )
        issued_tickets.append(ticket)

    record_audit_event(
        session,
        event_type="order_confirmed",
        actor_type=confirmed_by,
        actor_telegram_id=user.telegram_user_id,
        lottery_id=lottery.id,
        details={
            "order_id": order.id,
            "order_code": order.order_code,
            "ticket_numbers": numbers,
            "total_amount_minor": order.total_amount_minor,
            "verified_tx_ref": order.verified_tx_ref,
            "reclaimed": was_expired,
        },
    )

    draw_result = close_and_maybe_draw_if_full(
        session,
        lottery=lottery,
        actor_telegram_id=user.telegram_user_id,
        actor_type=confirmed_by,
        settings=settings,
        now=current_time,
    )

    return OrderConfirmationOutcome(
        order=order,
        lottery=lottery,
        user=user,
        tickets=issued_tickets,
        draw_result=draw_result,
        reclaimed_from_expired=was_expired,
    )


def create_order(
    session: Session,
    *,
    settings: Settings,
    lottery_id: int,
    user_id: int,
    numbers: list[int],
    now: Optional[datetime] = None,
) -> tuple[LotteryOrder, Optional[OrderConfirmationOutcome]]:
    """Create a 1..N reservation order (and auto-confirm immediately when ticket price is 0)."""
    current_time = now or utcnow()
    lottery = lock_lottery(session, lottery_id)
    expire_stale_orders(session, lottery_id=lottery.id, now=current_time)

    user = session.scalar(select(User).where(User.id == user_id))
    if user is None:
        raise NotFoundError("User not found.")
    if not user.phone_number:
        raise PhoneRequiredError(
            "Please share your verified phone number before selecting lottery numbers."
        )
    if lottery.status != "open":
        raise LotteryClosedError(
            f"Lottery #{lottery.id} is '{lottery.status}' and not open for orders."
        )

    if not numbers:
        raise ValidationError("Select at least one ticket number.")
    unique_numbers = sorted(set(int(n) for n in numbers))
    if len(unique_numbers) != len(numbers):
        raise ValidationError("Duplicate ticket numbers are not allowed in one order.")
    for num in unique_numbers:
        if num < 1 or num > lottery.capacity:
            raise ValidationError(
                f"Ticket number {num} must be between 1 and {lottery.capacity}."
            )

    taken, reserved = get_unavailable_numbers(session, lottery.id, now=current_time)
    for num in unique_numbers:
        if num in taken:
            raise TicketAlreadyTakenError(f"Ticket #{num} is already taken.")
        if num in reserved:
            raise TicketReservedError(f"Ticket #{num} is currently reserved.")

    if lottery.tickets_assigned + len(reserved) + len(unique_numbers) > lottery.capacity:
        raise LotteryFullError(f"Lottery #{lottery.id} lacks enough available numbers.")

    if lottery.max_tickets_per_user is not None:
        committed = count_user_committed_tickets(
            session, lottery.id, user.id, now=current_time
        )
        if committed + len(unique_numbers) > lottery.max_tickets_per_user:
            raise TicketLimitExceededError(
                f"Maximum {lottery.max_tickets_per_user} ticket(s) per user exceeded."
            )

    is_free = lottery.ticket_price_minor == 0
    if not is_free:
        active_pending_orders = (
            session.scalar(
                select(func.count(LotteryOrder.id)).where(
                    LotteryOrder.lottery_id == lottery.id,
                    LotteryOrder.user_id == user.id,
                    LotteryOrder.status.in_(("pending", "pending_admin_review")),
                )
            )
            or 0
        )
        if active_pending_orders >= settings.MAX_PENDING_ORDERS_PER_USER:
            raise TicketLimitExceededError(
                f"You already have {active_pending_orders} active pending order(s). "
                "Please complete or cancel an existing order first."
            )

    order = LotteryOrder(
        order_code=_generate_order_code(session),
        lottery_id=lottery.id,
        user_id=user.id,
        selected_numbers_json=json.dumps(unique_numbers),
        ticket_count=len(unique_numbers),
        unit_amount_minor=lottery.ticket_price_minor,
        total_amount_minor=lottery.ticket_price_minor * len(unique_numbers),
        currency=lottery.currency,
        status="pending",
        payment_method="free" if is_free else "telebirr_sms",
        expires_at=current_time + timedelta(minutes=settings.ORDER_EXPIRY_MINUTES),
        created_at=current_time,
    )
    session.add(order)
    session.flush()

    record_audit_event(
        session,
        event_type="order_created",
        actor_type="user",
        actor_telegram_id=user.telegram_user_id,
        lottery_id=lottery.id,
        details={
            "order_id": order.id,
            "order_code": order.order_code,
            "numbers": unique_numbers,
            "total_amount_minor": order.total_amount_minor,
        },
    )

    if is_free:
        outcome = confirm_order_locked(
            session,
            order=order,
            lottery=lottery,
            settings=settings,
            confirmed_by="free",
            now=current_time,
        )
        return order, outcome

    return order, None


def claim_order_tx_ref(
    session: Session,
    *,
    settings: Settings,
    order_id: int,
    user_id: int,
    raw_tx_ref: str,
    now: Optional[datetime] = None,
) -> tuple[LotteryOrder, Optional[OrderConfirmationOutcome]]:
    """Attach a Telebirr Tx ID to an order or immediately reconcile against an unmatched SMS."""
    current_time = now or utcnow()
    tx_ref = normalize_tx_ref(raw_tx_ref)

    order = session.scalar(select(LotteryOrder).where(LotteryOrder.id == order_id))
    if order is None:
        raise NotFoundError(f"Order #{order_id} not found.")
    if order.user_id != user_id:
        raise OrderStateError("You do not own this order.")
    if order.status == "confirmed":
        raise OrderStateError(f"Order {order.order_code} is already confirmed.")
    if order.status in ("cancelled", "rejected"):
        raise OrderStateError(
            f"Order {order.order_code} is {order.status} and cannot accept a Tx ID."
        )

    duplicate_claim = session.scalar(
        select(LotteryOrder).where(
            LotteryOrder.id != order.id,
            LotteryOrder.status.in_(("pending", "pending_admin_review", "confirmed")),
            (LotteryOrder.claimed_tx_ref == tx_ref)
            | (LotteryOrder.verified_tx_ref == tx_ref),
        )
    )
    if duplicate_claim is not None:
        raise OrderStateError(
            f"Transaction ID {tx_ref} is already linked to another order."
        )

    sms = session.scalar(
        select(SmsTransaction).where(SmsTransaction.tx_number == tx_ref)
    )
    if sms is not None:
        if sms.status in ("matched", "manually_resolved"):
            raise OrderStateError(f"Transaction ID {tx_ref} has already been used.")
        if sms.amount_minor != order.total_amount_minor:
            raise ValidationError(
                f"Transaction amount ({format_minor_amount(sms.amount_minor, sms.currency)}) "
                f"does not match order total ({format_minor_amount(order.total_amount_minor, order.currency)})."
            )

        lottery = lock_lottery(session, order.lottery_id)
        expire_stale_orders(session, lottery_id=lottery.id, now=current_time)
        session.refresh(order)

        allow_reclaim = False
        if order.status == "expired":
            exp = ensure_utc(order.expires_at)
            reclaim_deadline = (
                exp + timedelta(minutes=settings.LATE_PAYMENT_RECLAIM_MINUTES)
                if exp is not None
                else current_time
            )
            if settings.LATE_PAYMENT_RECLAIM_MINUTES == 0 or current_time > reclaim_deadline:
                raise OrderExpiredError(
                    f"Order {order.order_code} expired. An admin will review Tx {tx_ref}."
                )
            allow_reclaim = True

        order.claimed_tx_ref = tx_ref
        outcome = confirm_order_locked(
            session,
            order=order,
            lottery=lottery,
            settings=settings,
            confirmed_by="sms_auto_tx_claim",
            verified_tx_ref=tx_ref,
            now=current_time,
            allow_reclaim=allow_reclaim,
        )
        sms.status = "matched"
        sms.matched_order_id = order.id
        sms.processed_at = current_time
        session.flush()
        return order, outcome

    lottery = lock_lottery(session, order.lottery_id)
    expire_stale_orders(session, lottery_id=lottery.id, now=current_time)
    session.refresh(order)
    if order.status == "expired":
        raise OrderExpiredError(
            f"Order {order.order_code} has expired. Place a new order or wait if SMS arrives shortly."
        )

    order.claimed_tx_ref = tx_ref
    user = session.scalar(select(User).where(User.id == order.user_id))
    record_audit_event(
        session,
        event_type="order_tx_claimed",
        actor_type="user",
        actor_telegram_id=user.telegram_user_id if user else None,
        lottery_id=order.lottery_id,
        details={"order_id": order.id, "order_code": order.order_code, "tx_ref": tx_ref},
    )
    session.flush()
    return order, None


def submit_order_screenshot(
    session: Session,
    *,
    settings: Settings,
    order_id: int,
    user_id: int,
    file_id: str,
    file_type: str,
    caption: Optional[str] = None,
    now: Optional[datetime] = None,
) -> LotteryOrder:
    """Attach payment screenshot proof and extend hold for admin manual review."""
    current_time = now or utcnow()
    order = session.scalar(select(LotteryOrder).where(LotteryOrder.id == order_id))
    if order is None:
        raise NotFoundError(f"Order #{order_id} not found.")
    if order.user_id != user_id:
        raise OrderStateError("You do not own this order.")

    lottery = lock_lottery(session, order.lottery_id)
    expire_stale_orders(session, lottery_id=lottery.id, now=current_time)
    session.refresh(order)

    if order.status == "expired":
        raise OrderExpiredError(f"Order {order.order_code} has already expired.")
    if order.status not in ("pending", "pending_admin_review"):
        raise OrderStateError(
            f"Order {order.order_code} is '{order.status}' and cannot accept screenshots."
        )

    review_expiry = current_time + timedelta(
        minutes=settings.ADMIN_REVIEW_EXPIRY_MINUTES
    )
    current_exp = ensure_utc(order.expires_at)
    order.screenshot_file_id = file_id
    order.screenshot_file_type = file_type
    order.screenshot_caption = caption
    order.screenshot_submitted_at = current_time
    order.status = "pending_admin_review"
    order.payment_method = "manual_screenshot"
    order.expires_at = (
        max(current_exp, review_expiry) if current_exp is not None else review_expiry
    )

    user = session.scalar(select(User).where(User.id == order.user_id))
    record_audit_event(
        session,
        event_type="order_screenshot_submitted",
        actor_type="user",
        actor_telegram_id=user.telegram_user_id if user else None,
        lottery_id=order.lottery_id,
        details={"order_id": order.id, "order_code": order.order_code},
    )
    session.flush()
    return order


def approve_order_manually(
    session: Session,
    *,
    settings: Settings,
    order_id: int,
    admin_telegram_id: int,
    review_note: Optional[str] = None,
    sms_transaction_id: Optional[int] = None,
    now: Optional[datetime] = None,
) -> OrderConfirmationOutcome:
    """Manually approve an order from admin panel/bot and issue its tickets."""
    current_time = now or utcnow()
    order = session.scalar(select(LotteryOrder).where(LotteryOrder.id == order_id))
    if order is None:
        raise NotFoundError(f"Order #{order_id} not found.")

    lottery = lock_lottery(session, order.lottery_id)
    if order.status == "confirmed":
        raise OrderStateError(f"Order {order.order_code} is already confirmed.")
    if order.status in ("cancelled", "rejected"):
        raise OrderStateError(
            f"Order {order.order_code} is {order.status} and cannot be approved."
        )

    order.reviewed_by_telegram_id = admin_telegram_id
    order.review_note = review_note
    order.reviewed_at = current_time

    sms_row: Optional[SmsTransaction] = None
    if sms_transaction_id is not None:
        sms_row = session.scalar(
            select(SmsTransaction).where(SmsTransaction.id == sms_transaction_id)
        )
    elif order.claimed_tx_ref:
        sms_row = session.scalar(
            select(SmsTransaction).where(
                SmsTransaction.tx_number == order.claimed_tx_ref
            )
        )

    outcome = confirm_order_locked(
        session,
        order=order,
        lottery=lottery,
        settings=settings,
        confirmed_by=f"admin:{admin_telegram_id}",
        verified_tx_ref=sms_row.tx_number if sms_row is not None else order.claimed_tx_ref,
        now=current_time,
        allow_reclaim=(order.status == "expired"),
    )

    if sms_row is not None and sms_row.status not in ("matched", "manually_resolved"):
        sms_row.status = "manually_resolved"
        sms_row.matched_order_id = order.id
        sms_row.processed_at = current_time

    record_audit_event(
        session,
        event_type="order_manually_approved",
        actor_type="admin",
        actor_telegram_id=admin_telegram_id,
        lottery_id=order.lottery_id,
        details={
            "order_id": order.id,
            "order_code": order.order_code,
            "review_note": review_note,
        },
    )
    return outcome


def reject_order_manually(
    session: Session,
    *,
    order_id: int,
    admin_telegram_id: int,
    review_note: Optional[str] = None,
    now: Optional[datetime] = None,
) -> LotteryOrder:
    """Reject a pending or review order, releasing its held numbers."""
    current_time = now or utcnow()
    order = session.scalar(select(LotteryOrder).where(LotteryOrder.id == order_id))
    if order is None:
        raise NotFoundError(f"Order #{order_id} not found.")

    lock_lottery(session, order.lottery_id)
    if order.status not in ("pending", "pending_admin_review"):
        raise OrderStateError(
            f"Order {order.order_code} cannot be rejected from '{order.status}'."
        )

    order.status = "rejected"
    order.reviewed_by_telegram_id = admin_telegram_id
    order.review_note = review_note
    order.reviewed_at = current_time
    order.cancelled_at = current_time

    record_audit_event(
        session,
        event_type="order_rejected",
        actor_type="admin",
        actor_telegram_id=admin_telegram_id,
        lottery_id=order.lottery_id,
        details={
            "order_id": order.id,
            "order_code": order.order_code,
            "review_note": review_note,
        },
    )
    session.flush()
    return order


def cancel_order(
    session: Session,
    *,
    order_id: int,
    user_id: int,
    now: Optional[datetime] = None,
) -> LotteryOrder:
    """Cancel an unpaid order owned by the user."""
    current_time = now or utcnow()
    order = session.scalar(select(LotteryOrder).where(LotteryOrder.id == order_id))
    if order is None:
        raise NotFoundError(f"Order #{order_id} not found.")
    if order.user_id != user_id:
        raise OrderStateError("You do not own this order.")

    lock_lottery(session, order.lottery_id)
    if order.status not in ("pending", "pending_admin_review"):
        raise OrderStateError(
            f"Order {order.order_code} cannot be cancelled from '{order.status}'."
        )

    order.status = "cancelled"
    order.cancelled_at = current_time
    user = session.scalar(select(User).where(User.id == user_id))
    record_audit_event(
        session,
        event_type="order_cancelled",
        actor_type="user",
        actor_telegram_id=user.telegram_user_id if user else None,
        lottery_id=order.lottery_id,
        details={"order_id": order.id, "order_code": order.order_code},
    )
    session.flush()
    return order
