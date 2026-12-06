"""Domain exceptions, monetary helpers, and append-only audit logging."""

from __future__ import annotations

import json
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Optional

from sqlalchemy.orm import Session

from app.database.models import AuditEvent


class DomainError(Exception):
    """Base exception for domain and business-rule errors."""


class ValidationError(DomainError):
    """Invalid user or administrative input."""


class AuthorizationError(DomainError):
    """Actor lacks permission for the requested action."""


class NotFoundError(DomainError):
    """Requested resource does not exist."""


class PhoneRequiredError(DomainError):
    """User must verify their phone number before continuing."""


class LotteryClosedError(DomainError):
    """Lottery is not open for ticket issuance or modification."""


class LotteryFullError(DomainError):
    """Lottery has reached capacity or lacks enough free numbers."""


class TicketLimitExceededError(DomainError):
    """User has reached max_tickets_per_user or max pending orders."""


class TicketAlreadyTakenError(DomainError):
    """Selected ticket number has already been issued."""


class TicketReservedError(DomainError):
    """Selected ticket number is temporarily reserved by a pending order."""


class OrderExpiredError(DomainError):
    """Order hold expired before settlement."""


class OrderStateError(DomainError):
    """Order is not in a valid state for the requested transition."""


class DrawAlreadyExecutedError(DomainError):
    """Draw has already been completed for this lottery."""


class NoEligibleTicketsError(DomainError):
    """Cannot run a draw with zero active tickets."""


def format_minor_amount(amount_minor: int, currency: str = "ETB") -> str:
    """Format integer minor units (santim) into readable currency string."""
    major = Decimal(amount_minor) / Decimal(100)
    return f"{currency} {major:,.2f}"


def parse_major_to_minor(raw_amount: str | int | float | Decimal) -> int:
    """Parse a major currency value (e.g. '50', '50.00', '1,000.50') into integer minor units."""
    cleaned = str(raw_amount).strip().replace(",", "")
    if not cleaned:
        raise ValidationError("Amount cannot be empty.")
    try:
        dec = Decimal(cleaned)
    except InvalidOperation as exc:
        raise ValidationError(f"Invalid monetary amount: {raw_amount}") from exc
    if dec < 0:
        raise ValidationError("Amount must be >= 0.")
    minor_dec = dec * Decimal(100)
    if minor_dec != minor_dec.to_integral_value(rounding=ROUND_HALF_UP):
        raise ValidationError("Amount cannot have more than 2 decimal places.")
    return int(minor_dec)


def record_audit_event(
    session: Session,
    *,
    event_type: str,
    actor_type: str,
    actor_telegram_id: Optional[int] = None,
    lottery_id: Optional[int] = None,
    details: Optional[dict[str, Any]] = None,
) -> AuditEvent:
    """Append an immutable audit record within the current session/transaction."""
    event = AuditEvent(
        event_type=event_type,
        actor_telegram_id=actor_telegram_id,
        actor_type=actor_type,
        lottery_id=lottery_id,
        details_json=json.dumps(details or {}, sort_keys=True, default=str),
    )
    session.add(event)
    return event
