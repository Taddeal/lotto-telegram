"""FastAPI routes for Telegram Mini App, Admin controls, SMS Forwarder webhook, and video streaming."""

from __future__ import annotations

import secrets
from typing import Any, Literal, Optional

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select, text
from sqlalchemy.orm import Session, sessionmaker
from telegram import Update

from app.api.auth import resolve_admin_actor_id, resolve_authenticated_user
from app.bot.keyboards import (
    admin_deposit_review_keyboard,
    admin_withdrawal_review_keyboard,
)
from app.config import Settings
from app.database.connection import write_transaction
from app.database.models import (
    AdminPhoneReservation,
    DepositRequest,
    DepositScreenshot,
    Draw,
    Room,
    SmsTransaction,
    Ticket,
    User,
    WalletLedgerTx,
    WithdrawalRequest,
    ensure_utc,
    utcnow,
)
from app.services.draw import (
    attach_draw_video,
    execute_admin_draw,
    extract_youtube_embed_id,
    mark_offline_ticket_paid,
)
from app.services.exceptions import (
    DomainError,
    DrawAlreadyExecutedError,
    InsufficientBalanceError,
    InvalidStateError,
    NotFoundError,
    PhoneRequiredError,
    RoomClosedError,
    RoomFullError,
    TicketAlreadyTakenError,
    TicketLimitExceededError,
    TicketReservedError,
    ValidationError,
    format_minor_amount,
    parse_major_to_minor,
)
from app.services.notifications import (
    notify_draw_published,
    notify_wallet_deposit_credited,
    safe_send,
)
from app.services.registration import mask_phone_for_display
from app.services.rooms import (
    accept_phone_reservation,
    buy_room_tickets,
    close_room,
    create_phone_reservation,
    create_room,
    open_room,
    release_phone_reservation,
    reverify_phone_reservation,
    serialize_room,
    sync_room_expirations,
)
from app.services.sms import process_incoming_sms
from app.services.wallet import (
    approve_deposit_manually,
    approve_withdrawal_manually,
    claim_deposit_tx_ref,
    create_screenshot_deposit,
    create_withdrawal_request,
    reject_deposit_manually,
    reject_withdrawal_manually,
)

router = APIRouter()


def _deps(request: Request) -> tuple[Settings, sessionmaker[Session]]:
    return request.app.state.settings, request.app.state.session_factory


def _verify_shared_secret(
    provided: Optional[str], expected: Optional[str], *, label: str
) -> None:
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"{label} is not configured.",
        )
    if not provided or not secrets.compare_digest(provided, expected):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Invalid {label}.",
        )


def _verify_sms_url_token(
    settings: Settings, path_token: Optional[str], query_token: Optional[str]
) -> None:
    if not settings.SMS_WEBHOOK_TOKEN:
        return
    candidate = path_token if path_token is not None else query_token
    if not candidate or not secrets.compare_digest(
        candidate, settings.SMS_WEBHOOK_TOKEN
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Invalid SMS webhook token."
        )


def _enrich_room_payload(payload: dict[str, Any]) -> dict[str, Any]:
    video_url = payload.get("video_url") or (
        payload["draw"]["video_url"] if payload.get("draw") else None
    )
    payload["youtube_embed_id"] = extract_youtube_embed_id(video_url)
    return payload


class BuyNumbersRequest(BaseModel):
    numbers: list[int]


class ClaimTxRequest(BaseModel):
    tx_ref: str
    expected_amount_etb: Optional[str | int | float] = None


class WithdrawRequestBody(BaseModel):
    amount_minor: Optional[int] = None
    amount_etb: Optional[str | int | float] = None


class PrizeTierInput(BaseModel):
    rank: int
    amount_minor: Optional[int] = None
    amount_etb: Optional[str | int | float] = None


class CreateRoomRequest(BaseModel):
    title: str
    category_tag: str = "Zema"
    capacity: int
    stake_minor: Optional[int] = None
    stake_etb: Optional[str | int | float] = None
    total_prize_minor: Optional[int] = None
    total_prize_etb: Optional[str | int | float] = None
    prize_tiers: Optional[list[PrizeTierInput]] = None
    max_picks_per_user: int
    close_mode: Optional[Literal["manual", "timer"]] = None
    duration_minutes: Optional[int] = None
    open_immediately: bool = False


class OpenRoomRequest(BaseModel):
    close_mode: Optional[Literal["manual", "timer"]] = None
    duration_minutes: Optional[int] = None


class PhoneReservationRequest(BaseModel):
    numbers: list[int]
    buyer_name: str
    buyer_phone: Optional[str] = None
    payment_accepted: bool = False
    payment_note: Optional[str] = None


class WinningAssignmentInput(BaseModel):
    rank: int
    ticket_number: int


class DrawRoomRequest(BaseModel):
    winning_assignments: list[WinningAssignmentInput]
    video_url: Optional[str] = None


class AttachVideoRequest(BaseModel):
    video_url: str


class ApproveDepositBody(BaseModel):
    amount_minor: Optional[int] = None
    amount_etb: Optional[str | int | float] = None
    review_note: Optional[str] = None


class ReviewBody(BaseModel):
    payout_tx_ref: Optional[str] = None
    review_note: Optional[str] = None


class SmsForwarderPayload(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    sender: str = Field(alias="from")
    text: str
    sent_stamp: Optional[int] = Field(default=None, alias="sentStamp")
    received_stamp: Optional[int] = Field(default=None, alias="receivedStamp")
    sim: Optional[str] = None

    @field_validator("sent_stamp", "received_stamp", mode="before")
    @classmethod
    def _coerce_stamp(cls, value: Any) -> Optional[int]:
        if value is None or value == "":
            return None
        return int(float(value))


@router.get("/ping")
def ping(request: Request) -> dict[str, Any]:
    """Zero-DB liveness check for external uptime monitors."""
    settings, _ = _deps(request)
    return {"status": "ok", "bot_mode": settings.BOT_MODE}


@router.get("/health")
def health(request: Request) -> dict[str, Any]:
    """Database connectivity health check."""
    settings, session_factory = _deps(request)
    try:
        with session_factory() as session:
            session.execute(text("SELECT 1"))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Database unavailable: {exc}",
        ) from exc
    return {"status": "ok", "database": "connected", "bot_mode": settings.BOT_MODE}


