"""Admin-entered draw settlement, wallet/offline payout recording, and video evidence attachment."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Optional
from urllib.parse import parse_qs, urlparse

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.database.models import (
    AdminPhoneReservation,
    Draw,
    Room,
    Ticket,
    User,
    utcnow,
)
from app.services.exceptions import (
    DrawAlreadyExecutedError,
    InvalidStateError,
    NotFoundError,
    RoomClosedError,
    ValidationError,
    record_audit_event,
)
from app.services.registration import format_winner_public_display, lock_user
from app.services.rooms import lock_room, sync_room_expirations
from app.services.wallet import credit_user_wallet_locked

_YOUTUBE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{6,20}$")


@dataclass
class DrawOutcome:
    """Result returned after admin publishes winning numbers for a room."""

    room: Room
    draw: Draw
    winner_records: list[dict[str, Any]]


def extract_youtube_embed_id(url: Optional[str]) -> Optional[str]:
    """Extract YouTube video ID from watch/youtu.be/shorts/embed URLs if applicable."""
    if not url:
        return None
    parsed = urlparse(url.strip())
    host = (parsed.netloc or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if host == "youtu.be":
        vid = parsed.path.lstrip("/").split("/")[0]
        return vid if _YOUTUBE_ID_RE.match(vid) else None
    if host in ("youtube.com", "m.youtube.com", "youtube-nocookie.com"):
        if parsed.path == "/watch":
            vid = (parse_qs(parsed.query).get("v") or [""])[0]
            return vid if _YOUTUBE_ID_RE.match(vid) else None
        for prefix in ("/shorts/", "/embed/", "/live/"):
            if parsed.path.startswith(prefix):
                vid = parsed.path[len(prefix) :].split("/")[0]
                return vid if _YOUTUBE_ID_RE.match(vid) else None
    return None


def validate_video_url(raw_url: Optional[str]) -> Optional[str]:
    """Validate and clean optional video URL (YouTube or direct HTTPS video link)."""
    if raw_url is None:
        return None
    cleaned = raw_url.strip()
    if not cleaned:
        return None
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValidationError("Video URL must be a valid http:// or https:// link.")
    return cleaned


def execute_admin_draw(
    session: Session,
    *,
    settings: Settings,
    room_id: int,
    winning_assignments: list[dict[str, int]],
    admin_telegram_id: int,
    video_url: Optional[str] = None,
    telegram_video_file_id: Optional[str] = None,
    now: Optional[datetime] = None,
) -> DrawOutcome:
    """Publish admin-entered winning numbers, credit wallet winners, and flag offline payouts."""
    current_time = now or utcnow()
    room = lock_room(session, room_id)
    sync_room_expirations(session, room, now=current_time)

    if session.scalar(select(Draw).where(Draw.room_id == room.id)) is not None:
        raise DrawAlreadyExecutedError(f"Room '{room.title}' already has a completed draw.")
    if room.status not in ("open", "closed"):
        raise RoomClosedError(
            f"Room '{room.title}' cannot be drawn from status '{room.status}'."
        )

    tiers = room.prize_tiers
    expected_ranks = {t["rank"]: t["amount_minor"] for t in tiers}

    if len(winning_assignments) != len(expected_ranks):
        raise ValidationError(
            f"Expected {len(expected_ranks)} winning number(s) matching configured prize ranks."
        )

    rank_to_number: dict[int, int] = {}
    seen_numbers: set[int] = set()
    for item in winning_assignments:
        rank = int(item["rank"])
        ticket_number = int(item["ticket_number"])
        if rank not in expected_ranks:
            raise ValidationError(f"Invalid prize rank #{rank} for this room.")
        if rank in rank_to_number:
            raise ValidationError(f"Duplicate assignment for rank #{rank}.")
        if ticket_number in seen_numbers:
            raise ValidationError(
                f"Ticket #{ticket_number} cannot win multiple ranks in the same draw."
            )
        seen_numbers.add(ticket_number)
        rank_to_number[rank] = ticket_number

    tickets = session.scalars(
        select(Ticket).where(Ticket.room_id == room.id)
    ).all()
    if not tickets:
        raise InvalidStateError("Cannot draw a room with zero sold tickets.")

    tickets_by_num = {t.ticket_number: t for t in tickets}
    for rank, num in rank_to_number.items():
        if num not in tickets_by_num:
            raise ValidationError(
                f"Ticket #{num} (Rank #{rank}) was not sold in this room."
            )

    clean_video_url = validate_video_url(video_url)

    # Deadlock-safe lock order: lock winning wallet users in ascending user_id order.
    winning_user_ids = sorted(
        {
            tickets_by_num[num].user_id
            for num in rank_to_number.values()
            if tickets_by_num[num].user_id is not None
        }
    )
    users_by_id: dict[int, User] = {
        uid: lock_user(session, uid) for uid in winning_user_ids
    }

    res_ids = {
        tickets_by_num[num].phone_reservation_id
        for num in rank_to_number.values()
        if tickets_by_num[num].phone_reservation_id is not None
    }
    reservations_by_id: dict[int, AdminPhoneReservation] = (
        {
            r.id: r
            for r in session.scalars(
                select(AdminPhoneReservation).where(
                    AdminPhoneReservation.id.in_(res_ids)
                )
            ).all()
        }
        if res_ids
        else {}
    )

    winner_records: list[dict[str, Any]] = []
    winning_ticket_ids: set[int] = set()

    for rank in sorted(rank_to_number.keys()):
        num = rank_to_number[rank]
        ticket = tickets_by_num[num]
        prize_minor = expected_ranks[rank]
        winning_ticket_ids.add(ticket.id)

        ticket.status = "won"
        ticket.win_rank = rank
        ticket.prize_won_minor = prize_minor

        if ticket.user_id is not None:
            winner_user = users_by_id[ticket.user_id]
            credit_user_wallet_locked(
                session,
                user=winner_user,
                amount_minor=prize_minor,
                tx_type="prize_win",
                reference_code=room.round_code,
                note=f"{room.title} Rank #{rank} (Ticket #{num})",
                now=current_time,
            )
            ticket.payout_status = "credited_wallet"
            public_display = format_winner_public_display(
                winner_user,
                room_id=room.id,
                salt=settings.WINNER_HASH_SALT,
            )
            winner_records.append(
                {
                    "rank": rank,
                    "ticket_id": ticket.id,
                    "ticket_number": num,
                    "prize_minor": prize_minor,
                    "payout_status": "credited_wallet",
                    "user_id": winner_user.id,
                    "telegram_user_id": winner_user.telegram_user_id,
                    "public_display": public_display,
                    "buyer_name": winner_user.first_name or winner_user.username,
                    "buyer_phone": winner_user.phone_number,
                }
            )
        else:
            res = (
                reservations_by_id.get(ticket.phone_reservation_id)
                if ticket.phone_reservation_id
                else None
            )
            ticket.payout_status = "offline_payout_needed"
            buyer_label = res.buyer_name if res else "Phone Buyer"
            winner_records.append(
                {
                    "rank": rank,
                    "ticket_id": ticket.id,
                    "ticket_number": num,
                    "prize_minor": prize_minor,
                    "payout_status": "offline_payout_needed",
                    "user_id": None,
                    "telegram_user_id": None,
                    "public_display": f"Phone Buyer ({buyer_label})",
                    "buyer_name": buyer_label,
                    "buyer_phone": res.buyer_phone if res else None,
                }
            )

    for ticket in tickets:
        if ticket.id not in winning_ticket_ids:
            ticket.status = "lost"

    # Store sanitized public winners in draws.winners_json (without PII phones/IDs).
    public_winners = [
        {
            "rank": w["rank"],
            "ticket_number": w["ticket_number"],
            "prize_minor": w["prize_minor"],
            "payout_status": w["payout_status"],
            "public_display": w["public_display"],
        }
        for w in winner_records
    ]

    draw = Draw(
        room_id=room.id,
        winners_json=json.dumps(public_winners),
        video_url=clean_video_url,
        telegram_video_file_id=telegram_video_file_id,
        drawn_by_telegram_id=admin_telegram_id,
        announcement_sent=False,
        drawn_at=current_time,
    )
    session.add(draw)

    room.status = "drawn"
    room.closed_at = room.closed_at or current_time
    room.drawn_at = current_time
    if clean_video_url:
        room.video_url = clean_video_url
    if telegram_video_file_id:
        room.telegram_video_file_id = telegram_video_file_id

    session.flush()
    record_audit_event(
        session,
        event_type="room_draw_published",
        actor_type="admin",
        actor_telegram_id=admin_telegram_id,
        room_id=room.id,
        details={
            "winners": public_winners,
            "has_video_url": bool(clean_video_url),
            "has_telegram_video": bool(telegram_video_file_id),
        },
    )
    return DrawOutcome(room=room, draw=draw, winner_records=winner_records)


def attach_draw_video(
    session: Session,
    *,
    room_id: int,
    admin_telegram_id: int,
    video_url: Optional[str] = None,
    telegram_video_file_id: Optional[str] = None,
) -> Room:
    """Attach or replace draw video evidence (YouTube link or Telegram video file_id)."""
    room = lock_room(session, room_id)
    clean_url = validate_video_url(video_url) if video_url is not None else room.video_url
    tg_vid = (
        telegram_video_file_id
        if telegram_video_file_id is not None
        else room.telegram_video_file_id
    )
    if not clean_url and not tg_vid:
        raise ValidationError("Provide either a video URL or a Telegram video.")

    room.video_url = clean_url
    room.telegram_video_file_id = tg_vid
    draw = session.scalar(select(Draw).where(Draw.room_id == room.id))
    if draw is not None:
        draw.video_url = clean_url
        draw.telegram_video_file_id = tg_vid

    record_audit_event(
        session,
        event_type="room_video_attached",
        actor_type="admin",
        actor_telegram_id=admin_telegram_id,
        room_id=room.id,
        details={"has_video_url": bool(clean_url), "has_telegram_video": bool(tg_vid)},
    )
    session.flush()
    return room


def mark_offline_ticket_paid(
    session: Session,
    *,
    ticket_id: int,
    admin_telegram_id: int,
) -> Ticket:
    """Mark an offline phone reservation winning ticket as paid out."""
    ticket = session.scalar(select(Ticket).where(Ticket.id == ticket_id))
    if ticket is None:
        raise NotFoundError(f"Ticket #{ticket_id} not found.")
    if ticket.status != "won" or ticket.payout_status != "offline_payout_needed":
        raise InvalidStateError(
            f"Ticket #{ticket.ticket_number} is not awaiting offline payout."
        )
    ticket.payout_status = "offline_paid"
    record_audit_event(
        session,
        event_type="offline_winner_paid",
        actor_type="admin",
        actor_telegram_id=admin_telegram_id,
        room_id=ticket.room_id,
        details={"ticket_id": ticket.id, "ticket_number": ticket.ticket_number},
    )
    session.flush()
    return ticket
