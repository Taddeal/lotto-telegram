"""Telebirr SMS Forwarder parser, deduplication, exact-amount matcher, and Option A late reclaim."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.database.connection import write_transaction
from app.database.models import LotteryOrder, SmsTransaction, User, ensure_utc, utcnow
from app.services.exceptions import (
    DomainError,
    parse_major_to_minor,
    record_audit_event,
)
from app.services.lottery import lock_lottery
from app.services.orders import (
    OrderConfirmationOutcome,
    confirm_order_locked,
    expire_stale_orders,
)
from app.services.registration import mask_phone_for_display, match_ethiopian_phone_mask

_GREETING_RE = re.compile(
    r"(?:^|\r?\n)\s*Dear\s+([^\r\n]+?)\s*(?:\r?\n|$)", re.IGNORECASE
)
_TELEBIRR_CREDIT_RE = re.compile(
    r"You\s+have\s+received\s+(?P<currency>[A-Z]{3})\s+(?P<amount>[\d,]+(?:\.\d{1,2})?)\s+"
    r"from\s+(?P<payer>.+?)\((?P<phone>[^)]+)\)\s+on\s+"
    r"(?P<dt>\d{2}/\d{2}/\d{4}\s+\d{2}:\d{2}:\d{2})\.?\s*"
    r"Your\s+transaction\s+number\s+is\s+(?P<tx>[A-Za-z0-9]+)",
    re.IGNORECASE | re.DOTALL,
)


@dataclass
class ParsedTelebirrSms:
    """Structured fields extracted from a Telebirr credit SMS."""

    sender: str
    receiver_name: Optional[str]
    payer_name: str
    payer_masked_phone: str
    amount_minor: int
    currency: str
    tx_number: str
    sms_timestamp: datetime
    sim: Optional[str]
    sent_stamp_ms: Optional[int]
    received_stamp_ms: Optional[int]
    raw_text_hash: str


@dataclass
class SmsProcessingResult:
    """Outcome of processing a single SMS forwarder webhook hit."""

    outcome: str
    tx_number: Optional[str] = None
    sms_transaction_id: Optional[int] = None
    confirmation: Optional[OrderConfirmationOutcome] = None
    conflict_order_id: Optional[int] = None
    conflict_order_code: Optional[str] = None
    conflict_user_telegram_id: Optional[int] = None
    amount_minor: Optional[int] = None
    currency: str = "ETB"
    payer_masked_phone: Optional[str] = None
    reason: Optional[str] = None


def parse_telebirr_credit_sms(
    *,
    sender: str,
    text: str,
    sim: Optional[str] = None,
    sent_stamp_ms: Optional[int] = None,
    received_stamp_ms: Optional[int] = None,
    timezone_offset_hours: int = 3,
) -> Optional[ParsedTelebirrSms]:
    """Parse a Telebirr incoming payment SMS; return None for non-credit messages."""
    body = text or ""
    match = _TELEBIRR_CREDIT_RE.search(body)
    if match is None:
        return None

    amount_minor = parse_major_to_minor(match.group("amount"))
    if amount_minor <= 0:
        return None

    greeting_match = _GREETING_RE.search(body)
    receiver_name = greeting_match.group(1).strip() if greeting_match else None

    local_tz = timezone(timedelta(hours=timezone_offset_hours))
    local_dt = datetime.strptime(match.group("dt"), "%d/%m/%Y %H:%M:%S")
    sms_timestamp_utc = local_dt.replace(tzinfo=local_tz).astimezone(timezone.utc)

    raw_hash = hashlib.sha256(body.encode("utf-8")).hexdigest()
    return ParsedTelebirrSms(
        sender=sender.strip(),
        receiver_name=receiver_name,
        payer_name=match.group("payer").strip(),
        payer_masked_phone=match.group("phone").strip(),
        amount_minor=amount_minor,
        currency=match.group("currency").upper(),
        tx_number=match.group("tx").strip().upper(),
        sms_timestamp=sms_timestamp_utc,
        sim=sim.strip() if sim else None,
        sent_stamp_ms=sent_stamp_ms,
        received_stamp_ms=received_stamp_ms,
        raw_text_hash=raw_hash,
    )


def _record_sms_transaction(
    session: Session,
    *,
    parsed: ParsedTelebirrSms,
    status: str,
    matched_order_id: Optional[int] = None,
    notes: Optional[str] = None,
    now: datetime,
) -> SmsTransaction:
    sms_row = SmsTransaction(
        tx_number=parsed.tx_number,
        sender=parsed.sender,
        sim=parsed.sim,
        receiver_name=parsed.receiver_name,
        payer_name=parsed.payer_name,
        payer_masked_phone=parsed.payer_masked_phone,
        amount_minor=parsed.amount_minor,
        currency=parsed.currency,
        sms_timestamp=parsed.sms_timestamp,
        sent_stamp_ms=parsed.sent_stamp_ms,
        received_stamp_ms=parsed.received_stamp_ms,
        raw_text_hash=parsed.raw_text_hash,
        status=status,
        matched_order_id=matched_order_id,
        notes=notes,
        created_at=now,
        processed_at=now,
    )
    session.add(sms_row)
    session.flush()
    return sms_row


def _find_phone_matches(
    session: Session, orders: list[LotteryOrder], masked_phone: str
) -> list[tuple[LotteryOrder, User]]:
    if not orders:
        return []
    user_ids = {order.user_id for order in orders}
    users_by_id = {
        user.id: user
        for user in session.scalars(select(User).where(User.id.in_(user_ids))).all()
    }
    matched: list[tuple[LotteryOrder, User]] = []
    for order in orders:
        user = users_by_id.get(order.user_id)
        if user is not None and match_ethiopian_phone_mask(
            user.phone_number, masked_phone
        ):
            matched.append((order, user))
    return matched


def process_incoming_sms(
    session_factory: sessionmaker[Session],
    settings: Settings,
    *,
    sender: str,
    text: str,
    sent_stamp_ms: Optional[int] = None,
    received_stamp_ms: Optional[int] = None,
    sim: Optional[str] = None,
    now: Optional[datetime] = None,
) -> SmsProcessingResult:
    """Validate, deduplicate, and match an incoming SMS forwarder webhook payload."""
    current_time = now or utcnow()
    clean_sender = (sender or "").strip()
    allowed_senders = {s.casefold() for s in settings.ALLOWED_SMS_SENDERS}
    if allowed_senders and clean_sender.casefold() not in allowed_senders:
        with session_factory() as session:
            with write_transaction(session):
                record_audit_event(
                    session,
                    event_type="sms_ignored_sender",
                    actor_type="sms_webhook",
                    details={"masked_sender": mask_phone_for_display(clean_sender)},
                )
        return SmsProcessingResult(
            outcome="ignored_sender",
            reason="Sender not in ALLOWED_SMS_SENDERS.",
        )

    allowed_sims = {s.casefold() for s in settings.ALLOWED_SMS_SIMS}
    clean_sim = (sim or "").strip()
    if allowed_sims and clean_sim.casefold() not in allowed_sims:
        with session_factory() as session:
            with write_transaction(session):
                record_audit_event(
                    session,
                    event_type="sms_ignored_sim",
                    actor_type="sms_webhook",
                    details={"sender": clean_sender, "sim": clean_sim},
                )
        return SmsProcessingResult(
            outcome="ignored_sim", reason="SIM slot not in ALLOWED_SMS_SIMS."
        )

    parsed = parse_telebirr_credit_sms(
        sender=clean_sender,
        text=text,
        sim=clean_sim or None,
        sent_stamp_ms=sent_stamp_ms,
        received_stamp_ms=received_stamp_ms,
        timezone_offset_hours=settings.SMS_TIMEZONE_OFFSET_HOURS,
    )
    if parsed is None:
        with session_factory() as session:
            with write_transaction(session):
                record_audit_event(
                    session,
                    event_type="sms_ignored_non_credit",
                    actor_type="sms_webhook",
                    details={"sender": clean_sender, "sim": clean_sim or None},
                )
        return SmsProcessingResult(
            outcome="ignored_non_credit",
            reason="SMS is not a Telebirr incoming payment confirmation.",
        )

    expected_name = settings.TELEBIRR_EXPECTED_RECEIVER_NAME
    if expected_name:
        actual_name = (parsed.receiver_name or "").strip()
        if actual_name.casefold() != expected_name.strip().casefold():
            with session_factory() as session:
                with write_transaction(session):
                    record_audit_event(
                        session,
                        event_type="sms_receiver_mismatch",
                        actor_type="sms_webhook",
                        details={
                            "tx_number": parsed.tx_number,
                            "actual_receiver": actual_name,
                        },
                    )
            return SmsProcessingResult(
                outcome="ignored_receiver_mismatch",
                tx_number=parsed.tx_number,
                reason="Receiver greeting does not match TELEBIRR_EXPECTED_RECEIVER_NAME.",
            )

    with session_factory() as session:
        with write_transaction(session):
            existing = session.scalar(
                select(SmsTransaction).where(
                    SmsTransaction.tx_number == parsed.tx_number
                )
            )
            if existing is not None:
                return SmsProcessingResult(
                    outcome="duplicate",
                    tx_number=existing.tx_number,
                    sms_transaction_id=existing.id,
                    amount_minor=existing.amount_minor,
                    currency=existing.currency,
                    payer_masked_phone=existing.payer_masked_phone,
                    reason="Duplicate transaction number ignored.",
                )

            try:
                with session.begin_nested():
                    return _reconcile_parsed_sms(
                        session, settings=settings, parsed=parsed, now=current_time
                    )
            except IntegrityError:
                existing_after_race = session.scalar(
                    select(SmsTransaction).where(
                        SmsTransaction.tx_number == parsed.tx_number
                    )
                )
                return SmsProcessingResult(
                    outcome="duplicate",
                    tx_number=parsed.tx_number,
                    sms_transaction_id=(
                        existing_after_race.id if existing_after_race else None
                    ),
                    amount_minor=parsed.amount_minor,
                    currency=parsed.currency,
                    payer_masked_phone=parsed.payer_masked_phone,
                    reason="Concurrent duplicate transaction number ignored.",
                )


def _reconcile_parsed_sms(
    session: Session,
    *,
    settings: Settings,
    parsed: ParsedTelebirrSms,
    now: datetime,
) -> SmsProcessingResult:
    reclaim_cutoff = now - timedelta(minutes=settings.LATE_PAYMENT_RECLAIM_MINUTES)

    # Priority 0: Order already manually confirmed with this claimed/verified Tx ID.
    already_confirmed = session.scalar(
        select(LotteryOrder)
        .where(
            LotteryOrder.status == "confirmed",
            (LotteryOrder.verified_tx_ref == parsed.tx_number)
            | (LotteryOrder.claimed_tx_ref == parsed.tx_number),
        )
        .order_by(LotteryOrder.id.desc())
    )
    if already_confirmed is not None:
        sms_row = _record_sms_transaction(
            session,
            parsed=parsed,
            status="manually_resolved",
            matched_order_id=already_confirmed.id,
            notes="Order was already confirmed prior to SMS arrival.",
            now=now,
        )
        return SmsProcessingResult(
            outcome="already_confirmed",
            tx_number=parsed.tx_number,
            sms_transaction_id=sms_row.id,
            amount_minor=parsed.amount_minor,
            currency=parsed.currency,
            payer_masked_phone=parsed.payer_masked_phone,
            reason="Linked order is already confirmed.",
        )

    # Priority 1: Exact claimed Tx ID match (Two-Way Tx ID Fallback).
    claimed_order = session.scalar(
        select(LotteryOrder)
        .where(
            LotteryOrder.claimed_tx_ref == parsed.tx_number,
            LotteryOrder.status.in_(("pending", "pending_admin_review", "expired")),
        )
        .order_by(LotteryOrder.id.desc())
    )
    if claimed_order is not None:
        return _settle_candidate_order(
            session,
            settings=settings,
            parsed=parsed,
            candidate=claimed_order,
            confirmed_by="sms_auto_tx_claim",
            now=now,
            reclaim_cutoff=reclaim_cutoff,
        )

    # Priority 2: Active unexpired orders matching exact amount and registered phone mask.
    active_orders = session.scalars(
        select(LotteryOrder).where(
            LotteryOrder.status.in_(("pending", "pending_admin_review")),
            LotteryOrder.total_amount_minor == parsed.amount_minor,
        )
    ).all()
    unexpired_orders = [
        o
        for o in active_orders
        if (exp := ensure_utc(o.expires_at)) is not None and exp > now
    ]
    phone_matches = _find_phone_matches(
        session, unexpired_orders, parsed.payer_masked_phone
    )

    if len(phone_matches) == 1:
        target_order, _ = phone_matches[0]
        return _settle_candidate_order(
            session,
            settings=settings,
            parsed=parsed,
            candidate=target_order,
            confirmed_by="sms_auto",
            now=now,
            reclaim_cutoff=reclaim_cutoff,
        )

    if len(phone_matches) > 1:
        candidate_ids = [o.id for o, _ in phone_matches]
        sms_row = _record_sms_transaction(
            session,
            parsed=parsed,
            status="ambiguous",
            notes=f"Ambiguous phone mask match across orders {candidate_ids}",
            now=now,
        )
        record_audit_event(
            session,
            event_type="sms_ambiguous_match",
            actor_type="sms_webhook",
            details={"tx_number": parsed.tx_number, "candidate_order_ids": candidate_ids},
        )
        return SmsProcessingResult(
            outcome="ambiguous",
            tx_number=parsed.tx_number,
            sms_transaction_id=sms_row.id,
            amount_minor=parsed.amount_minor,
            currency=parsed.currency,
            payer_masked_phone=parsed.payer_masked_phone,
            reason="Multiple active orders match this masked phone and exact amount.",
        )

    # Priority 3: Option A late auto-reclaim on recently expired orders.
    if settings.LATE_PAYMENT_RECLAIM_MINUTES > 0:
        expired_candidates = session.scalars(
            select(LotteryOrder)
            .where(
                LotteryOrder.status.in_(("pending", "pending_admin_review", "expired")),
                LotteryOrder.total_amount_minor == parsed.amount_minor,
            )
            .order_by(LotteryOrder.created_at.desc(), LotteryOrder.id.desc())
        ).all()
        recent_expired = [
            o
            for o in expired_candidates
            if (exp := ensure_utc(o.expires_at)) is not None
            and exp <= now
            and exp >= reclaim_cutoff
        ]
        expired_matches = _find_phone_matches(
            session, recent_expired, parsed.payer_masked_phone
        )
        distinct_users = {u.id for _, u in expired_matches}
        if len(distinct_users) > 1:
            sms_row = _record_sms_transaction(
                session,
                parsed=parsed,
                status="ambiguous",
                notes="Ambiguous late expired match across multiple users.",
                now=now,
            )
            return SmsProcessingResult(
                outcome="ambiguous",
                tx_number=parsed.tx_number,
                sms_transaction_id=sms_row.id,
                amount_minor=parsed.amount_minor,
                currency=parsed.currency,
                payer_masked_phone=parsed.payer_masked_phone,
                reason="Multiple expired orders from different users matched.",
            )
        if expired_matches:
            target_order, _ = expired_matches[0]
            return _settle_candidate_order(
                session,
                settings=settings,
                parsed=parsed,
                candidate=target_order,
                confirmed_by="sms_auto_reclaim",
                now=now,
                reclaim_cutoff=reclaim_cutoff,
            )

    # Check if the user has an active order with a DIFFERENT amount (strict exactness!).
    other_active_orders = session.scalars(
        select(LotteryOrder).where(
            LotteryOrder.status.in_(("pending", "pending_admin_review")),
            LotteryOrder.total_amount_minor != parsed.amount_minor,
        )
    ).all()
    unexpired_other = [
        o
        for o in other_active_orders
        if (exp := ensure_utc(o.expires_at)) is not None and exp > now
    ]
    mismatch_matches = _find_phone_matches(
        session, unexpired_other, parsed.payer_masked_phone
    )
    if mismatch_matches:
        order, _ = mismatch_matches[0]
        sms_row = _record_sms_transaction(
            session,
            parsed=parsed,
            status="ignored_amount_mismatch",
            matched_order_id=order.id,
            notes=(
                f"Expected {order.total_amount_minor}, received {parsed.amount_minor}"
            ),
            now=now,
        )
        record_audit_event(
            session,
            event_type="sms_amount_mismatch",
            actor_type="sms_webhook",
            lottery_id=order.lottery_id,
            details={
                "tx_number": parsed.tx_number,
                "order_id": order.id,
                "expected_minor": order.total_amount_minor,
                "received_minor": parsed.amount_minor,
            },
        )
        return SmsProcessingResult(
            outcome="ignored_amount_mismatch",
            tx_number=parsed.tx_number,
            sms_transaction_id=sms_row.id,
            amount_minor=parsed.amount_minor,
            currency=parsed.currency,
            payer_masked_phone=parsed.payer_masked_phone,
            reason="Amount does not exactly match active order.",
        )

    sms_row = _record_sms_transaction(
        session,
        parsed=parsed,
        status="unmatched",
        notes="No matching active or reclaimable order found.",
        now=now,
    )
    record_audit_event(
        session,
        event_type="sms_unmatched",
        actor_type="sms_webhook",
        details={"tx_number": parsed.tx_number, "amount_minor": parsed.amount_minor},
    )
    return SmsProcessingResult(
        outcome="unmatched",
        tx_number=parsed.tx_number,
        sms_transaction_id=sms_row.id,
        amount_minor=parsed.amount_minor,
        currency=parsed.currency,
        payer_masked_phone=parsed.payer_masked_phone,
        reason="No matching order found; stored for Tx ID claim or admin review.",
    )


def _settle_candidate_order(
    session: Session,
    *,
    settings: Settings,
    parsed: ParsedTelebirrSms,
    candidate: LotteryOrder,
    confirmed_by: str,
    now: datetime,
    reclaim_cutoff: datetime,
) -> SmsProcessingResult:
    if parsed.amount_minor != candidate.total_amount_minor:
        sms_row = _record_sms_transaction(
            session,
            parsed=parsed,
            status="ignored_amount_mismatch",
            matched_order_id=candidate.id,
            notes=(
                f"Expected {candidate.total_amount_minor}, received {parsed.amount_minor}"
            ),
            now=now,
        )
        record_audit_event(
            session,
            event_type="sms_amount_mismatch",
            actor_type="sms_webhook",
            lottery_id=candidate.lottery_id,
            details={
                "tx_number": parsed.tx_number,
                "order_id": candidate.id,
                "expected_minor": candidate.total_amount_minor,
                "received_minor": parsed.amount_minor,
            },
        )
        return SmsProcessingResult(
            outcome="ignored_amount_mismatch",
            tx_number=parsed.tx_number,
            sms_transaction_id=sms_row.id,
            amount_minor=parsed.amount_minor,
            currency=parsed.currency,
            payer_masked_phone=parsed.payer_masked_phone,
            reason="Payment amount does not exactly match order total.",
        )

    lottery = lock_lottery(session, candidate.lottery_id)
    expire_stale_orders(session, lottery_id=lottery.id, now=now)
    session.refresh(candidate)

    is_expired = candidate.status == "expired"
    exp = ensure_utc(candidate.expires_at)
    if is_expired:
        if settings.LATE_PAYMENT_RECLAIM_MINUTES == 0 or (
            exp is not None and exp < reclaim_cutoff
        ):
            user = session.scalar(select(User).where(User.id == candidate.user_id))
            sms_row = _record_sms_transaction(
                session,
                parsed=parsed,
                status="late_conflict_needs_review",
                matched_order_id=candidate.id,
                notes="Order expired outside reclaim window.",
                now=now,
            )
            return SmsProcessingResult(
                outcome="late_conflict_needs_review",
                tx_number=parsed.tx_number,
                sms_transaction_id=sms_row.id,
                conflict_order_id=candidate.id,
                conflict_order_code=candidate.order_code,
                conflict_user_telegram_id=user.telegram_user_id if user else None,
                amount_minor=parsed.amount_minor,
                currency=parsed.currency,
                payer_masked_phone=parsed.payer_masked_phone,
                reason="Order expired past reclaim window.",
            )

    try:
        outcome = confirm_order_locked(
            session,
            order=candidate,
            lottery=lottery,
            settings=settings,
            confirmed_by=(
                "sms_auto_reclaim" if is_expired else confirmed_by
            ),
            verified_tx_ref=parsed.tx_number,
            now=now,
            allow_reclaim=is_expired,
        )
    except DomainError as exc:
        user = session.scalar(select(User).where(User.id == candidate.user_id))
        sms_row = _record_sms_transaction(
            session,
            parsed=parsed,
            status="late_conflict_needs_review",
            matched_order_id=candidate.id,
            notes=str(exc),
            now=now,
        )
        record_audit_event(
            session,
            event_type="sms_late_conflict",
            actor_type="sms_webhook",
            lottery_id=candidate.lottery_id,
            details={
                "tx_number": parsed.tx_number,
                "order_id": candidate.id,
                "error": str(exc),
            },
        )
        return SmsProcessingResult(
            outcome="late_conflict_needs_review",
            tx_number=parsed.tx_number,
            sms_transaction_id=sms_row.id,
            conflict_order_id=candidate.id,
            conflict_order_code=candidate.order_code,
            conflict_user_telegram_id=user.telegram_user_id if user else None,
            amount_minor=parsed.amount_minor,
            currency=parsed.currency,
            payer_masked_phone=parsed.payer_masked_phone,
            reason=str(exc),
        )

    sms_row = _record_sms_transaction(
        session,
        parsed=parsed,
        status="matched",
        matched_order_id=candidate.id,
        now=now,
    )
    return SmsProcessingResult(
        outcome=(
            "matched_reclaimed" if outcome.reclaimed_from_expired else "matched"
        ),
        tx_number=parsed.tx_number,
        sms_transaction_id=sms_row.id,
        confirmation=outcome,
        amount_minor=parsed.amount_minor,
        currency=parsed.currency,
        payer_masked_phone=parsed.payer_masked_phone,
    )
