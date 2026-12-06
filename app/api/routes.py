"""FastAPI public, admin, Telegram webhook, and SMS Forwarder webhook endpoints."""

from __future__ import annotations

import json
import secrets
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select, text
from sqlalchemy.orm import Session, sessionmaker
from telegram import Update

from app.config import Settings
from app.database.connection import write_transaction
from app.database.models import AuditEvent, Lottery, SmsTransaction, User, ensure_utc
from app.services.draw import execute_draw_locked
from app.services.exceptions import (
    DrawAlreadyExecutedError,
    LotteryClosedError,
    NotFoundError,
    OrderExpiredError,
    OrderStateError,
    TicketAlreadyTakenError,
    TicketLimitExceededError,
    TicketReservedError,
    ValidationError,
    parse_major_to_minor,
)
from app.services.lottery import (
    close_lottery,
    create_lottery,
    get_active_lottery,
    get_lottery_board,
    lock_lottery,
    open_lottery,
)
from app.services.notifications import (
    notify_draw_result,
    notify_order_confirmed,
    notify_sms_escalation,
)
from app.services.orders import approve_order_manually, reject_order_manually
from app.services.registration import mask_phone_for_display
from app.services.sms import process_incoming_sms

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


def _require_admin_api(request: Request) -> None:
    settings, _ = _deps(request)
    _verify_shared_secret(
        request.headers.get("X-Admin-API-Key"),
        settings.ADMIN_API_KEY,
        label="ADMIN_API_KEY",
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
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid SMS webhook token.",
        )


class CreateLotteryRequest(BaseModel):
    """Admin payload for creating a lottery."""

    title: str
    capacity: int = 25
    ticket_price_minor: Optional[int] = None
    ticket_price_etb: Optional[str | int | float] = None
    prize_amount_minor: Optional[int] = None
    prize_amount_etb: Optional[str | int | float] = None
    prize_description: str = ""
    currency: str = "ETB"
    max_tickets_per_user: Optional[int] = 1
    auto_draw_on_full: bool = True
    open_immediately: bool = False
    created_by_telegram_id: int = 0


class ReviewOrderRequest(BaseModel):
    """Optional note when manually approving or rejecting an order."""

    admin_telegram_id: int = 0
    review_note: Optional[str] = None
    sms_transaction_id: Optional[int] = None


class SmsForwarderPayload(BaseModel):
    """JSON body sent by the Android SMS Forwarder app (zero custom headers)."""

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
    """Zero-DB liveness endpoint so external keep-alives do not wake serverless Neon compute."""
    settings, _ = _deps(request)
    return {"status": "ok", "bot_mode": settings.BOT_MODE}


@router.get("/health")
def health(request: Request) -> dict[str, Any]:
    """Liveness and database connectivity check."""
    settings, session_factory = _deps(request)
    try:
        with session_factory() as session:
            session.execute(text("SELECT 1"))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Database unavailable: {exc}",
        ) from exc

    return {
        "status": "ok",
        "database": "connected",
        "bot_mode": settings.BOT_MODE,
    }


@router.get("/lotteries")
def list_lotteries(request: Request) -> list[dict[str, Any]]:
    """List lotteries with privacy-safe summary metadata."""
    settings, session_factory = _deps(request)
    with session_factory() as session:
        lotteries = session.scalars(select(Lottery).order_by(Lottery.id.desc())).all()
        return [get_lottery_board(session, lot.id, settings) for lot in lotteries]


@router.get("/lotteries/active")
def active_lottery(request: Request) -> dict[str, Any]:
    """Return the active open (or latest) lottery board."""
    settings, session_factory = _deps(request)
    with session_factory() as session:
        lottery = get_active_lottery(session)
        if lottery is None:
            raise HTTPException(status_code=404, detail="No lotteries found.")
        return get_lottery_board(session, lottery.id, settings)


@router.get("/lotteries/{lottery_id}")
def get_lottery(lottery_id: int, request: Request) -> dict[str, Any]:
    """Return privacy-safe status and draw proof for a specific lottery."""
    settings, session_factory = _deps(request)
    with session_factory() as session:
        try:
            return get_lottery_board(session, lottery_id, settings)
        except NotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/admin/lotteries", status_code=status.HTTP_201_CREATED)
