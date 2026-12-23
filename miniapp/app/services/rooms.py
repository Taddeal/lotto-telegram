"""Room creation/lifecycle, instant wallet ticket purchases, and admin phone reservations."""

from __future__ import annotations

import json
import secrets
from datetime import datetime, timedelta
from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.database.connection import is_sqlite_engine
from app.database.models import (
    AdminPhoneReservation,
    Draw,
    Room,
    Ticket,
    User,
    ensure_utc,
    utcnow,
)
from app.services.exceptions import (
    InvalidStateError,
    NotFoundError,
    PhoneRequiredError,
    RoomClosedError,
    RoomFullError,
    TicketAlreadyTakenError,
    TicketLimitExceededError,
    TicketReservedError,
    ValidationError,
    record_audit_event,
)
from app.services.registration import lock_user, normalize_phone_e164
from app.services.wallet import debit_user_wallet_locked


def lock_room(session: Session, room_id: int) -> Room:
    """Lock a Room row for atomic updates."""
    stmt = select(Room).where(Room.id == room_id)
    if not is_sqlite_engine(session.get_bind()):
        stmt = stmt.with_for_update()
    room = session.scalar(stmt)
    if room is None:
        raise NotFoundError(f"Room #{room_id} not found.")
    return room


def _generate_round_code(session: Session) -> str:
    for _ in range(10):
        code = f"LK1_{secrets.token_hex(3).upper()}"
        if session.scalar(select(Room.id).where(Room.round_code == code)) is None:
            return code
    return f"LK1_{secrets.token_hex(5).upper()}"


def _generate_reservation_code(session: Session) -> str:
    for _ in range(10):
        code = f"PHN-{secrets.token_hex(3).upper()}"
        if (
            session.scalar(
                select(AdminPhoneReservation.id).where(
                    AdminPhoneReservation.reservation_code == code
                )
            )
            is None
        ):
            return code
    return f"PHN-{secrets.token_hex(5).upper()}"


def sync_room_expirations(
    session: Session, room: Room, now: Optional[datetime] = None
) -> None:
    """Release expired 10-min phone reservations and close expired open room timers."""
    current_time = now or utcnow()
    changed = False

    pending_res = session.scalars(
        select(AdminPhoneReservation).where(
            AdminPhoneReservation.room_id == room.id,
            AdminPhoneReservation.status == "pending_payment",
        )
    ).all()
    for res in pending_res:
        exp = ensure_utc(res.expires_at)
        if exp is not None and exp <= current_time:
            res.status = "expired"
            res.released_at = current_time
            changed = True
            record_audit_event(
                session,
                event_type="phone_reservation_expired",
                actor_type="system",
                room_id=room.id,
                details={
                    "reservation_code": res.reservation_code,
                    "numbers": res.selected_numbers,
                },
            )

    if room.status == "open" and room.selection_ends_at is not None:
        ends_at = ensure_utc(room.selection_ends_at)
        if ends_at is not None and ends_at <= current_time:
            room.status = "closed"
            room.closed_at = current_time
            changed = True
            record_audit_event(
                session,
                event_type="room_timer_closed",
                actor_type="system",
                room_id=room.id,
            )

    if changed:
        session.flush()


def _validate_prize_tiers(raw_tiers: list[dict[str, int]]) -> list[dict[str, int]]:
    if not raw_tiers:
        raise ValidationError("At least one fixed winning prize tier is required.")
    normalized: list[dict[str, int]] = []
    seen_ranks: set[int] = set()
    for tier in raw_tiers:
        rank = int(tier["rank"])
        amount_minor = int(tier["amount_minor"])
        if rank < 1:
            raise ValidationError("Prize rank must start at 1.")
        if rank in seen_ranks:
            raise ValidationError(f"Duplicate prize rank #{rank}.")
        if amount_minor <= 0:
            raise ValidationError(f"Prize amount for rank #{rank} must be > 0.")
        seen_ranks.add(rank)
        normalized.append({"rank": rank, "amount_minor": amount_minor})
    normalized.sort(key=lambda t: t["rank"])
    expected_ranks = list(range(1, len(normalized) + 1))
    if [t["rank"] for t in normalized] != expected_ranks:
        raise ValidationError(f"Prize ranks must be sequential (expected {expected_ranks}).")
    return normalized