@router.get("/api/me")
def api_me(request: Request) -> dict[str, Any]:
    """Return authenticated Mini App user profile, phone status, and wallet balances."""
    settings, _ = _deps(request)
    user = resolve_authenticated_user(request)
    assert user is not None
    return {
        "id": user.id,
        "telegram_user_id": user.telegram_user_id,
        "username": user.username,
        "first_name": user.first_name,
        "last_name": user.last_name,
        "phone_verified": bool(user.phone_number),
        "masked_phone": mask_phone_for_display(user.phone_number),
        "main_balance_minor": user.main_balance_minor,
        "reserved_balance_minor": user.reserved_balance_minor,
        "is_admin": user.telegram_user_id in settings.ADMIN_IDS,
        "telebirr_merchant_phone": settings.TELEBIRR_MERCHANT_PHONE,
        "telebirr_merchant_name": settings.TELEBIRR_MERCHANT_NAME,
        "min_withdrawal_minor": settings.MIN_WITHDRAWAL_MINOR,
    }


_SAFE_IMAGE_TYPES = frozenset(
    {"image/jpeg", "image/png", "image/webp", "image/gif"}
)


def _resolve_safe_image_mime(raw: bytes, declared: Optional[str]) -> str:
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if raw.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    cleaned = (declared or "").split(";")[0].strip().lower()
    if cleaned == "image/jpg":
        return "image/jpeg"
    if cleaned in _SAFE_IMAGE_TYPES:
        return cleaned
    return "image/jpeg"


@router.get("/api/rooms")
def api_list_rooms(request: Request) -> list[dict[str, Any]]:
    """List active Game Lobby rooms (open first, then closed awaiting draw); excludes draft and drawn."""
    _, session_factory = _deps(request)
    user = resolve_authenticated_user(request)
    assert user is not None

    with session_factory() as session:
        with write_transaction(session):
            rooms = session.scalars(
                select(Room)
                .where(Room.status.in_(("open", "closed")))
                .order_by(Room.id.desc())
                .limit(50)
            ).all()
            payloads = [
                _enrich_room_payload(
                    serialize_room(session, r, viewer_user_id=user.id)
                )
                for r in rooms
            ]
            payloads.sort(key=lambda item: (0 if item["status"] == "open" else 1, -item["id"]))
            return payloads


@router.get("/api/rooms/{room_id}")
def api_get_room(room_id: int, request: Request) -> dict[str, Any]:
    """Get detailed number grid and prize info for a room."""
    _, session_factory = _deps(request)
    user = resolve_authenticated_user(request)
    assert user is not None
    with session_factory() as session:
        with write_transaction(session):
            room = session.scalar(select(Room).where(Room.id == room_id))
            if room is None:
                raise HTTPException(status_code=404, detail=f"Room #{room_id} not found.")
            return _enrich_room_payload(
                serialize_room(session, room, viewer_user_id=user.id)
            )


@router.post("/api/rooms/{room_id}/buy")
def api_buy_numbers(
    room_id: int, payload: BuyNumbersRequest, request: Request
) -> Any:
    """Validate wallet balance and instantly buy selected room numbers."""
    _, session_factory = _deps(request)
    user = resolve_authenticated_user(request)
    assert user is not None
    try:
        with session_factory() as session:
            with write_transaction(session):
                room, tickets, updated_user = buy_room_tickets(
                    session,
                    room_id=room_id,
                    user_id=user.id,
                    numbers=payload.numbers,
                )
                room_payload = _enrich_room_payload(
                    serialize_room(session, room, viewer_user_id=updated_user.id)
                )
                return {
                    "purchased_numbers": [t.ticket_number for t in tickets],
                    "main_balance_minor": updated_user.main_balance_minor,
                    "room": room_payload,
                }
    except InsufficientBalanceError as exc:
        return JSONResponse(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            content={
                "code": "insufficient_balance",
                "detail": str(exc),
                "required_minor": exc.required_minor,
                "current_minor": exc.current_minor,
                "shortfall_minor": exc.shortfall_minor,
            },
        )
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PhoneRequiredError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except (
        ValidationError,
        RoomClosedError,
        RoomFullError,
        TicketLimitExceededError,
        TicketAlreadyTakenError,
        TicketReservedError,
    ) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/api/history")
def api_history(request: Request) -> dict[str, Any]:
    """Return user's ticket history, KPI totals, and admin-uploaded draw video links."""
    _, session_factory = _deps(request)
    user = resolve_authenticated_user(request)
    assert user is not None

    with session_factory() as session:
        tickets = session.scalars(
            select(Ticket)
            .where(Ticket.user_id == user.id)
            .order_by(Ticket.issued_at.desc(), Ticket.id.desc())
        ).all()
        room_ids = {t.room_id for t in tickets}
        rooms_by_id = (
            {
                r.id: r
                for r in session.scalars(select(Room).where(Room.id.in_(room_ids))).all()
            }
            if room_ids
            else {}
        )
        draws_by_room = (
            {
                d.room_id: d
                for d in session.scalars(
                    select(Draw).where(Draw.room_id.in_(room_ids))
                ).all()
            }
            if room_ids
            else {}
        )

        items = []
        total_wins = 0
        total_prizes_minor = 0
        for t in tickets:
            room = rooms_by_id.get(t.room_id)
            draw = draws_by_room.get(t.room_id)
            video_url = (draw.video_url if draw and draw.video_url else None) or (
                room.video_url if room else None
            )
            has_tg_video = bool(
                (draw and draw.telegram_video_file_id)
                or (room and room.telegram_video_file_id)
            )
            if t.status == "won":
                total_wins += 1
                total_prizes_minor += t.prize_won_minor
            items.append(
                {
                    "id": t.id,
                    "room_id": t.room_id,
                    "room_title": room.title if room else f"Room #{t.room_id}",
                    "round_code": room.round_code if room else "",
                    "ticket_number": t.ticket_number,
                    "stake_minor": t.stake_minor,
                    "status": t.status,
                    "win_rank": t.win_rank,
                    "prize_won_minor": t.prize_won_minor,
                    "payout_status": t.payout_status,
                    "issued_at": ensure_utc(t.issued_at),
                    "video_url": video_url,
                    "youtube_embed_id": extract_youtube_embed_id(video_url),
                    "has_telegram_video": has_tg_video,
                }
            )

        return {
            "summary": {
                "total_tickets": len(tickets),
                "total_wins": total_wins,
                "total_prizes_minor": total_prizes_minor,
            },
            "items": items,
        }