def admin_create_lottery(
    payload: CreateLotteryRequest, request: Request
) -> dict[str, Any]:
    """Create a new lottery with betting price and winning prize."""
    _require_admin_api(request)
    settings, session_factory = _deps(request)

    try:
        ticket_price_minor = (
            payload.ticket_price_minor
            if payload.ticket_price_minor is not None
            else (
                parse_major_to_minor(payload.ticket_price_etb)
                if payload.ticket_price_etb is not None
                else 0
            )
        )
        prize_amount_minor = (
            payload.prize_amount_minor
            if payload.prize_amount_minor is not None
            else (
                parse_major_to_minor(payload.prize_amount_etb)
                if payload.prize_amount_etb is not None
                else 0
            )
        )
        with session_factory() as session:
            with write_transaction(session):
                lottery = create_lottery(
                    session,
                    title=payload.title,
                    prize_description=payload.prize_description,
                    prize_amount_minor=prize_amount_minor,
                    ticket_price_minor=ticket_price_minor,
                    currency=payload.currency,
                    capacity=payload.capacity,
                    max_tickets_per_user=payload.max_tickets_per_user,
                    auto_draw_on_full=payload.auto_draw_on_full,
                    created_by_telegram_id=payload.created_by_telegram_id,
                    open_immediately=payload.open_immediately,
                )
            return get_lottery_board(session, lottery.id, settings)
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/admin/lotteries/{lottery_id}/open")
def admin_open_lottery(lottery_id: int, request: Request) -> dict[str, Any]:
    """Open a draft or closed (un-drawn) lottery."""
    _require_admin_api(request)
    settings, session_factory = _deps(request)
    try:
        with session_factory() as session:
            with write_transaction(session):
                open_lottery(session, lottery_id=lottery_id, actor_telegram_id=0)
            return get_lottery_board(session, lottery_id, settings)
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except LotteryClosedError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/admin/lotteries/{lottery_id}/close")
def admin_close_lottery(lottery_id: int, request: Request) -> dict[str, Any]:
    """Close an open lottery."""
    _require_admin_api(request)
    settings, session_factory = _deps(request)
    try:
        with session_factory() as session:
            with write_transaction(session):
                close_lottery(session, lottery_id=lottery_id, actor_telegram_id=0)
            return get_lottery_board(session, lottery_id, settings)
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except LotteryClosedError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/admin/lotteries/{lottery_id}/draw")
async def admin_draw_lottery(lottery_id: int, request: Request) -> dict[str, Any]:
    """Execute a manual exactly-once draw and send post-commit announcements."""
    _require_admin_api(request)
    settings, session_factory = _deps(request)
    try:
        with session_factory() as session:
            with write_transaction(session):
                lottery = lock_lottery(session, lottery_id)
                draw_result = execute_draw_locked(
                    session,
                    lottery=lottery,
                    actor_telegram_id=None,
                    actor_type="admin_api",
                    settings=settings,
                )
        outbound_bot = getattr(request.app.state, "outbound_bot", None)
        await notify_draw_result(outbound_bot, session_factory, settings, draw_result)
        with session_factory() as session:
            return get_lottery_board(session, lottery_id, settings)
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (DrawAlreadyExecutedError, LotteryClosedError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:
        if exc.__class__.__name__ == "NoEligibleTicketsError":
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        raise


@router.get("/admin/lotteries/{lottery_id}/audit")
def admin_lottery_audit(lottery_id: int, request: Request) -> list[dict[str, Any]]:
    """List append-only audit events for a lottery."""
    _require_admin_api(request)
    _, session_factory = _deps(request)
    with session_factory() as session:
        lottery = session.scalar(select(Lottery).where(Lottery.id == lottery_id))
        if lottery is None:
            raise HTTPException(status_code=404, detail=f"Lottery #{lottery_id} not found.")
        events = session.scalars(
            select(AuditEvent)
            .where(AuditEvent.lottery_id == lottery_id)
            .order_by(AuditEvent.id.asc())
        ).all()
        return [
            {
                "id": ev.id,
                "event_type": ev.event_type,
                "actor_type": ev.actor_type,
                "actor_telegram_id": ev.actor_telegram_id,
                "details": json.loads(ev.details_json),
                "created_at": ensure_utc(ev.created_at),
            }
            for ev in events
        ]


@router.get("/admin/sms-transactions")
def admin_list_sms_transactions(request: Request) -> list[dict[str, Any]]:
    """Inspect recent parsed Telebirr SMS transactions."""
    _require_admin_api(request)
    _, session_factory = _deps(request)
    with session_factory() as session:
        rows = session.scalars(
            select(SmsTransaction).order_by(SmsTransaction.id.desc()).limit(100)
        ).all()
        return [
            {
                "id": r.id,
                "tx_number": r.tx_number,
                "sender": r.sender,
                "sim": r.sim,
                "payer_masked_phone": r.payer_masked_phone,
                "amount_minor": r.amount_minor,
                "currency": r.currency,
                "status": r.status,
                "matched_order_id": r.matched_order_id,
                "notes": r.notes,
                "sms_timestamp": ensure_utc(r.sms_timestamp),
                "processed_at": ensure_utc(r.processed_at),
            }
            for r in rows
        ]


@router.post("/admin/orders/{order_id}/approve")
async def admin_approve_order(
    order_id: int, payload: ReviewOrderRequest, request: Request
) -> dict[str, Any]:
    """Manually approve an order via Admin API."""
    _require_admin_api(request)
    settings, session_factory = _deps(request)
    try:
        with session_factory() as session:
            with write_transaction(session):
                outcome = approve_order_manually(
                    session,
                    settings=settings,
                    order_id=order_id,
                    admin_telegram_id=payload.admin_telegram_id,
                    review_note=payload.review_note,
                    sms_transaction_id=payload.sms_transaction_id,
                )
        outbound_bot = getattr(request.app.state, "outbound_bot", None)
        await notify_order_confirmed(outbound_bot, session_factory, settings, outcome)
        return {
            "order_id": outcome.order.id,
            "order_code": outcome.order.order_code,
            "status": outcome.order.status,
            "ticket_numbers": [t.ticket_number for t in outcome.tickets],
            "draw_triggered": outcome.draw_result is not None,
        }
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (
        OrderStateError,
        OrderExpiredError,
        LotteryClosedError,
        TicketAlreadyTakenError,
        TicketReservedError,
        TicketLimitExceededError,
    ) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/admin/orders/{order_id}/reject")
async def admin_reject_order(
    order_id: int, payload: ReviewOrderRequest, request: Request
) -> dict[str, Any]:
    """Manually reject an order via Admin API."""
    _require_admin_api(request)
    _, session_factory = _deps(request)
    try:
        with session_factory() as session:
            with write_transaction(session):
                order = reject_order_manually(
                    session,
                    order_id=order_id,
                    admin_telegram_id=payload.admin_telegram_id,
                    review_note=payload.review_note,
                )
                buyer = session.scalar(select(User).where(User.id == order.user_id))
        outbound_bot = getattr(request.app.state, "outbound_bot", None)
        if outbound_bot is not None and buyer is not None:
            try:
                await outbound_bot.send_message(
                    chat_id=buyer.telegram_user_id,
                    text=f"❌ Order {order.order_code} was rejected ({payload.review_note or 'Rejected by admin'}).",
                )
            except Exception:
                pass
        return {
            "order_id": order.id,
            "order_code": order.order_code,
            "status": order.status,
        }
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except OrderStateError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/telegram/webhook")
async def telegram_webhook(request: Request) -> dict[str, bool]:
    """Handle Telegram Bot API webhook updates."""
    settings, _ = _deps(request)
    if settings.BOT_MODE != "webhook":
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Telegram webhook mode is disabled.",
        )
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
    if result.confirmation is not None:
        await notify_order_confirmed(
            outbound_bot, session_factory, settings, result.confirmation
        )
    elif result.outcome in (
        "ambiguous",
        "late_conflict_needs_review",
        "ignored_amount_mismatch",
        "unmatched",
    ):
        await notify_sms_escalation(
            outbound_bot,
            settings,
            outcome=result.outcome,
            tx_number=result.tx_number,
            amount_minor=result.amount_minor,
            currency=result.currency,
            payer_masked_phone=result.payer_masked_phone,
            conflict_order_code=result.conflict_order_code,
            conflict_user_telegram_id=result.conflict_user_telegram_id,
            reason=result.reason,
        )

    response: dict[str, Any] = {
        "status": result.outcome,
        "tx_number": result.tx_number,
        "sms_transaction_id": result.sms_transaction_id,
        "masked_sender": mask_phone_for_display(payload.sender)
        if len(payload.sender.strip()) > 4
        else payload.sender.strip(),
        "reason": result.reason,
    }
    if result.confirmation is not None:
        response["order_code"] = result.confirmation.order.order_code
        response["ticket_numbers"] = [
            t.ticket_number for t in result.confirmation.tickets
        ]
        response["draw_triggered"] = result.confirmation.draw_result is not None
    return response


@router.post("/webhooks/sms")
async def sms_webhook_root(
    payload: SmsForwarderPayload,
    request: Request,
    token: Optional[str] = Query(default=None),
) -> dict[str, Any]:
    """Single SMS Forwarder webhook endpoint (supports optional ?token= query param)."""
    return await _handle_sms_forwarder(
        request, payload, path_token=None, query_token=token
    )


@router.post("/webhooks/sms/{path_token}")
async def sms_webhook_with_token(
    path_token: str,
    payload: SmsForwarderPayload,
    request: Request,
) -> dict[str, Any]:
    """Single SMS Forwarder webhook endpoint with short URL path token."""
    return await _handle_sms_forwarder(
        request, payload, path_token=path_token, query_token=None
    )
