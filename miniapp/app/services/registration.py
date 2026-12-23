"""User registration, phone verification, E.164 normalization, mask matching, and admin checks."""

from __future__ import annotations

import hashlib
import hmac
import re
from typing import Optional

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.database.connection import is_sqlite_engine, write_transaction
from app.database.models import User, utcnow
from app.services.exceptions import (
    AuthorizationError,
    NotFoundError,
    ValidationError,
    record_audit_event,
)

_PHONE_CLEAN_RE = re.compile(r"[\s().-]+")
_ETH_CORE_RE = re.compile(r"^(?:\+?251|0)?([79]\d{8})$")
_ETH_MASK_RE = re.compile(r"^(?:\+?251|0)?([79])\*+(\d{4})$")
_INTL_E164_RE = re.compile(r"^\+[1-9]\d{6,14}$")


def require_admin(
    session_factory: sessionmaker[Session],
    actor_telegram_id: int,
    settings: Settings,
    *,
    action: str = "admin_action",
    room_id: Optional[int] = None,
) -> None:
    """Verify numeric Telegram ID is in ADMIN_IDS; audit unauthorized attempts independently."""
    if actor_telegram_id in settings.ADMIN_IDS:
        return

    with session_factory() as audit_session:
        with write_transaction(audit_session):
            record_audit_event(
                audit_session,
                event_type="unauthorized_admin_attempt",
                actor_type="user",
                actor_telegram_id=actor_telegram_id,
                room_id=room_id,
                details={"action": action},
            )
    raise AuthorizationError("Admin permission required.")


def lock_user(session: Session, user_id: int) -> User:
    """Fetch a User row with dialect-appropriate write lock."""
    stmt = select(User).where(User.id == user_id)
    if not is_sqlite_engine(session.get_bind()):
        stmt = stmt.with_for_update()
    user = session.scalar(stmt)
    if user is None:
        raise NotFoundError(f"User #{user_id} not found.")
    return user


def register_or_update_user(
    session: Session,
    *,
    telegram_user_id: int,
    username: Optional[str] = None,
    first_name: Optional[str] = None,
    last_name: Optional[str] = None,
) -> User:
    """Register or refresh Telegram user profile keyed by numeric telegram_user_id."""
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
    """Normalize Ethiopian (09/07/251/+251) and international phones to E.164."""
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
    """Return 9-digit Ethiopian core (9XXXXXXXX or 7XXXXXXXX) or None."""
    if not phone:
        return None
    cleaned = _PHONE_CLEAN_RE.sub("", phone.strip())
    match = _ETH_CORE_RE.match(cleaned)
    return match.group(1) if match else None


def match_ethiopian_phone_mask(stored_phone: Optional[str], masked_phone: str) -> bool:
    """Match E.164 stored phone against Telebirr masked phone (e.g. 2519****4462)."""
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
    return core[0] == mask_match.group(1) and core[-4:] == mask_match.group(2)


def mask_phone_for_display(phone: Optional[str]) -> str:
    """Mask phone number for UI and safe logging."""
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
    user: Optional[User],
    *,
    room_id: int,
    salt: str,
    fallback_label: Optional[str] = None,
) -> str:
    """Return privacy-safe winner display string."""
    if user is None:
        return fallback_label or "Phone Participant"
    if user.username:
        return f"@{user.username}"
    digest = hmac.new(
        salt.encode("utf-8"),
        f"{room_id}:{user.telegram_user_id}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()[:8]
    return f"Participant #{digest}"
