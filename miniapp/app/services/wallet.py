"""Atomic wallet balances, Telebirr deposits, Two-Way Tx ID claims, and withdrawals."""

from __future__ import annotations

import re
import secrets
from datetime import datetime
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.database.models import (
    DepositRequest,
    DepositScreenshot,
    SmsTransaction,
    User,
    WalletLedgerTx,
    WithdrawalRequest,
    utcnow,
)
from app.services.exceptions import (
    InsufficientBalanceError,
    InvalidStateError,
    NotFoundError,
    PhoneRequiredError,
    ValidationError,
    format_minor_amount,
    record_audit_event,
)
from app.services.registration import lock_user

_TX_REF_RE = re.compile(r"^[A-Z0-9]{4,32}$")


def normalize_tx_ref(raw_tx_ref: str) -> str:
    """Validate and uppercase a Telebirr transaction ID."""
    cleaned = (raw_tx_ref or "").strip().upper()
    if not _TX_REF_RE.match(cleaned):
        raise ValidationError(
            "Invalid Telebirr Transaction ID format (e.g. DL241J0ZDQ)."
        )
    return cleaned


def _generate_code(session: Session, model_cls, field_name: str, prefix: str) -> str:
    col = getattr(model_cls, field_name)
    for _ in range(10):
        code = f"{prefix}-{secrets.token_hex(3).upper()}"
        if session.scalar(select(model_cls.id).where(col == code)) is None:
            return code
    return f"{prefix}-{secrets.token_hex(5).upper()}"


def credit_user_wallet_locked(
    session: Session,
    *,
    user: User,
    amount_minor: int,
    tx_type: str,
    reference_code: Optional[str] = None,
    note: Optional[str] = None,
    now: Optional[datetime] = None,
) -> WalletLedgerTx:
    """Credit an already-locked user's main wallet balance and append ledger entry."""
    if amount_minor <= 0:
        raise ValidationError("Credit amount must be > 0.")
    current_time = now or utcnow()
    user.main_balance_minor += amount_minor
    user.updated_at = current_time
    entry = WalletLedgerTx(
        user_id=user.id,
        tx_type=tx_type,
        direction="credit",
        amount_minor=amount_minor,
        balance_after_minor=user.main_balance_minor,
        reserved_after_minor=user.reserved_balance_minor,
        reference_code=reference_code,
        note=note,
        created_at=current_time,
    )
    session.add(entry)
    session.flush()
    return entry


def debit_user_wallet_locked(
    session: Session,
    *,
    user: User,
    amount_minor: int,
    tx_type: str,
    reference_code: Optional[str] = None,
    note: Optional[str] = None,
    now: Optional[datetime] = None,
) -> WalletLedgerTx:
    """Debit an already-locked user's main wallet balance or raise InsufficientBalanceError."""
    if amount_minor <= 0:
        raise ValidationError("Debit amount must be > 0.")
    if user.main_balance_minor < amount_minor:
        raise InsufficientBalanceError(
            required_minor=amount_minor,
            current_minor=user.main_balance_minor,
        )
    current_time = now or utcnow()
    user.main_balance_minor -= amount_minor
    user.updated_at = current_time
    entry = WalletLedgerTx(
        user_id=user.id,
        tx_type=tx_type,
        direction="debit",
        amount_minor=amount_minor,
        balance_after_minor=user.main_balance_minor,
        reserved_after_minor=user.reserved_balance_minor,
        reference_code=reference_code,
        note=note,
        created_at=current_time,
    )
    session.add(entry)
    session.flush()
    return entry