def create_room(
    session: Session,
    *,
    title: str,
    category_tag: str = "Zema",
    capacity: int,
    stake_minor: int,
    prize_tiers: Optional[list[dict[str, int]]] = None,
    total_prize_minor: Optional[int] = None,
    max_picks_per_user: Optional[int] = None,
    close_mode: Optional[str] = None,
    duration_minutes: Optional[int] = None,
    created_by_telegram_id: int,
    open_immediately: bool = False,
    now: Optional[datetime] = None,
) -> Room:
    """Create a new Equb / lottery room with fixed rank prizes and manual/timer close mode."""
    clean_title = title.strip()
    if not clean_title:
        raise ValidationError("Room title cannot be empty.")
    if capacity < 1:
        raise ValidationError("Available numbers (capacity) must be >= 1.")
    if stake_minor <= 0:
        raise ValidationError("Ticket price must be > 0.")
    if max_picks_per_user is None or max_picks_per_user < 1:
        raise ValidationError("Maximum pick per user is required and must be >= 1.")
    if max_picks_per_user > capacity:
        raise ValidationError(
            f"Maximum pick ({max_picks_per_user}) cannot exceed available numbers ({capacity})."
        )

    eff_mode = (
        close_mode
        if close_mode is not None
        else ("timer" if duration_minutes is not None else "manual")
    ).strip().lower()
    if eff_mode not in ("manual", "timer"):
        raise ValidationError("close_mode must be 'manual' or 'timer'.")
    if eff_mode == "manual":
        if duration_minutes is not None:
            raise ValidationError(
                "duration_minutes must not be set when close_mode is 'manual'."
            )
        eff_duration: Optional[int] = None
    else:
        if duration_minutes is None or duration_minutes < 1:
            raise ValidationError(
                "Selection duration (minutes >= 1) is required when close_mode is 'timer'."
            )
        eff_duration = int(duration_minutes)

    if prize_tiers:
        tiers = _validate_prize_tiers(prize_tiers)
        tiers_sum = sum(t["amount_minor"] for t in tiers)
        if total_prize_minor is not None:
            if total_prize_minor <= 0:
                raise ValidationError("Total prize must be > 0.")
            if tiers_sum != total_prize_minor:
                raise ValidationError(
                    f"Winner prize tiers total ({tiers_sum / 100:g} Br) must equal Total Prize ({total_prize_minor / 100:g} Br)."
                )
        resolved_total_prize = tiers_sum
    else:
        if total_prize_minor is None or total_prize_minor <= 0:
            raise ValidationError("Total prize is required and must be > 0.")
        resolved_total_prize = int(total_prize_minor)
        tiers = [{"rank": 1, "amount_minor": resolved_total_prize}]

    next_round_num = (session.scalar(select(func.max(Room.round_number))) or 0) + 1
    current_time = now or utcnow()

    room = Room(
        round_code=_generate_round_code(session),
        round_number=next_round_num,
        title=clean_title,
        category_tag=(category_tag or "Zema").strip(),
        capacity=capacity,
        tickets_sold=0,
        stake_minor=stake_minor,
        currency="ETB",
        max_picks_per_user=max_picks_per_user,
        prize_tiers_json=json.dumps(tiers),
        total_prize_minor=resolved_total_prize,
        status="open" if open_immediately else "draft",
        duration_minutes=eff_duration,
        selection_ends_at=(
            current_time + timedelta(minutes=eff_duration)
            if open_immediately and eff_duration is not None
            else None
        ),
        created_by_telegram_id=created_by_telegram_id,
        created_at=current_time,
        opened_at=current_time if open_immediately else None,
    )
    session.add(room)
    session.flush()
    record_audit_event(
        session,
        event_type="room_created",
        actor_type="admin",
        actor_telegram_id=created_by_telegram_id,
        room_id=room.id,
        details={
            "round_code": room.round_code,
            "capacity": capacity,
            "stake_minor": stake_minor,
            "max_picks_per_user": max_picks_per_user,
            "total_prize_minor": resolved_total_prize,
            "close_mode": eff_mode,
            "duration_minutes": eff_duration,
            "status": room.status,
        },
    )
    return room