@router.get("/api/wallet")
def api_wallet(request: Request) -> dict[str, Any]:
    """Return wallet balances, ledger transactions, deposits, and withdrawal requests."""
    settings, session_factory = _deps(request)
    user = resolve_authenticated_user(request)
    assert user is not None

    with session_factory() as session:
        fresh_user = session.scalar(select(User).where(User.id == user.id))
        assert fresh_user is not None
        ledger = session.scalars(
            select(WalletLedgerTx)
            .where(WalletLedgerTx.user_id == fresh_user.id)
            .order_by(WalletLedgerTx.id.desc())
            .limit(40)
        ).all()
        deposits = session.scalars(
            select(DepositRequest)
            .where(DepositRequest.user_id == fresh_user.id)
            .order_by(DepositRequest.id.desc())
            .limit(20)
        ).all()
        withdrawals = session.scalars(
            select(WithdrawalRequest)
            .where(WithdrawalRequest.user_id == fresh_user.id)
            .order_by(WithdrawalRequest.id.desc())
            .limit(20)
        ).all()

        return {
            "main_balance_minor": fresh_user.main_balance_minor,
            "reserved_balance_minor": fresh_user.reserved_balance_minor,
            "min_withdrawal_minor": settings.MIN_WITHDRAWAL_MINOR,
            "phone_verified": bool(fresh_user.phone_number),
            "masked_phone": mask_phone_for_display(fresh_user.phone_number),
            "telebirr_merchant_phone": settings.TELEBIRR_MERCHANT_PHONE,
            "telebirr_merchant_name": settings.TELEBIRR_MERCHANT_NAME,
            "transactions": [
                {
                    "id": tx.id,
                    "tx_type": tx.tx_type,
                    "direction": tx.direction,
                    "amount_minor": tx.amount_minor,
                    "balance_after_minor": tx.balance_after_minor,
                    "reserved_after_minor": tx.reserved_after_minor,
                    "reference_code": tx.reference_code,
                    "note": tx.note,
                    "created_at": ensure_utc(tx.created_at),
                }
                for tx in ledger
            ],
            "deposits": [
                {
                    "id": d.id,
                    "deposit_code": d.deposit_code,
                    "method": d.method,
                    "status": d.status,
                    "expected_amount_minor": d.expected_amount_minor,
                    "credited_amount_minor": d.credited_amount_minor,
                    "claimed_tx_ref": d.claimed_tx_ref,
                    "review_note": d.review_note,
                    "created_at": ensure_utc(d.created_at),
                }
                for d in deposits
            ],
            "withdrawals": [
                {
                    "id": w.id,
                    "withdrawal_code": w.withdrawal_code,
                    "amount_minor": w.amount_minor,
                    "destination_phone": mask_phone_for_display(w.destination_phone),
                    "status": w.status,
                    "payout_tx_ref": w.payout_tx_ref,
                    "review_note": w.review_note,
                    "created_at": ensure_utc(w.created_at),
                }
                for w in withdrawals
            ],
        }