def claim_deposit_tx_ref(
    session: Session,
    *,
    user_id: int,
    raw_tx_ref: str,
    expected_amount_minor: Optional[int] = None,
    now: Optional[datetime] = None,
) -> tuple[DepositRequest, Optional[SmsTransaction]]:
    """Claim a Telebirr Tx ID for wallet deposit (reconciles immediately if SMS arrived)."""
    current_time = now or utcnow()
    if expected_amount_minor is not None and expected_amount_minor <= 0:
        raise ValidationError("Expected deposit amount must be > 0.")
    tx_ref = normalize_tx_ref(raw_tx_ref)
    user = lock_user(session, user_id)
    if not user.phone_number:
        raise PhoneRequiredError("Please verify your phone number before depositing.")

    dup_dep = session.scalar(
        select(DepositRequest).where(
            DepositRequest.status.in_(
                ("pending_tx", "pending_admin_review", "approved")
            ),
            (DepositRequest.claimed_tx_ref == tx_ref)
            | (DepositRequest.verified_tx_ref == tx_ref),
        )
    )
    if dup_dep is not None:
        raise InvalidStateError(f"Transaction ID {tx_ref} has already been claimed.")

    sms = session.scalar(
        select(SmsTransaction).where(SmsTransaction.tx_number == tx_ref)
    )
    if sms is not None:
        if sms.status in ("matched", "manually_resolved"):
            raise InvalidStateError(f"Transaction ID {tx_ref} has already been used.")

        credit_user_wallet_locked(
            session,
            user=user,
            amount_minor=sms.amount_minor,
            tx_type="deposit_sms",
            reference_code=tx_ref,
            note=f"Telebirr SMS deposit ({sms.payer_masked_phone})",
            now=current_time,
        )
        dep = DepositRequest(
            deposit_code=_generate_code(session, DepositRequest, "deposit_code", "DEP"),
            user_id=user.id,
            expected_amount_minor=expected_amount_minor,
            credited_amount_minor=sms.amount_minor,
            currency=sms.currency,
            method="tx_claim",
            status="approved",
            claimed_tx_ref=tx_ref,
            verified_tx_ref=tx_ref,
            confirmed_by="sms_auto_tx_claim",
            created_at=current_time,
            resolved_at=current_time,
        )
        session.add(dep)
        session.flush()

        sms.status = "matched"
        sms.matched_deposit_id = dep.id
        sms.matched_user_id = user.id
        sms.processed_at = current_time

        record_audit_event(
            session,
            event_type="wallet_deposit_credited",
            actor_type="user",
            actor_telegram_id=user.telegram_user_id,
            details={
                "deposit_code": dep.deposit_code,
                "tx_ref": tx_ref,
                "amount_minor": sms.amount_minor,
                "method": "tx_claim_immediate",
            },
        )
        session.flush()
        return dep, sms

    dep = DepositRequest(
        deposit_code=_generate_code(session, DepositRequest, "deposit_code", "DEP"),
        user_id=user.id,
        expected_amount_minor=expected_amount_minor,
        currency="ETB",
        method="tx_claim",
        status="pending_tx",
        claimed_tx_ref=tx_ref,
        created_at=current_time,
    )
    session.add(dep)
    session.flush()
    record_audit_event(
        session,
        event_type="deposit_tx_claimed",
        actor_type="user",
        actor_telegram_id=user.telegram_user_id,
        details={"deposit_code": dep.deposit_code, "tx_ref": tx_ref},
    )
    return dep, None


def create_screenshot_deposit(
    session: Session,
    *,
    user_id: int,
    screenshot_file_id: str,
    screenshot_bytes: Optional[bytes] = None,
    screenshot_content_type: str = "image/jpeg",
    expected_amount_minor: Optional[int] = None,
    caption: Optional[str] = None,
    claimed_tx_ref: Optional[str] = None,
    now: Optional[datetime] = None,
) -> DepositRequest:
    """Create a manual screenshot deposit request for admin verification."""
    current_time = now or utcnow()
    if expected_amount_minor is not None and expected_amount_minor <= 0:
        raise ValidationError("Expected deposit amount must be > 0.")
    user = lock_user(session, user_id)
    if not user.phone_number:
        raise PhoneRequiredError("Please verify your phone number before depositing.")

    clean_tx = normalize_tx_ref(claimed_tx_ref) if claimed_tx_ref else None
    if clean_tx:
        dup = session.scalar(
            select(DepositRequest).where(
                DepositRequest.status.in_(
                    ("pending_tx", "pending_admin_review", "approved")
                ),
                (DepositRequest.claimed_tx_ref == clean_tx)
                | (DepositRequest.verified_tx_ref == clean_tx),
            )
        )
        if dup is not None:
            raise InvalidStateError(f"Transaction ID {clean_tx} is already claimed.")

    dep = DepositRequest(
        deposit_code=_generate_code(session, DepositRequest, "deposit_code", "DEP"),
        user_id=user.id,
        expected_amount_minor=expected_amount_minor,
        currency="ETB",
        method="manual_screenshot",
        status="pending_admin_review",
        claimed_tx_ref=clean_tx,
        screenshot_file_id=screenshot_file_id,
        screenshot_caption=caption,
        created_at=current_time,
    )
    session.add(dep)
    session.flush()
    if screenshot_bytes:
        session.add(
            DepositScreenshot(
                deposit_id=dep.id,
                content_type=screenshot_content_type,
                image_bytes=screenshot_bytes,
                created_at=current_time,
            )
        )
        session.flush()
    record_audit_event(
        session,
        event_type="deposit_screenshot_submitted",
        actor_type="user",
        actor_telegram_id=user.telegram_user_id,
        details={
            "deposit_code": dep.deposit_code,
            "expected_amount_minor": expected_amount_minor,
        },
    )
    return dep