def open_room(
    session: Session,
    *,
    room_id: int,
    admin_telegram_id: int,
    close_mode: Optional[str] = None,
    duration_minutes: Optional[int] = None,
    now: Optional[datetime] = None,
) -> Room:
    """Start/open a draft or un-drawn closed room in manual or timed close mode."""
    current_time = now or utcnow()
    room = lock_room(session, room_id)
    if room.status == "drawn":
        raise RoomClosedError(f"Room #{room.id} has already been drawn.")
    if room.tickets_sold >= room.capacity:
        raise RoomFullError(f"Room #{room.id} is already sold out.")

    if close_mode is not None:
        eff_mode = close_mode.strip().lower()
        if eff_mode not in ("manual", "timer"):
            raise ValidationError("close_mode must be 'manual' or 'timer'.")
        if eff_mode == "manual":
            if duration_minutes is not None:
                raise ValidationError(
                    "duration_minutes must not be set when close_mode is 'manual'."
                )
            room.duration_minutes = None
            room.selection_ends_at = None
        else:
            eff_duration = (
                duration_minutes if duration_minutes is not None else room.duration_minutes
            )
            if eff_duration is None or eff_duration < 1:
                raise ValidationError(
                    "duration_minutes (>= 1) is required when opening in timer mode."
                )
            room.duration_minutes = int(eff_duration)
            room.selection_ends_at = current_time + timedelta(minutes=int(eff_duration))
    else:
        eff_duration = (
            duration_minutes if duration_minutes is not None else room.duration_minutes
        )
        if eff_duration is not None:
            if eff_duration < 1:
                raise ValidationError("duration_minutes must be >= 1.")
            room.duration_minutes = int(eff_duration)
            room.selection_ends_at = current_time + timedelta(minutes=int(eff_duration))
        else:
            room.duration_minutes = None
            room.selection_ends_at = None

    room.status = "open"
    room.closed_at = None
    room.opened_at = room.opened_at or current_time

    record_audit_event(
        session,
        event_type="room_opened",
        actor_type="admin",
        actor_telegram_id=admin_telegram_id,
        room_id=room.id,
        details={
            "close_mode": "timer" if room.duration_minutes is not None else "manual",
            "duration_minutes": room.duration_minutes,
        },
    )
    session.flush()
    return room


def close_room(
    session: Session,
    *,
    room_id: int,
    admin_telegram_id: int,
    now: Optional[datetime] = None,
) -> Room:
    """Close selection on an open room prior to entering winning numbers."""
    current_time = now or utcnow()
    room = lock_room(session, room_id)
    if room.status == "drawn":
        raise RoomClosedError(f"Room #{room.id} has already been drawn.")
    room.status = "closed"
    room.closed_at = current_time
    record_audit_event(
        session,
        event_type="room_closed",
        actor_type="admin",
        actor_telegram_id=admin_telegram_id,
        room_id=room.id,
    )
    session.flush()
    return room


def get_room_number_sets(
    session: Session, room_id: int, now: Optional[datetime] = None
) -> tuple[dict[int, Ticket], set[int]]:
    """Return ({ticket_number: Ticket}, active_admin_reserved_numbers)."""
    current_time = now or utcnow()
    tickets = session.scalars(select(Ticket).where(Ticket.room_id == room_id)).all()
    sold_map = {t.ticket_number: t for t in tickets}

    pending_res = session.scalars(
        select(AdminPhoneReservation).where(
            AdminPhoneReservation.room_id == room_id,
            AdminPhoneReservation.status == "pending_payment",
        )
    ).all()
    reserved: set[int] = set()
    for res in pending_res:
        exp = ensure_utc(res.expires_at)
        if exp is not None and exp > current_time:
            reserved.update(res.selected_numbers)

    return sold_map, reserved - set(sold_map.keys())


