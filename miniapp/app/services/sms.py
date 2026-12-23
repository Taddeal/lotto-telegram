"""Telebirr SMS Forwarder parser and automatic wallet deposit reconciliation."""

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
from app.database.models import DepositRequest, SmsTransaction, User, utcnow
from app.services.exceptions import parse_major_to_minor, record_audit_event
from app.services.registration import (
    lock_user,
    mask_phone_for_display,
    match_ethiopian_phone_mask,
)
from app.services.wallet import credit_user_wallet_locked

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
    """Extracted Telebirr credit SMS fields."""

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
class SmsDepositResult:
    """Outcome of processing a single SMS forwarder payload."""

    outcome: str
    tx_number: Optional[str] = None
    sms_transaction_id: Optional[int] = None
    credited_user_id: Optional[int] = None
    credited_telegram_id: Optional[int] = None
    amount_minor: Optional[int] = None
    currency: str = "ETB"
    new_balance_minor: Optional[int] = None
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
    """Parse Telebirr credit SMS; return None for non-credit messages."""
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
        raw_text_hash=hashlib.sha256(body.encode("utf-8")).hexdigest(),
    )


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
) -> SmsDepositResult:
    """Validate sender/format, deduplicate, and auto-credit matching wallet."""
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
        return SmsDepositResult(
            outcome="ignored_sender", reason="Sender not in ALLOWED_SMS_SENDERS."
        )

    allowed_sims = {s.casefold() for s in settings.ALLOWED_SMS_SIMS}
    clean_sim = (sim or "").strip()
    if allowed_sims and clean_sim.casefold() not in allowed_sims:
        return SmsDepositResult(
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
        return SmsDepositResult(
            outcome="ignored_non_credit",
            reason="SMS is not a Telebirr incoming payment confirmation.",
        )

    expected_name = settings.TELEBIRR_EXPECTED_RECEIVER_NAME
    if expected_name:
        actual_name = (parsed.receiver_name or "").strip()
        if actual_name.casefold() != expected_name.strip().casefold():
            return SmsDepositResult(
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
                return SmsDepositResult(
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
                    return _reconcile_wallet_deposit(
                        session, parsed=parsed, now=current_time
                    )
            except IntegrityError:
                return SmsDepositResult(
                    outcome="duplicate",
                    tx_number=parsed.tx_number,
                    amount_minor=parsed.amount_minor,
                    currency=parsed.currency,
                    payer_masked_phone=parsed.payer_masked_phone,
                    reason="Concurrent duplicate transaction number ignored.",
                )


def _record_sms(
    session: Session,
    *,
    parsed: ParsedTelebirrSms,
    status: str,
    matched_deposit_id: Optional[int] = None,
    matched_user_id: Optional[int] = None,
    notes: Optional[str] = None,
    now: datetime,
) -> SmsTransaction:
    row = SmsTransaction(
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
        matched_deposit_id=matched_deposit_id,
        matched_user_id=matched_user_id,
        notes=notes,
        created_at=now,
        processed_at=now,
    )
    session.add(row)
    session.flush()
    return row


def _reconcile_wallet_deposit(
    session: Session, *, parsed: ParsedTelebirrSms, now: datetime
) -> SmsDepositResult:
    # Priority 0: Already manually approved with this Tx ID.
    already_approved = session.scalar(
        select(DepositRequest).where(
            DepositRequest.status == "approved",
            (DepositRequest.verified_tx_ref == parsed.tx_number)
            | (DepositRequest.claimed_tx_ref == parsed.tx_number),
        )
    )
    if already_approved is not None:
        sms_row = _record_sms(
            session,
            parsed=parsed,
            status="manually_resolved",
            matched_deposit_id=already_approved.id,
            matched_user_id=already_approved.user_id,
            notes="Deposit already approved manually.",
            now=now,
        )
        return SmsDepositResult(
            outcome="already_confirmed",
            tx_number=parsed.tx_number,
            sms_transaction_id=sms_row.id,
            amount_minor=parsed.amount_minor,
            currency=parsed.currency,
            payer_masked_phone=parsed.payer_masked_phone,
        )

    # Priority 1: Claimed Tx ID on a pending DepositRequest (Two-Way Tx ID Fallback).
    claimed_dep = session.scalar(
        select(DepositRequest)
        .where(
            DepositRequest.claimed_tx_ref == parsed.tx_number,
            DepositRequest.status.in_(("pending_tx", "pending_admin_review")),
        )
        .order_by(DepositRequest.id.desc())
    )
    if claimed_dep is not None:
        user = lock_user(session, claimed_dep.user_id)
        credit_user_wallet_locked(
            session,
            user=user,
            amount_minor=parsed.amount_minor,
            tx_type="deposit_sms",
            reference_code=parsed.tx_number,
            note=f"Telebirr Tx claim {parsed.tx_number}",
            now=now,
        )
        claimed_dep.status = "approved"
        claimed_dep.credited_amount_minor = parsed.amount_minor
        claimed_dep.verified_tx_ref = parsed.tx_number
        claimed_dep.confirmed_by = "sms_auto_tx_claim"
        claimed_dep.resolved_at = now
        sms_row = _record_sms(
            session,
            parsed=parsed,
            status="matched",
            matched_deposit_id=claimed_dep.id,
            matched_user_id=user.id,
            now=now,
        )
        return SmsDepositResult(
            outcome="matched",
            tx_number=parsed.tx_number,
            sms_transaction_id=sms_row.id,
            credited_user_id=user.id,
            credited_telegram_id=user.telegram_user_id,
            amount_minor=parsed.amount_minor,
            currency=parsed.currency,
            new_balance_minor=user.main_balance_minor,
            payer_masked_phone=parsed.payer_masked_phone,
        )

    # Priority 2: Direct flexible wallet deposit matching unique registered phone mask.
    verified_users = session.scalars(
        select(User).where(User.phone_number.is_not(None), User.is_active.is_(True))
    ).all()
    phone_matches = [
        u
        for u in verified_users
        if match_ethiopian_phone_mask(u.phone_number, parsed.payer_masked_phone)
    ]

    if len(phone_matches) == 1:
        user = lock_user(session, phone_matches[0].id)
        credit_user_wallet_locked(
            session,
            user=user,
            amount_minor=parsed.amount_minor,
            tx_type="deposit_sms",
            reference_code=parsed.tx_number,
            note=f"Telebirr auto deposit ({parsed.payer_masked_phone})",
            now=now,
        )
        sms_row = _record_sms(
            session,
            parsed=parsed,
            status="matched",
            matched_user_id=user.id,
            now=now,
        )
        record_audit_event(
            session,
            event_type="wallet_deposit_credited",
            actor_type="sms_webhook",
            actor_telegram_id=user.telegram_user_id,
            details={
                "tx_number": parsed.tx_number,
                "amount_minor": parsed.amount_minor,
                "method": "phone_mask_auto",
            },
        )
        return SmsDepositResult(
            outcome="matched",
            tx_number=parsed.tx_number,
            sms_transaction_id=sms_row.id,
            credited_user_id=user.id,
            credited_telegram_id=user.telegram_user_id,
            amount_minor=parsed.amount_minor,
            currency=parsed.currency,
            new_balance_minor=user.main_balance_minor,
            payer_masked_phone=parsed.payer_masked_phone,
        )

    if len(phone_matches) > 1:
        sms_row = _record_sms(
            session,
            parsed=parsed,
            status="ambiguous",
            notes=f"Phone mask {parsed.payer_masked_phone} matches multiple verified users.",
            now=now,
        )
        return SmsDepositResult(
            outcome="ambiguous",
            tx_number=parsed.tx_number,
            sms_transaction_id=sms_row.id,
            amount_minor=parsed.amount_minor,
            currency=parsed.currency,
            payer_masked_phone=parsed.payer_masked_phone,
            reason="Multiple users share this masked phone; claim via Tx ID or admin.",
        )

    sms_row = _record_sms(
        session,
        parsed=parsed,
        status="unmatched",
        notes="No matching verified phone or claimed Tx ID yet.",
        now=now,
    )
    return SmsDepositResult(
        outcome="unmatched",
        tx_number=parsed.tx_number,
        sms_transaction_id=sms_row.id,
        amount_minor=parsed.amount_minor,
        currency=parsed.currency,
        payer_masked_phone=parsed.payer_masked_phone,
        reason="Stored for Tx ID claim or manual admin assignment.",
    )