def approve_deposit_manually(
    session: Session,
    *,
    deposit_id: int,
    amount_minor: int,
    admin_telegram_id: int,
    review_note: Optional[str] = None,
    now: Optional[datetime] = None,
) -> tuple[DepositRequest, User]:
    """Admin manually approves a pending deposit and credits user's main balance."""
    if amount_minor <= 0:
        raise ValidationError("Deposit approval amount must be > 0.")
    current_time = now or utcnow()
    dep = session.scalar(select(DepositRequest).where(DepositRequest.id == deposit_id))
    if dep is None:
        raise NotFoundError(f"Deposit #{deposit_id} not found.")
    if dep.status not in ("pending_tx", "pending_admin_review"):
        raise InvalidStateError(
            f"Deposit {dep.deposit_code} cannot be approved from '{dep.status}'."
        )

    user = lock_user(session, dep.user_id)
    credit_user_wallet_locked(
        session,
        user=user,
        amount_minor=amount_minor,
        tx_type="deposit_manual",
        reference_code=dep.claimed_tx_ref or dep.deposit_code,
        note=review_note or f"Approved deposit {dep.deposit_code}",
        now=current_time,
    )
    dep.status = "approved"
    dep.credited_amount_minor = amount_minor
    dep.verified_tx_ref = dep.claimed_tx_ref
    dep.confirmed_by = f"admin:{admin_telegram_id}"
    dep.reviewed_by_telegram_id = admin_telegram_id
    dep.review_note = review_note
    dep.resolved_at = current_time

    if dep.claimed_tx_ref:
        sms = session.scalar(
            select(SmsTransaction).where(
                SmsTransaction.tx_number == dep.claimed_tx_ref
            )
        )
        if sms is not None and sms.status not in ("matched", "manually_resolved"):
            sms.status = "manually_resolved"
            sms.matched_deposit_id = dep.id
            sms.matched_user_id = user.id
            sms.processed_at = current_time

    record_audit_event(
        session,
        event_type="deposit_manually_approved",
        actor_type="admin",
        actor_telegram_id=admin_telegram_id,
        details={
            "deposit_code": dep.deposit_code,
            "user_id": user.id,
            "amount_minor": amount_minor,
        },
    )
    session.flush()
    return dep, user


def reject_deposit_manually(
    session: Session,
    *,
    deposit_id: int,
    admin_telegram_id: int,
    review_note: Optional[str] = None,
    now: Optional[datetime] = None,
) -> tuple[DepositRequest, User]:
    """Admin rejects a pending deposit request."""
    current_time = now or utcnow()
    dep = session.scalar(select(DepositRequest).where(DepositRequest.id == deposit_id))
    if dep is None:
        raise NotFoundError(f"Deposit #{deposit_id} not found.")
    if dep.status not in ("pending_tx", "pending_admin_review"):
        raise InvalidStateError(
            f"Deposit {dep.deposit_code} cannot be rejected from '{dep.status}'."
        )
    user = lock_user(session, dep.user_id)
    dep.status = "rejected"
    dep.reviewed_by_telegram_id = admin_telegram_id
    dep.review_note = review_note or "Rejected by admin"
    dep.resolved_at = current_time
    record_audit_event(
        session,
        event_type="deposit_rejected",
        actor_type="admin",
        actor_telegram_id=admin_telegram_id,
        details={"deposit_code": dep.deposit_code, "note": dep.review_note},
    )
    session.flush()
    return dep, user


def create_withdrawal_request(
    session: Session,
    *,
    settings: Settings,
    user_id: int,
    amount_minor: int,
    now: Optional[datetime] = None,
) -> tuple[WithdrawalRequest, User]:
    """Reserve funds from main -> reserved balance for manual Telebirr payout."""
    current_time = now or utcnow()
    user = lock_user(session, user_id)
    if not user.phone_number:
        raise PhoneRequiredError("Please verify your phone number before withdrawing.")
    if amount_minor < settings.MIN_WITHDRAWAL_MINOR:
        raise ValidationError(
            f"Minimum withdrawal is {format_minor_amount(settings.MIN_WITHDRAWAL_MINOR)}."
        )
    if user.main_balance_minor < amount_minor:
        raise InsufficientBalanceError(
            required_minor=amount_minor,
            current_minor=user.main_balance_minor,
        )

    user.main_balance_minor -= amount_minor
    user.reserved_balance_minor += amount_minor
    user.updated_at = current_time

    code = _generate_code(session, WithdrawalRequest, "withdrawal_code", "WDR")
    wd = WithdrawalRequest(
        withdrawal_code=code,
        user_id=user.id,
        amount_minor=amount_minor,
        currency="ETB",
        destination_phone=user.phone_number,
        status="pending",
        created_at=current_time,
    )
    session.add(wd)
    session.add(
        WalletLedgerTx(
            user_id=user.id,
            tx_type="withdrawal_hold",
            direction="lock",
            amount_minor=amount_minor,
            balance_after_minor=user.main_balance_minor,
            reserved_after_minor=user.reserved_balance_minor,
            reference_code=code,
            note=f"Withdrawal hold to {user.phone_number}",
            created_at=current_time,
        )
    )
    session.flush()
    record_audit_event(
        session,
        event_type="withdrawal_requested",
        actor_type="user",
        actor_telegram_id=user.telegram_user_id,
        details={"withdrawal_code": code, "amount_minor": amount_minor},
    )
    return wd, user