def buy_room_tickets(
    session: Session,
    *,
    room_id: int,
    user_id: int,
    numbers: list[int],
    now: Optional[datetime] = None,
) -> tuple[Room, list[Ticket], User]:
    """Validate wallet balance and instantly deduct & issue selected numbers."""
    current_time = now or utcnow()
    # Consistent lock order: Room -> User.
    room = lock_room(session, room_id)
    sync_room_expirations(session, room, now=current_time)
    user = lock_user(session, user_id)

    if not user.phone_number:
        raise PhoneRequiredError("Please verify your phone number first.")
    if room.status != "open":
        raise RoomClosedError(f"Room '{room.title}' is {room.status}.")
    if not numbers:
        raise ValidationError("Select at least one number.")

    unique_nums = sorted(set(int(n) for n in numbers))
    if len(unique_nums) != len(numbers):
        raise ValidationError("Duplicate numbers are not allowed.")
    for num in unique_nums:
        if num < 1 or num > room.capacity:
            raise ValidationError(
                f"Number #{num} must be between 1 and {room.capacity}."
            )

    sold_map, reserved = get_room_number_sets(session, room.id, now=current_time)
    for num in unique_nums:
        if num in sold_map:
            raise TicketAlreadyTakenError(f"Number #{num} is already sold.")
        if num in reserved:
            raise TicketReservedError(
                f"Number #{num} is temporarily reserved."
            )

    if room.tickets_sold + len(reserved) + len(unique_nums) > room.capacity:
        raise RoomFullError("Not enough open numbers left in this room.")

    if room.max_picks_per_user is not None:
        user_existing = sum(
            1 for t in sold_map.values() if t.user_id == user.id
        )
        if user_existing + len(unique_nums) > room.max_picks_per_user:
            raise TicketLimitExceededError(
                f"You can pick up to {room.max_picks_per_user} number(s) in this room."
            )

    total_cost = room.stake_minor * len(unique_nums)
    debit_user_wallet_locked(
        session,
        user=user,
        amount_minor=total_cost,
        tx_type="ticket_purchase",
        reference_code=room.round_code,
        note=f"{room.title} numbers {unique_nums}",
        now=current_time,
    )

    issued: list[Ticket] = []
    for num in unique_nums:
        ticket = Ticket(
            room_id=room.id,
            user_id=user.id,
            ticket_number=num,
            stake_minor=room.stake_minor,
            source="wallet",
            status="active",
            payout_status="none",
            issued_at=current_time,
        )
        session.add(ticket)
        issued.append(ticket)

    room.tickets_sold += len(unique_nums)
    if room.tickets_sold >= room.capacity:
        room.status = "closed"
        room.closed_at = current_time

    session.flush()
    record_audit_event(
        session,
        event_type="tickets_purchased",
        actor_type="user",
        actor_telegram_id=user.telegram_user_id,
        room_id=room.id,
        details={"numbers": unique_nums, "total_cost_minor": total_cost},
    )
    return room, issued, user


def create_phone_reservation(
    session: Session,
    *,
    settings: Settings,
    room_id: int,
    numbers: list[int],
    buyer_name: str,
    buyer_phone: Optional[str],
    payment_accepted: bool,
    admin_telegram_id: int,
    payment_note: Optional[str] = None,
    now: Optional[datetime] = None,
) -> tuple[AdminPhoneReservation, list[Ticket], Room]:
    """Admin reserves numbers for a phone request (accepted immediately or 10-min hold)."""
    current_time = now or utcnow()
    clean_name = (buyer_name or "").strip()
    if not clean_name:
        raise ValidationError("Buyer name is required for phone reservation.")

    clean_phone: Optional[str] = None
    if buyer_phone and buyer_phone.strip():
        clean_phone = normalize_phone_e164(buyer_phone)

    room = lock_room(session, room_id)
    sync_room_expirations(session, room, now=current_time)
    if room.status != "open":
        raise RoomClosedError(f"Room '{room.title}' is {room.status}.")
    if not numbers:
        raise ValidationError("Select at least one number to reserve.")

    unique_nums = sorted(set(int(n) for n in numbers))
    if len(unique_nums) != len(numbers):
        raise ValidationError("Duplicate numbers are not allowed.")
    for num in unique_nums:
        if num < 1 or num > room.capacity:
            raise ValidationError(
                f"Number #{num} must be between 1 and {room.capacity}."
            )

    sold_map, reserved = get_room_number_sets(session, room.id, now=current_time)
    for num in unique_nums:
        if num in sold_map:
            raise TicketAlreadyTakenError(f"Number #{num} is already sold.")
        if num in reserved:
            raise TicketReservedError(f"Number #{num} is already reserved.")
    if room.tickets_sold + len(reserved) + len(unique_nums) > room.capacity:
        raise RoomFullError("Not enough open numbers left.")

    res = AdminPhoneReservation(
        room_id=room.id,
        reservation_code=_generate_reservation_code(session),
        selected_numbers_json=json.dumps(unique_nums),
        buyer_name=clean_name,
        buyer_phone=clean_phone,
        status="accepted" if payment_accepted else "pending_payment",
        payment_note=payment_note,
        expires_at=(
            None
            if payment_accepted
            else current_time
            + timedelta(minutes=settings.PHONE_RESERVATION_EXPIRY_MINUTES)
        ),
        created_by_telegram_id=admin_telegram_id,
        created_at=current_time,
        accepted_at=current_time if payment_accepted else None,
    )
    session.add(res)
    session.flush()

    issued: list[Ticket] = []
    if payment_accepted:
        issued = _issue_phone_reservation_tickets(session, room, res, current_time)

    record_audit_event(
        session,
        event_type="admin_phone_reservation_created",
        actor_type="admin",
        actor_telegram_id=admin_telegram_id,
        room_id=room.id,
        details={
            "reservation_code": res.reservation_code,
            "numbers": unique_nums,
            "payment_accepted": payment_accepted,
        },
    )
    session.flush()
    return res, issued, room


