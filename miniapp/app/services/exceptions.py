"""Domain exceptions, ETB formatting helpers, and append-only audit logging."""

from __future__ import annotations

import json
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Optional

from sqlalchemy.orm import Session

from app.database.models import AuditEvent


class DomainError(Exception):
    """Base domain error."""


class ValidationError(DomainError):
    """Invalid input."""


class AuthorizationError(DomainError):
    """Missing admin or ownership permission."""


class NotFoundError(DomainError):
    """Entity does not exist."""


class PhoneRequiredError(DomainError):
    """User must verify their phone number first."""


class InsufficientBalanceError(DomainError):
    """Wallet main balance cannot cover requested operation."""

    def __init__(self, *, required_minor: int, current_minor: int, message: str = "") -> None:
        self.required_minor = required_minor
        self.current_minor = current_minor
        self.shortfall_minor = max(0, required_minor - current_minor)
        super().__init__(
            message
            or (
                f"Insufficient balance: need {format_minor_amount(required_minor)}, "
                f"current balance is {format_minor_amount(current_minor)}. "
                f"Please deposit at least {format_minor_amount(self.shortfall_minor)}."
            )
        )


class RoomClosedError(DomainError):
    """Room is not accepting purchases."""


class RoomFullError(DomainError):
    """Room capacity exceeded."""


class TicketLimitExceededError(DomainError):
    """Per-user ticket limit exceeded."""


class TicketAlreadyTakenError(DomainError):
    """Ticket number already sold."""


class TicketReservedError(DomainError):
    """Ticket number temporarily held by an admin phone reservation."""


class DrawAlreadyExecutedError(DomainError):
    """Draw already published for this room."""


class InvalidStateError(DomainError):
    """Invalid lifecycle transition."""


def format_minor_amount(amount_minor: int, currency: str = "Br") -> str:
    """Format santim minor units into concise display amount (e.g. '10 Br' or '10.50 Br')."""
    major = Decimal(amount_minor) / Decimal(100)
    if amount_minor % 100 == 0:
        return f"{int(major):,} {currency}"
    return f"{major:,.2f} {currency}"


def parse_major_to_minor(raw_amount: str | int | float | Decimal) -> int:
    """Parse major ETB amount into integer minor units (santim)."""
    cleaned = str(raw_amount).strip().replace(",", "")
    if not cleaned:
        raise ValidationError("Amount cannot be empty.")
    try:
        dec = Decimal(cleaned)
    except InvalidOperation as exc:
        raise ValidationError(f"Invalid amount: {raw_amount}") from exc
    if dec < 0:
        raise ValidationError("Amount must be >= 0.")
    minor = dec * Decimal(100)
    if minor != minor.to_integral_value(rounding=ROUND_HALF_UP):
        raise ValidationError("Amount cannot have more than 2 decimal places.")
    return int(minor)


def record_audit_event(
    session: Session,
    *,
    event_type: str,
    actor_type: str,
    actor_telegram_id: Optional[int] = None,
    room_id: Optional[int] = None,
    details: Optional[dict[str, Any]] = None,
) -> AuditEvent:
    """Append immutable audit event inside current session."""
    ev = AuditEvent(
        event_type=event_type,
        actor_telegram_id=actor_telegram_id,
        actor_type=actor_type,
        room_id=room_id,
        details_json=json.dumps(details or {}, sort_keys=True, default=str),
    )
    session.add(ev)
    return ev