@router.post("/api/wallet/deposits/claim-tx")
async def api_claim_deposit_tx(payload: ClaimTxRequest, request: Request) -> dict[str, Any]:
    """Two-Way Telebirr Tx ID claim for wallet deposit."""
    _, session_factory = _deps(request)
    user = resolve_authenticated_user(request)
    assert user is not None

    try:
        expected_minor = (
            parse_major_to_minor(payload.expected_amount_etb)
            if payload.expected_amount_etb is not None and str(payload.expected_amount_etb).strip()
            else None
        )
        with session_factory() as session:
            with write_transaction(session):
                dep, sms = claim_deposit_tx_ref(
                    session,
                    user_id=user.id,
                    raw_tx_ref=payload.tx_ref,
                    expected_amount_minor=expected_minor,
                )
                refreshed = session.scalar(select(User).where(User.id == user.id))
                assert refreshed is not None
                new_bal = refreshed.main_balance_minor
                tg_id = refreshed.telegram_user_id
    except PhoneRequiredError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except (ValidationError, InvalidStateError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    if sms is not None:
        outbound_bot = getattr(request.app.state, "outbound_bot", None)
        await notify_wallet_deposit_credited(
            outbound_bot,
            telegram_user_id=tg_id,
            amount_minor=dep.credited_amount_minor or 0,
            new_balance_minor=new_bal,
            tx_ref=dep.verified_tx_ref,
        )

    return {
        "deposit_code": dep.deposit_code,
        "status": dep.status,
        "credited_amount_minor": dep.credited_amount_minor,
        "claimed_tx_ref": dep.claimed_tx_ref,
        "main_balance_minor": new_bal,
    }


@router.post("/api/wallet/deposits/screenshot")
async def api_upload_deposit_screenshot(
    request: Request,
    file: UploadFile = File(...),
    expected_amount_etb: Optional[str] = Form(default=None),
    claimed_tx_ref: Optional[str] = Form(default=None),
    caption: Optional[str] = Form(default=None),
) -> dict[str, Any]:
    """Upload payment screenshot from Mini App; forwards photo to admins via Telegram."""
    settings, session_factory = _deps(request)
    user = resolve_authenticated_user(request)
    assert user is not None

    file_bytes = await file.read()
    if not file_bytes or len(file_bytes) > 5 * 1024 * 1024:
        raise HTTPException(
            status_code=400, detail="Screenshot must be non-empty and <= 5 MB."
        )

    try:
        expected_minor = (
            parse_major_to_minor(expected_amount_etb)
            if expected_amount_etb and expected_amount_etb.strip()
            else None
        )
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    outbound_bot = getattr(request.app.state, "outbound_bot", None)
    tg_file_id = f"miniapp_upload:{secrets.token_hex(6)}"
    safe_mime = _resolve_safe_image_mime(file_bytes, file.content_type)

    try:
        with session_factory() as session:
            with write_transaction(session):
                dep = create_screenshot_deposit(
                    session,
                    user_id=user.id,
                    screenshot_file_id=tg_file_id,
                    screenshot_bytes=file_bytes,
                    screenshot_content_type=safe_mime,
                    expected_amount_minor=expected_minor,
                    caption=caption,
                    claimed_tx_ref=claimed_tx_ref,
                )
    except PhoneRequiredError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except (ValidationError, InvalidStateError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    if outbound_bot is not None and settings.ADMIN_IDS:
        amt_txt = (
            format_minor_amount(expected_minor)
            if expected_minor is not None
            else "Not specified"
        )
        admin_caption = (
            f"🕵️ Mini App Deposit Screenshot\n"
            f"Code: {dep.deposit_code} (ID: {dep.id})\n"
            f"User: @{user.username or 'none'} ({user.telegram_user_id})\n"
            f"Phone: {user.phone_number}\n"
            f"Expected: {amt_txt}\n"
            f"Claimed Tx: {dep.claimed_tx_ref or '-'}"
        )
        for admin_id in settings.ADMIN_IDS:
            try:
                sent = await outbound_bot.send_photo(
                    chat_id=admin_id,
                    photo=file_bytes,
                    caption=admin_caption,
                    reply_markup=admin_deposit_review_keyboard(dep.id),
                )
                if sent.photo:
                    with session_factory() as session:
                        with write_transaction(session):
                            row = session.scalar(
                                select(DepositRequest).where(DepositRequest.id == dep.id)
                            )
                            if row is not None:
                                row.screenshot_file_id = sent.photo[-1].file_id
            except Exception:
                pass

    return {
        "deposit_code": dep.deposit_code,
        "status": dep.status,
    }


@router.post("/api/wallet/withdraw")
async def api_withdraw(payload: WithdrawRequestBody, request: Request) -> dict[str, Any]:
    """Request withdrawal from main balance -> reserved balance pending admin payout."""
    settings, session_factory = _deps(request)
    user = resolve_authenticated_user(request)
    assert user is not None

    try:
        amount_minor = (
            payload.amount_minor
            if payload.amount_minor is not None
            else parse_major_to_minor(payload.amount_etb or "")
        )
        with session_factory() as session:
            with write_transaction(session):
                wd, updated_user = create_withdrawal_request(
                    session,
                    settings=settings,
                    user_id=user.id,
                    amount_minor=amount_minor,
                )
    except PhoneRequiredError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except InsufficientBalanceError as exc:
        raise HTTPException(status_code=402, detail=str(exc)) from exc
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    outbound_bot = getattr(request.app.state, "outbound_bot", None)
    if outbound_bot is not None:
        alert_txt = (
            f"💸 Withdrawal Request {wd.withdrawal_code}\n"
            f"Amount: {format_minor_amount(wd.amount_minor)}\n"
            f"Telebirr To: {wd.destination_phone}\n"
            f"User: @{user.username or 'none'} ({user.telegram_user_id})"
        )
        for admin_id in settings.ADMIN_IDS:
            try:
                await outbound_bot.send_message(
                    chat_id=admin_id,
                    text=alert_txt,
                    reply_markup=admin_withdrawal_review_keyboard(wd.id),
                )
            except Exception:
                pass

    return {
        "withdrawal_code": wd.withdrawal_code,
        "status": wd.status,
        "amount_minor": wd.amount_minor,
        "main_balance_minor": updated_user.main_balance_minor,
        "reserved_balance_minor": updated_user.reserved_balance_minor,
    }


@router.get("/api/videos/{room_id}")
async def api_stream_telegram_video(room_id: int, request: Request) -> Response:
    """Stream Telegram-uploaded draw video cleanly inside Mini App <video> player."""
    _, session_factory = _deps(request)
    resolve_authenticated_user(request)
    with session_factory() as session:
        room = session.scalar(select(Room).where(Room.id == room_id))
        draw = session.scalar(select(Draw).where(Draw.room_id == room_id))
        file_id = (
            draw.telegram_video_file_id if draw and draw.telegram_video_file_id else None
        ) or (room.telegram_video_file_id if room else None)

    if not file_id:
        raise HTTPException(status_code=404, detail="No Telegram video attached to this room.")
    outbound_bot = getattr(request.app.state, "outbound_bot", None)
    if outbound_bot is None:
        raise HTTPException(status_code=503, detail="Telegram bot client unavailable.")
    tg_file = await outbound_bot.get_file(file_id)
    data = await tg_file.download_as_bytearray()
    return Response(content=bytes(data), media_type="video/mp4")


# ---------------------------------------------------------------------------
# Admin Endpoints (Authorized via Mini App ADMIN_IDS initData OR X-Admin-API-Key)
# ---------------------------------------------------------------------------


@router.get("/api/admin/overview")
def api_admin_overview(
    request: Request, _admin_id: int = Depends(resolve_admin_actor_id)
) -> dict[str, Any]:
    """Return full operational dashboard data for admins."""
    _, session_factory = _deps(request)
    now = utcnow()
    with session_factory() as session:
        with write_transaction(session):
            rooms = session.scalars(
                select(Room).order_by(Room.id.desc()).limit(30)
            ).all()
            room_payloads = [
                _enrich_room_payload(serialize_room(session, r, now=now))
                for r in rooms
            ]

            pending_deps = session.scalars(
                select(DepositRequest)
                .where(
                    DepositRequest.status.in_(
                        ("pending_tx", "pending_admin_review")
                    )
                )
                .order_by(DepositRequest.id.desc())
                .limit(50)
            ).all()
            pending_wds = session.scalars(
                select(WithdrawalRequest)
                .where(WithdrawalRequest.status == "pending")
                .order_by(WithdrawalRequest.id.desc())
                .limit(50)
            ).all()
            phone_res = session.scalars(
                select(AdminPhoneReservation)
                .order_by(AdminPhoneReservation.id.desc())
                .limit(50)
            ).all()
            offline_tickets = session.scalars(
                select(Ticket)
                .where(
                    Ticket.status == "won",
                    Ticket.payout_status == "offline_payout_needed",
                )
                .order_by(Ticket.id.desc())
            ).all()
            sms_rows = session.scalars(
                select(SmsTransaction)
                .order_by(SmsTransaction.id.desc())
                .limit(30)
            ).all()

            user_ids = {d.user_id for d in pending_deps} | {
                w.user_id for w in pending_wds
            }
            users_by_id = (
                {
                    u.id: u
                    for u in session.scalars(
                        select(User).where(User.id.in_(user_ids))
                    ).all()
                }
                if user_ids
                else {}
            )
            res_ids = {
                t.phone_reservation_id
                for t in offline_tickets
                if t.phone_reservation_id is not None
            }
            res_by_id = (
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
            rooms_by_id = {r.id: r for r in rooms}
            dep_ids = [d.id for d in pending_deps]
            screenshot_dep_ids = (
                set(
                    session.scalars(
                        select(DepositScreenshot.deposit_id).where(
                            DepositScreenshot.deposit_id.in_(dep_ids)
                        )
                    ).all()
                )
                if dep_ids
                else set()
            )

            return {
                "rooms": room_payloads,
                "pending_deposits": [
                    {
                        "id": d.id,
                        "deposit_code": d.deposit_code,
                        "method": d.method,
                        "status": d.status,
                        "expected_amount_minor": d.expected_amount_minor,
                        "claimed_tx_ref": d.claimed_tx_ref,
                        "screenshot_caption": d.screenshot_caption,
                        "has_screenshot": (d.id in screenshot_dep_ids)
                        or bool(
                            d.screenshot_file_id
                            and not d.screenshot_file_id.startswith("miniapp_upload:")
                        ),
                        "user_phone": (
                            users_by_id[d.user_id].phone_number
                            if d.user_id in users_by_id
                            else None
                        ),
                        "username": (
                            users_by_id[d.user_id].username
                            if d.user_id in users_by_id
                            else None
                        ),
                        "created_at": ensure_utc(d.created_at),
                    }
                    for d in pending_deps
                ],
                "pending_withdrawals": [
                    {
                        "id": w.id,
                        "withdrawal_code": w.withdrawal_code,
                        "amount_minor": w.amount_minor,
                        "destination_phone": w.destination_phone,
                        "username": (
                            users_by_id[w.user_id].username
                            if w.user_id in users_by_id
                            else None
                        ),
                        "created_at": ensure_utc(w.created_at),
                    }
                    for w in pending_wds
                ],
                "phone_reservations": [
                    {
                        "id": pr.id,
                        "room_id": pr.room_id,
                        "room_title": (
                            rooms_by_id[pr.room_id].title
                            if pr.room_id in rooms_by_id
                            else f"Room #{pr.room_id}"
                        ),
                        "reservation_code": pr.reservation_code,
                        "numbers": pr.selected_numbers,
                        "buyer_name": pr.buyer_name,
                        "buyer_phone": pr.buyer_phone,
                        "status": pr.status,
                        "reverify_count": pr.reverify_count,
                        "expires_at": ensure_utc(pr.expires_at),
                        "seconds_remaining": (
                            max(
                                0,
                                int(
                                    (
                                        ensure_utc(pr.expires_at) - now
                                    ).total_seconds()
                                ),
                            )
                            if pr.status == "pending_payment"
                            and pr.expires_at is not None
                            else None
                        ),
                    }
                    for pr in phone_res
                ],
                "offline_payouts": [
                    {
                        "ticket_id": t.id,
                        "room_id": t.room_id,
                        "room_title": (
                            rooms_by_id[t.room_id].title
                            if t.room_id in rooms_by_id
                            else f"Room #{t.room_id}"
                        ),
                        "ticket_number": t.ticket_number,
                        "win_rank": t.win_rank,
                        "prize_won_minor": t.prize_won_minor,
                        "buyer_name": (
                            res_by_id[t.phone_reservation_id].buyer_name
                            if t.phone_reservation_id in res_by_id
                            else "Phone Buyer"
                        ),
                        "buyer_phone": (
                            res_by_id[t.phone_reservation_id].buyer_phone
                            if t.phone_reservation_id in res_by_id
                            else None
                        ),
                    }
                    for t in offline_tickets
                ],
                "sms_transactions": [
                    {
                        "id": s.id,
                        "tx_number": s.tx_number,
                        "payer_masked_phone": s.payer_masked_phone,
                        "amount_minor": s.amount_minor,
                        "status": s.status,
                        "matched_user_id": s.matched_user_id,
                        "processed_at": ensure_utc(s.processed_at),
                    }
                    for s in sms_rows
                ],
            }


@router.post("/api/admin/rooms", status_code=status.HTTP_201_CREATED)
def api_admin_create_room(
    payload: CreateRoomRequest,
    request: Request,
    admin_id: int = Depends(resolve_admin_actor_id),
) -> dict[str, Any]:
    """Create a room requiring capacity, ticket price, max picks, total prize, and close mode (default manual)."""
    _, session_factory = _deps(request)
    try:
        if payload.stake_minor is not None:
            stake_minor = payload.stake_minor
        elif payload.stake_etb is not None and str(payload.stake_etb).strip() != "":
            stake_minor = parse_major_to_minor(payload.stake_etb)
        else:
            raise ValidationError("Ticket price is required and must be > 0.")

        total_prize_minor: Optional[int] = None
        if payload.total_prize_minor is not None:
            total_prize_minor = payload.total_prize_minor
        elif (
            payload.total_prize_etb is not None
            and str(payload.total_prize_etb).strip() != ""
        ):
            total_prize_minor = parse_major_to_minor(payload.total_prize_etb)

        tiers: Optional[list[dict[str, int]]] = None
        if payload.prize_tiers:
            tiers = []
            for t in payload.prize_tiers:
                if t.amount_minor is not None:
                    amt = t.amount_minor
                elif t.amount_etb is not None and str(t.amount_etb).strip() != "":
                    amt = parse_major_to_minor(t.amount_etb)
                else:
                    raise ValidationError(
                        f"Prize amount for Rank #{t.rank} cannot be empty."
                    )
                tiers.append({"rank": t.rank, "amount_minor": amt})

        with session_factory() as session:
            with write_transaction(session):
                room = create_room(
                    session,
                    title=payload.title,
                    category_tag=payload.category_tag,
                    capacity=payload.capacity,
                    stake_minor=stake_minor,
                    prize_tiers=tiers,
                    total_prize_minor=total_prize_minor,
                    max_picks_per_user=payload.max_picks_per_user,
                    close_mode=payload.close_mode,
                    duration_minutes=payload.duration_minutes,
                    created_by_telegram_id=admin_id,
                    open_immediately=payload.open_immediately,
                )
                return _enrich_room_payload(serialize_room(session, room))
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/admin/rooms/{room_id}/open")
def api_admin_open_room(
    room_id: int,
    payload: OpenRoomRequest,
    request: Request,
    admin_id: int = Depends(resolve_admin_actor_id),
) -> dict[str, Any]:
    """Start/open a room for number selection (manual or timed)."""
    _, session_factory = _deps(request)
    try:
        with session_factory() as session:
            with write_transaction(session):
                room = open_room(
                    session,
                    room_id=room_id,
                    admin_telegram_id=admin_id,
                    close_mode=payload.close_mode,
                    duration_minutes=payload.duration_minutes,
                )
                return _enrich_room_payload(serialize_room(session, room))
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (RoomClosedError, RoomFullError, ValidationError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/api/admin/rooms/{room_id}/close")
def api_admin_close_room(
    room_id: int,
    request: Request,
    admin_id: int = Depends(resolve_admin_actor_id),
) -> dict[str, Any]:
    """Close number selection prior to publishing winning numbers."""
    _, session_factory = _deps(request)
    try:
        with session_factory() as session:
            with write_transaction(session):
                room = close_room(session, room_id=room_id, admin_telegram_id=admin_id)
                return _enrich_room_payload(serialize_room(session, room))
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RoomClosedError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/api/admin/rooms/{room_id}/phone-reservations", status_code=201)
def api_admin_create_phone_reservation(
    room_id: int,
    payload: PhoneReservationRequest,
    request: Request,
    admin_id: int = Depends(resolve_admin_actor_id),
) -> dict[str, Any]:
    """Reserve numbers for a phone request (accepted immediately or 10-min unaccepted hold)."""
    settings, session_factory = _deps(request)
    try:
        with session_factory() as session:
            with write_transaction(session):
                res, tickets, room = create_phone_reservation(
                    session,
                    settings=settings,
                    room_id=room_id,
                    numbers=payload.numbers,
                    buyer_name=payload.buyer_name,
                    buyer_phone=payload.buyer_phone,
                    payment_accepted=payload.payment_accepted,
                    admin_telegram_id=admin_id,
                    payment_note=payload.payment_note,
                )
                return {
                    "id": res.id,
                    "reservation_code": res.reservation_code,
                    "status": res.status,
                    "numbers": res.selected_numbers,
                    "expires_at": ensure_utc(res.expires_at),
                    "issued_ticket_count": len(tickets),
                    "room": _enrich_room_payload(serialize_room(session, room)),
                }
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (
        ValidationError,
        RoomClosedError,
        RoomFullError,
        TicketAlreadyTakenError,
        TicketReservedError,
    ) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/api/admin/phone-reservations/{reservation_id}/accept")
def api_admin_accept_phone_reservation(
    reservation_id: int,
    request: Request,
    admin_id: int = Depends(resolve_admin_actor_id),
) -> dict[str, Any]:
    """Mark an unexpired 10-min phone reservation as Payment Accepted."""
    _, session_factory = _deps(request)
    try:
        with session_factory() as session:
            with write_transaction(session):
                res, tickets, room = accept_phone_reservation(
                    session, reservation_id=reservation_id, admin_telegram_id=admin_id
                )
                return {
                    "id": res.id,
                    "status": res.status,
                    "issued_ticket_numbers": [t.ticket_number for t in tickets],
                    "room_tickets_sold": room.tickets_sold,
                }
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (InvalidStateError, RoomClosedError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/api/admin/phone-reservations/{reservation_id}/reverify")
def api_admin_reverify_phone_reservation(
    reservation_id: int,
    request: Request,
    admin_id: int = Depends(resolve_admin_actor_id),
) -> dict[str, Any]:
    """Re-verify an active phone reservation hold for another 10 minutes."""
    settings, session_factory = _deps(request)
    try:
        with session_factory() as session:
            with write_transaction(session):
                res = reverify_phone_reservation(
                    session,
                    settings=settings,
                    reservation_id=reservation_id,
                    admin_telegram_id=admin_id,
                )
                return {
                    "id": res.id,
                    "status": res.status,
                    "reverify_count": res.reverify_count,
                    "expires_at": ensure_utc(res.expires_at),
                }
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except InvalidStateError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/api/admin/phone-reservations/{reservation_id}/release")
def api_admin_release_phone_reservation(
    reservation_id: int,
    request: Request,
    admin_id: int = Depends(resolve_admin_actor_id),
) -> dict[str, Any]:
    """Release an unaccepted phone reservation immediately."""
    _, session_factory = _deps(request)
    try:
        with session_factory() as session:
            with write_transaction(session):
                res = release_phone_reservation(
                    session, reservation_id=reservation_id, admin_telegram_id=admin_id
                )
                return {"id": res.id, "status": res.status}
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except InvalidStateError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/api/admin/rooms/{room_id}/draw")
async def api_admin_draw_room(
    room_id: int,
    payload: DrawRoomRequest,
    request: Request,
    admin_id: int = Depends(resolve_admin_actor_id),
) -> dict[str, Any]:
    """Enter winning ticket number(s) per rank, credit wallet winners, and flag offline payouts."""
    settings, session_factory = _deps(request)
    try:
        assignments = [
            {"rank": a.rank, "ticket_number": a.ticket_number}
            for a in payload.winning_assignments
        ]
        with session_factory() as session:
            with write_transaction(session):
                outcome = execute_admin_draw(
                    session,
                    settings=settings,
                    room_id=room_id,
                    winning_assignments=assignments,
                    admin_telegram_id=admin_id,
                    video_url=payload.video_url,
                )
                room_payload = _enrich_room_payload(serialize_room(session, outcome.room))
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (
        DrawAlreadyExecutedError,
        RoomClosedError,
        InvalidStateError,
        ValidationError,
    ) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    outbound_bot = getattr(request.app.state, "outbound_bot", None)
    await notify_draw_published(outbound_bot, settings, outcome)
    return {
        "room": room_payload,
        "winners": outcome.winner_records,
    }


@router.patch("/api/admin/rooms/{room_id}/video")
def api_admin_attach_video_url(
    room_id: int,
    payload: AttachVideoRequest,
    request: Request,
    admin_id: int = Depends(resolve_admin_actor_id),
) -> dict[str, Any]:
    """Attach a YouTube or video URL to a room/draw."""
    _, session_factory = _deps(request)
    try:
        with session_factory() as session:
            with write_transaction(session):
                room = attach_draw_video(
                    session,
                    room_id=room_id,
                    admin_telegram_id=admin_id,
                    video_url=payload.video_url,
                )
                return _enrich_room_payload(serialize_room(session, room))
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/admin/rooms/{room_id}/video-upload")
async def api_admin_upload_video_file(
    room_id: int,
    request: Request,
    file: UploadFile = File(...),
    admin_id: int = Depends(resolve_admin_actor_id),
) -> dict[str, Any]:
    """Direct video upload stored permanently in Telegram cloud and streamed via /api/videos/{room_id}."""
    settings, session_factory = _deps(request)
    video_bytes = await file.read()
    if not video_bytes or len(video_bytes) > 20 * 1024 * 1024:
        raise HTTPException(
            status_code=400, detail="Direct video upload must be non-empty and <= 20 MB."
        )

    outbound_bot = getattr(request.app.state, "outbound_bot", None)
    tg_file_id: Optional[str] = None
    target_chat = admin_id or (settings.ADMIN_IDS[0] if settings.ADMIN_IDS else None)
    if outbound_bot is not None and target_chat:
        sent = await outbound_bot.send_video(
            chat_id=target_chat,
            video=video_bytes,
            caption=f"Draw video stored for Room #{room_id}",
        )
        if sent.video:
            tg_file_id = sent.video.file_id
    else:
        tg_file_id = f"mock_tg_video:{secrets.token_hex(6)}"

    if not tg_file_id:
        raise HTTPException(status_code=500, detail="Failed to store video in Telegram.")

    try:
        with session_factory() as session:
            with write_transaction(session):
                room = attach_draw_video(
                    session,
                    room_id=room_id,
                    admin_telegram_id=admin_id,
                    telegram_video_file_id=tg_file_id,
                )
                return _enrich_room_payload(serialize_room(session, room))
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/api/admin/tickets/{ticket_id}/mark-offline-paid")
def api_admin_mark_offline_paid(
    ticket_id: int,
    request: Request,
    admin_id: int = Depends(resolve_admin_actor_id),
) -> dict[str, Any]:
    """Mark an offline phone reservation winning ticket as paid out."""
    _, session_factory = _deps(request)
    try:
        with session_factory() as session:
            with write_transaction(session):
                ticket = mark_offline_ticket_paid(
                    session, ticket_id=ticket_id, admin_telegram_id=admin_id
                )
                return {
                    "ticket_id": ticket.id,
                    "ticket_number": ticket.ticket_number,
                    "payout_status": ticket.payout_status,
                }
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except InvalidStateError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/api/admin/deposits/{deposit_id}/screenshot")
async def api_admin_get_deposit_screenshot(
    deposit_id: int,
    request: Request,
    _admin_id: int = Depends(resolve_admin_actor_id),
) -> Response:
    """Serve uploaded deposit receipt screenshot image directly to admin inside Mini App."""
    _, session_factory = _deps(request)
    with session_factory() as session:
        dep = session.scalar(
            select(DepositRequest).where(DepositRequest.id == deposit_id)
        )
        if dep is None:
            raise HTTPException(
                status_code=404, detail=f"Deposit #{deposit_id} not found."
            )
        ss = session.scalar(
            select(DepositScreenshot).where(DepositScreenshot.deposit_id == deposit_id)
        )
        if ss is not None:
            media_type = _resolve_safe_image_mime(ss.image_bytes, ss.content_type)
            return Response(
                content=ss.image_bytes,
                media_type=media_type,
                headers={
                    "X-Content-Type-Options": "nosniff",
                    "Cache-Control": "private, max-age=300",
                },
            )
        tg_file_id = dep.screenshot_file_id

    if tg_file_id and not tg_file_id.startswith("miniapp_upload:"):
        outbound_bot = getattr(request.app.state, "outbound_bot", None)
        if outbound_bot is None:
            raise HTTPException(
                status_code=503, detail="Telegram bot client unavailable."
            )
        tg_file = await outbound_bot.get_file(tg_file_id)
        data = bytes(await tg_file.download_as_bytearray())
        media_type = _resolve_safe_image_mime(data, None)
        return Response(
            content=data,
            media_type=media_type,
            headers={
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "private, max-age=300",
            },
        )

    raise HTTPException(
        status_code=404, detail="No screenshot image stored for this deposit."
    )


@router.post("/api/admin/deposits/{deposit_id}/approve")
async def api_admin_approve_deposit(
    deposit_id: int,
    payload: ApproveDepositBody,
    request: Request,
    admin_id: int = Depends(resolve_admin_actor_id),
) -> dict[str, Any]:
    """Manually approve a pending deposit and credit user wallet."""
    _, session_factory = _deps(request)
    try:
        amount_minor = (
            payload.amount_minor
            if payload.amount_minor is not None
            else parse_major_to_minor(payload.amount_etb or "")
        )
        with session_factory() as session:
            with write_transaction(session):
                dep, buyer = approve_deposit_manually(
                    session,
                    deposit_id=deposit_id,
                    amount_minor=amount_minor,
                    admin_telegram_id=admin_id,
                    review_note=payload.review_note,
                )
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (ValidationError, InvalidStateError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    outbound_bot = getattr(request.app.state, "outbound_bot", None)
    await notify_wallet_deposit_credited(
        outbound_bot,
        telegram_user_id=buyer.telegram_user_id,
        amount_minor=dep.credited_amount_minor or 0,
        new_balance_minor=buyer.main_balance_minor,
        tx_ref=dep.deposit_code,
    )
    return {
        "deposit_code": dep.deposit_code,
        "status": dep.status,
        "credited_amount_minor": dep.credited_amount_minor,
    }


@router.post("/api/admin/deposits/{deposit_id}/reject")
async def api_admin_reject_deposit(
    deposit_id: int,
    payload: ReviewBody,
    request: Request,
    admin_id: int = Depends(resolve_admin_actor_id),
) -> dict[str, Any]:
    """Reject a pending deposit request."""
    _, session_factory = _deps(request)
    try:
        with session_factory() as session:
            with write_transaction(session):
                dep, buyer = reject_deposit_manually(
                    session,
                    deposit_id=deposit_id,
                    admin_telegram_id=admin_id,
                    review_note=payload.review_note,
                )
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except InvalidStateError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    outbound_bot = getattr(request.app.state, "outbound_bot", None)
    await safe_send(
        outbound_bot,
        buyer.telegram_user_id,
        f"❌ Deposit {dep.deposit_code} was rejected ({dep.review_note}).",
    )
    return {"deposit_code": dep.deposit_code, "status": dep.status}


@router.post("/api/admin/withdrawals/{withdrawal_id}/approve")
async def api_admin_approve_withdrawal(
    withdrawal_id: int,
    payload: ReviewBody,
    request: Request,
    admin_id: int = Depends(resolve_admin_actor_id),
) -> dict[str, Any]:
    """Mark manual Telebirr payout completed and clear reserved funds."""
    _, session_factory = _deps(request)
    try:
        with session_factory() as session:
            with write_transaction(session):
                wd, buyer = approve_withdrawal_manually(
                    session,
                    withdrawal_id=withdrawal_id,
                    admin_telegram_id=admin_id,
                    payout_tx_ref=payload.payout_tx_ref,
                    review_note=payload.review_note,
                )
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except InvalidStateError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    outbound_bot = getattr(request.app.state, "outbound_bot", None)
    await safe_send(
        outbound_bot,
        buyer.telegram_user_id,
        f"✅ Withdrawal {wd.withdrawal_code} ({format_minor_amount(wd.amount_minor)}) sent to {wd.destination_phone}!",
    )
    return {"withdrawal_code": wd.withdrawal_code, "status": wd.status}


@router.post("/api/admin/withdrawals/{withdrawal_id}/reject")
async def api_admin_reject_withdrawal(
    withdrawal_id: int,
    payload: ReviewBody,
    request: Request,
    admin_id: int = Depends(resolve_admin_actor_id),
) -> dict[str, Any]:
    """Reject withdrawal and return reserved balance back to Main Balance."""
    _, session_factory = _deps(request)
    try:
        with session_factory() as session:
            with write_transaction(session):
                wd, buyer = reject_withdrawal_manually(
                    session,
                    withdrawal_id=withdrawal_id,
                    admin_telegram_id=admin_id,
                    review_note=payload.review_note,
                )
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except InvalidStateError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    outbound_bot = getattr(request.app.state, "outbound_bot", None)
    await safe_send(
        outbound_bot,
        buyer.telegram_user_id,
        f"❌ Withdrawal {wd.withdrawal_code} was rejected ({wd.review_note}). {format_minor_amount(wd.amount_minor)} returned to your Main Balance.",
    )
    return {"withdrawal_code": wd.withdrawal_code, "status": wd.status}


@router.post("/telegram/webhook")
async def telegram_webhook(request: Request) -> dict[str, bool]:
    """Receive Telegram Bot API updates in webhook mode."""
    settings, _ = _deps(request)
    if settings.BOT_MODE != "webhook":
        raise HTTPException(status_code=404, detail="Webhook mode is disabled.")
    if settings.TELEGRAM_WEBHOOK_SECRET:
        _verify_shared_secret(
            request.headers.get("X-Telegram-Bot-Api-Secret-Token"),
            settings.TELEGRAM_WEBHOOK_SECRET,
            label="TELEGRAM_WEBHOOK_SECRET",
        )
    bot_app = getattr(request.app.state, "bot_app", None)
    if bot_app is None:
        raise HTTPException(status_code=503, detail="Bot application not initialized.")
    data = await request.json()
    update = Update.de_json(data, bot_app.bot)
    await bot_app.process_update(update)
    return {"ok": True}


async def _handle_sms_forwarder(
    request: Request,
    payload: SmsForwarderPayload,
    path_token: Optional[str] = None,
    query_token: Optional[str] = None,
) -> dict[str, Any]:
    settings, session_factory = _deps(request)
    _verify_sms_url_token(settings, path_token, query_token)

    result = process_incoming_sms(
        session_factory,
        settings,
        sender=payload.sender,
        text=payload.text,
        sent_stamp_ms=payload.sent_stamp,
        received_stamp_ms=payload.received_stamp,
        sim=payload.sim,
    )

    outbound_bot = getattr(request.app.state, "outbound_bot", None)
    if result.outcome == "matched" and result.credited_telegram_id is not None:
        await notify_wallet_deposit_credited(
            outbound_bot,
            telegram_user_id=result.credited_telegram_id,
            amount_minor=result.amount_minor or 0,
            new_balance_minor=result.new_balance_minor or 0,
            tx_ref=result.tx_number,
        )
    elif result.outcome in ("ambiguous", "unmatched") and outbound_bot is not None:
        amt_txt = (
            format_minor_amount(result.amount_minor)
            if result.amount_minor is not None
            else "unknown"
        )
        for admin_id in settings.ADMIN_IDS:
            await safe_send(
                outbound_bot,
                admin_id,
                f"⚠️ Unmatched/Ambiguous Telebirr Deposit SMS ({result.outcome})\n"
                f"Tx ID: {result.tx_number}\nAmount: {amt_txt}\nFrom: {result.payer_masked_phone}",
            )

    return {
        "status": result.outcome,
        "tx_number": result.tx_number,
        "sms_transaction_id": result.sms_transaction_id,
        "amount_minor": result.amount_minor,
        "credited_user_id": result.credited_user_id,
        "new_balance_minor": result.new_balance_minor,
        "reason": result.reason,
    }


@router.post("/webhooks/sms")
async def sms_webhook_root(
    payload: SmsForwarderPayload,
    request: Request,
    token: Optional[str] = Query(default=None),
) -> dict[str, Any]:
    """Single SMS Forwarder webhook endpoint (optional ?token=)."""
    return await _handle_sms_forwarder(
        request, payload, path_token=None, query_token=token
    )


@router.post("/webhooks/sms/{path_token}")
async def sms_webhook_with_token(
    path_token: str, payload: SmsForwarderPayload, request: Request
) -> dict[str, Any]:
    """Single SMS Forwarder webhook endpoint with URL path token."""
    return await _handle_sms_forwarder(
        request, payload, path_token=path_token, query_token=None
    )