def _issue_phone_reservation_tickets(
    session: Session,
    room: Room,
    res: AdminPhoneReservation,
    now: datetime,
) -> list[Ticket]:
    issued: list[Ticket] = []
    for num in res.selected_numbers:
        ticket = Ticket(
            room_id=room.id,
            user_id=None,
            phone_reservation_id=res.id,
            ticket_number=num,
            stake_minor=room.stake_minor,
            source="admin_phone",
            status="active",
            payout_status="none",
            issued_at=now,
        )
        session.add(ticket)
        issued.append(ticket)
    room.tickets_sold += len(issued)
    if room.tickets_sold >= room.capacity:
        room.status = "closed"
        room.closed_at = now
    session.flush()
    return issued


def accept_phone_reservation(
    session: Session,
    *,
    reservation_id: int,
    admin_telegram_id: int,
    now: Optional[datetime] = None,
) -> tuple[AdminPhoneReservation, list[Ticket], Room]:
    """Mark an unexpired 10-min admin phone reservation as payment accepted."""
    current_time = now or utcnow()
    res = session.scalar(
        select(AdminPhoneReservation).where(AdminPhoneReservation.id == reservation_id)
    )
    if res is None:
        raise NotFoundError(f"Reservation #{reservation_id} not found.")

    room = lock_room(session, res.room_id)
    sync_room_expirations(session, room, now=current_time)
    session.refresh(res)

    if res.status == "expired":
        raise InvalidStateError(
            f"Reservation {res.reservation_code} expired after 10 minutes and numbers were released."
        )
    if res.status != "pending_payment":
        raise InvalidStateError(
            f"Reservation {res.reservation_code} is '{res.status}'."
        )
    if room.status not in ("open", "closed"):
        raise RoomClosedError(f"Room '{room.title}' is {room.status}.")

    res.status = "accepted"
    res.accepted_at = current_time
    issued = _issue_phone_reservation_tickets(session, room, res, current_time)
    record_audit_event(
        session,
        event_type="admin_phone_reservation_accepted",
        actor_type="admin",
        actor_telegram_id=admin_telegram_id,
        room_id=room.id,
        details={"reservation_code": res.reservation_code},
    )
    session.flush()
    return res, issued, room


def reverify_phone_reservation(
    session: Session,
    *,
    settings: Settings,
    reservation_id: int,
    admin_telegram_id: int,
    now: Optional[datetime] = None,
) -> AdminPhoneReservation:
    """Admin re-verifies an active pending phone hold, extending it by another 10 min."""
    current_time = now or utcnow()
    res = session.scalar(
        select(AdminPhoneReservation).where(AdminPhoneReservation.id == reservation_id)
    )
    if res is None:
        raise NotFoundError(f"Reservation #{reservation_id} not found.")
    room = lock_room(session, res.room_id)
    sync_room_expirations(session, room, now=current_time)
    session.refresh(res)

    if res.status != "pending_payment":
        raise InvalidStateError(
            f"Reservation {res.reservation_code} is '{res.status}' and cannot be re-verified."
        )

    res.expires_at = current_time + timedelta(
        minutes=settings.PHONE_RESERVATION_EXPIRY_MINUTES
    )
    res.reverify_count += 1
    record_audit_event(
        session,
        event_type="admin_phone_reservation_reverified",
        actor_type="admin",
        actor_telegram_id=admin_telegram_id,
        room_id=room.id,
        details={
            "reservation_code": res.reservation_code,
            "reverify_count": res.reverify_count,
        },
    )
    session.flush()
    return res