def approve_withdrawal_manually(
    session: Session,
    *,
    withdrawal_id: int,
    admin_telegram_id: int,
    payout_tx_ref: Optional[str] = None,
    review_note: Optional[str] = None,
    now: Optional[datetime] = None,
) -> tuple[WithdrawalRequest, User]:
    """Admin marks manual Telebirr payout sent and clears reserved balance."""
    current_time = now or utcnow()
    wd = session.scalar(
        select(WithdrawalRequest).where(WithdrawalRequest.id == withdrawal_id)
    )
    if wd is None:
        raise NotFoundError(f"Withdrawal #{withdrawal_id} not found.")
    if wd.status != "pending":
        raise InvalidStateError(
            f"Withdrawal {wd.withdrawal_code} is already '{wd.status}'."
        )

    user = lock_user(session, wd.user_id)
    if user.reserved_balance_minor < wd.amount_minor:
        raise InvalidStateError("Reserved balance inconsistency detected.")

    user.reserved_balance_minor -= wd.amount_minor
    user.updated_at = current_time

    wd.status = "paid"
    wd.payout_tx_ref = payout_tx_ref.strip().upper() if payout_tx_ref else None
    wd.reviewed_by_telegram_id = admin_telegram_id
    wd.review_note = review_note
    wd.resolved_at = current_time

    session.add(
        WalletLedgerTx(
            user_id=user.id,
            tx_type="withdrawal_paid",
            direction="debit",
            amount_minor=wd.amount_minor,
            balance_after_minor=user.main_balance_minor,
            reserved_after_minor=user.reserved_balance_minor,
            reference_code=wd.payout_tx_ref or wd.withdrawal_code,
            note=review_note or f"Paid to {wd.destination_phone}",
            created_at=current_time,
        )
    )
    record_audit_event(
        session,
        event_type="withdrawal_paid",
        actor_type="admin",
        actor_telegram_id=admin_telegram_id,
        details={
            "withdrawal_code": wd.withdrawal_code,
            "amount_minor": wd.amount_minor,
            "payout_tx_ref": wd.payout_tx_ref,
        },
    )
    session.flush()
    return wd, user


def reject_withdrawal_manually(
    session: Session,
    *,
    withdrawal_id: int,
    admin_telegram_id: int,
    review_note: Optional[str] = None,
    now: Optional[datetime] = None,
) -> tuple[WithdrawalRequest, User]:
    """Admin rejects withdrawal and returns reserved funds back to main balance."""
    current_time = now or utcnow()
    wd = session.scalar(
        select(WithdrawalRequest).where(WithdrawalRequest.id == withdrawal_id)
    )
    if wd is None:
        raise NotFoundError(f"Withdrawal #{withdrawal_id} not found.")
    if wd.status != "pending":
        raise InvalidStateError(
            f"Withdrawal {wd.withdrawal_code} is already '{wd.status}'."
        )

    user = lock_user(session, wd.user_id)
    if user.reserved_balance_minor < wd.amount_minor:
        raise InvalidStateError("Reserved balance inconsistency detected.")

    user.reserved_balance_minor -= wd.amount_minor
    user.main_balance_minor += wd.amount_minor
    user.updated_at = current_time

    wd.status = "rejected"
    wd.reviewed_by_telegram_id = admin_telegram_id
    wd.review_note = review_note or "Rejected by admin"
    wd.resolved_at = current_time

    session.add(
        WalletLedgerTx(
            user_id=user.id,
            tx_type="withdrawal_rejected",
            direction="unlock",
            amount_minor=wd.amount_minor,
            balance_after_minor=user.main_balance_minor,
            reserved_after_minor=user.reserved_balance_minor,
            reference_code=wd.withdrawal_code,
            note=wd.review_note,
            created_at=current_time,
        )
    )
    record_audit_event(
        session,
        event_type="withdrawal_rejected",
        actor_type="admin",
        actor_telegram_id=admin_telegram_id,
        details={"withdrawal_code": wd.withdrawal_code, "note": wd.review_note},
    )
    session.flush()
    return wd, user
