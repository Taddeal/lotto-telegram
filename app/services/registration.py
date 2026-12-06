"""User registration, Telegram contact verification, E.164 normalization, and privacy masking."""

from __future__ import annotations

import hashlib
import hmac
import re
from typing import Optional

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.database.connection import write_transaction
from app.database.models import User, utcnow
from app.services.exceptions import AuthorizationError, ValidationError, record_audit_event

_PHONE_CLEAN_RE = re.compile(r"[\s().-]+")
_ETH_CORE_RE = re.compile(r"^(?:\+?251|0)?([79]\d{8})$")
_ETH_MASK_RE = re.compile(r"^(?:\+?251|0)?([79])\*+(\d{4})$")
_INTL_E164_RE = re.compile(r"^\+[1-9]\d{6,14}$")


def register_or_update_user(
    session: Session,
    *,
    telegram_user_id: int,
    username: Optional[str] = None,
    first_name: Optional[str] = None,
    last_name: Optional[str] = None,
) -> User:
    """Register or refresh a Telegram user strictly keyed by numeric telegram_user_id."""
    user = session.scalar(select(User).where(User.telegram_user_id == telegram_user_id))
    if user is not None:
        changed = False
        if user.username != username:
            user.username = username
            changed = True
        if user.first_name != first_name:
            user.first_name = first_name
            changed = True
        if user.last_name != last_name:
            user.last_name = last_name
            changed = True
        if changed:
            user.updated_at = utcnow()
        return user

    new_user = User(
        telegram_user_id=telegram_user_id,
        username=username,
        first_name=first_name,
        last_name=last_name,
        is_active=True,
    )
    try:
        with session.begin_nested():
            session.add(new_user)
            session.flush()
    except IntegrityError:
        existing = session.scalar(
            select(User).where(User.telegram_user_id == telegram_user_id)
        )
        if existing is None:
            raise
        return existing

    record_audit_event(
        session,
        event_type="user_registered",
        actor_type="user",
        actor_telegram_id=telegram_user_id,
        details={"has_username": bool(username)},
    )
    return new_user


def normalize_phone_e164(raw_phone: str) -> str:
    """Normalize Ethiopian (09/07/251/+251) and international phone numbers to E.164."""
    cleaned = _PHONE_CLEAN_RE.sub("", (raw_phone or "").strip())
    if not cleaned:
        raise ValidationError("Phone number cannot be empty.")

    if cleaned.startswith("00"):
        cleaned = "+" + cleaned[2:]

    eth_match = _ETH_CORE_RE.match(cleaned)
    if eth_match:
        return f"+251{eth_match.group(1)}"

    if not cleaned.startswith("+") and cleaned.isdigit() and 8 <= len(cleaned) <= 15:
        cleaned = "+" + cleaned

    if not _INTL_E164_RE.match(cleaned):
        raise ValidationError("Invalid phone number format.")
    return cleaned


def extract_ethiopian_core_digits(phone: Optional[str]) -> Optional[str]:
    """Return 9-digit Ethiopian local core (9XXXXXXXX / 7XXXXXXXX) or None."""
    if not phone:
        return None
    cleaned = _PHONE_CLEAN_RE.sub("", phone.strip())
    match = _ETH_CORE_RE.match(cleaned)
    return match.group(1) if match else None


def match_ethiopian_phone_mask(stored_phone: Optional[str], masked_phone: str) -> bool:
    """Return True if a stored E.164 phone matches a Telebirr masked phone (e.g. 2519****4462)."""
    core = extract_ethiopian_core_digits(stored_phone)
    if not core:
        return False

    cleaned_mask = _PHONE_CLEAN_RE.sub("", (masked_phone or "").strip())
    if not cleaned_mask:
        return False

    unmasked = _ETH_CORE_RE.match(cleaned_mask)
    if unmasked:
        return core == unmasked.group(1)

    mask_match = _ETH_MASK_RE.match(cleaned_mask)
    if not mask_match:
        return False
    prefix_digit, suffix_digits = mask_match.group(1), mask_match.group(2)
    return core[0] == prefix_digit and core[-4:] == suffix_digits


def mask_phone_for_display(phone: Optional[str]) -> str:
    """Mask a phone number before writing it to logs or admin previews."""
    if not phone:
        return "not set"
    cleaned = phone.strip()
    if len(cleaned) <= 6:
        return "****"
    return f"{cleaned[:5]}****{cleaned[-4:]}"


def update_user_phone(
    session_factory: sessionmaker[Session],
    *,
    actor_telegram_id: int,
    contact_user_id: Optional[int],
    raw_phone: str,
    username: Optional[str] = None,
    first_name: Optional[str] = None,
    last_name: Optional[str] = None,
) -> User:
    """Verify Telegram contact ownership, normalize phone to E.164, and persist."""
    if contact_user_id is None or contact_user_id != actor_telegram_id:
        with session_factory() as audit_session:
            with write_transaction(audit_session):
                record_audit_event(
                    audit_session,
                    event_type="phone_spoof_attempt",
                    actor_type="user",
                    actor_telegram_id=actor_telegram_id,
                    details={"contact_user_id": contact_user_id},
                )
        raise AuthorizationError("Please share your own Telegram contact card.")

    normalized = normalize_phone_e164(raw_phone)
    with session_factory() as session:
        with write_transaction(session):
            user = register_or_update_user(
                session,
                telegram_user_id=actor_telegram_id,
                username=username,
                first_name=first_name,
                last_name=last_name,
            )
            user.phone_number = normalized
            user.updated_at = utcnow()
            record_audit_event(
                session,
                event_type="user_phone_verified",
                actor_type="user",
                actor_telegram_id=actor_telegram_id,
                details={"masked_phone": mask_phone_for_display(normalized)},
            )
            session.flush()
            session.expunge(user)
            return user


def format_winner_public_display(
    user: User, lottery_id: int, salt: str
) -> str:
    """Return privacy-safe winner handle (@username or salted 8-char HMAC digest)."""
    if user.username:
        return f"@{user.username}"
    digest = hmac.new(
        salt.encode("utf-8"),
        f"{lottery_id}:{user.telegram_user_id}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()[:8]
    return f"Participant #{digest}"