def release_phone_reservation(
    session: Session,
    *,
    reservation_id: int,
    admin_telegram_id: int,
    now: Optional[datetime] = None,
) -> AdminPhoneReservation:
    """Immediately release an unaccepted phone reservation back to Available."""
    current_time = now or utcnow()
    res = session.scalar(
        select(AdminPhoneReservation).where(AdminPhoneReservation.id == reservation_id)
    )
    if res is None:
        raise NotFoundError(f"Reservation #{reservation_id} not found.")
    room = lock_room(session, res.room_id)
    if res.status != "pending_payment":
        raise InvalidStateError(
            f"Reservation {res.reservation_code} cannot be released from '{res.status}'."
        )
    res.status = "released"
    res.released_at = current_time
    record_audit_event(
        session,
        event_type="admin_phone_reservation_released",
        actor_type="admin",
        actor_telegram_id=admin_telegram_id,
        room_id=room.id,
        details={"reservation_code": res.reservation_code},
    )
    session.flush()
    return res


def serialize_room(
    session: Session,
    room: Room,
    *,
    viewer_user_id: Optional[int] = None,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """Build complete UI payload for a room including grid cell statuses and draw winners."""
    current_time = now or utcnow()
    sync_room_expirations(session, room, now=current_time)
    sold_map, reserved_nums = get_room_number_sets(session, room.id, now=current_time)

    my_numbers = sorted(
        num
        for num, t in sold_map.items()
        if viewer_user_id is not None and t.user_id == viewer_user_id
    )
    draw_row = session.scalar(select(Draw).where(Draw.room_id == room.id))
    ends_at = ensure_utc(room.selection_ends_at)
    seconds_remaining: Optional[int] = None
    if ends_at is not None and room.status == "open":
        seconds_remaining = max(0, int((ends_at - current_time).total_seconds()))

    return {
        "id": room.id,
        "round_code": room.round_code,
        "round_number": room.round_number,
        "title": room.title,
        "category_tag": room.category_tag,
        "capacity": room.capacity,
        "tickets_sold": room.tickets_sold,
        "stake_minor": room.stake_minor,
        "currency": room.currency,
        "max_picks_per_user": room.max_picks_per_user,
        "prize_tiers": room.prize_tiers,
        "total_prize_minor": room.total_prize_minor,
        "collected_pot_minor": room.tickets_sold * room.stake_minor,
        "status": room.status,
        "close_mode": "timer" if room.duration_minutes is not None else "manual",
        "duration_minutes": room.duration_minutes,
        "selection_ends_at": ends_at,
        "seconds_remaining": seconds_remaining,
        "sold_numbers": sorted(sold_map.keys()),
        "reserved_numbers": sorted(reserved_nums),
        "my_numbers": my_numbers,
        "video_url": room.video_url,
        "has_telegram_video": bool(room.telegram_video_file_id),
        "draw": (
            {
                "id": draw_row.id,
                "winners": json.loads(draw_row.winners_json),
                "video_url": draw_row.video_url,
                "has_telegram_video": bool(draw_row.telegram_video_file_id),
                "drawn_at": ensure_utc(draw_row.drawn_at),
            }
            if draw_row is not None
            else None
        ),
    }


def close_expired_open_rooms(
    session: Session, now: Optional[datetime] = None
) -> list[dict[str, Any]]:
    """Close any open timed rooms whose countdown reached 0 and return summaries."""
    current_time = now or utcnow()
    candidates = session.scalars(
        select(Room).where(
            Room.status == "open",
            Room.selection_ends_at.is_not(None),
        )
    ).all()
    closed_summaries: list[dict[str, Any]] = []
    for candidate in candidates:
        ends_at = ensure_utc(candidate.selection_ends_at)
        if ends_at is not None and ends_at <= current_time:
            locked = lock_room(session, candidate.id)
            was_open = locked.status == "open"
            sync_room_expirations(session, locked, now=current_time)
            if was_open and locked.status == "closed":
                closed_summaries.append(
                    {
                        "id": locked.id,
                        "title": locked.title,
                        "round_code": locked.round_code,
                        "tickets_sold": locked.tickets_sold,
                        "capacity": locked.capacity,
                    }
                )
    return closed_summaries
