"""SQLAlchemy 2.x database models portable across PostgreSQL and SQLite."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

PK_INT = BigInteger().with_variant(Integer, "sqlite")


def utcnow() -> datetime:
    """Return timezone-aware UTC timestamp."""
    return datetime.now(timezone.utc)


def ensure_utc(dt: Optional[datetime]) -> Optional[datetime]:
    """Normalize naive datetimes (e.g. returned by SQLite) to UTC-aware datetimes."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class Base(DeclarativeBase):
    """Declarative base for all ORM models."""


class User(Base):
    """Registered Telegram participant."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(PK_INT, primary_key=True, autoincrement=True)
    telegram_user_id: Mapped[int] = mapped_column(
        BigInteger, unique=True, nullable=False, index=True
    )
    username: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    first_name: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    last_name: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    phone_number: Mapped[Optional[str]] = mapped_column(
        String(32), nullable=True, index=True
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    registered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )

    orders: Mapped[list["LotteryOrder"]] = relationship(back_populates="user")
    tickets: Mapped[list["Ticket"]] = relationship(back_populates="user")


class Lottery(Base):
    """Lottery draw round configuration and capacity counters."""

    __tablename__ = "lotteries"
    __table_args__ = (
        CheckConstraint("capacity > 0", name="ck_lottery_capacity_positive"),
        CheckConstraint("tickets_assigned >= 0", name="ck_lottery_assigned_nonneg"),
        CheckConstraint(
            "tickets_assigned <= capacity", name="ck_lottery_assigned_lte_capacity"
        ),
        CheckConstraint(
            "ticket_price_minor >= 0", name="ck_lottery_ticket_price_nonneg"
        ),
        CheckConstraint(
            "prize_amount_minor >= 0", name="ck_lottery_prize_amount_nonneg"
        ),
        CheckConstraint(
            "max_tickets_per_user IS NULL OR max_tickets_per_user > 0",
            name="ck_lottery_max_per_user_positive",
        ),
        CheckConstraint(
            "status IN ('draft', 'open', 'closed', 'drawn', 'cancelled')",
            name="ck_lottery_status_valid",
        ),
    )

    id: Mapped[int] = mapped_column(PK_INT, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    prize_description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    prize_amount_minor: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    ticket_price_minor: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    currency: Mapped[str] = mapped_column(String(8), default="ETB", nullable=False)
    capacity: Mapped[int] = mapped_column(Integer, default=25, nullable=False)
    tickets_assigned: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_tickets_per_user: Mapped[Optional[int]] = mapped_column(
        Integer, nullable=True
    )
    auto_draw_on_full: Mapped[bool] = mapped_column(
        Boolean, default=True, nullable=False
    )
    status: Mapped[str] = mapped_column(
        String(20), default="draft", nullable=False, index=True
    )
    created_by_telegram_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    opened_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    closed_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    drawn_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    orders: Mapped[list["LotteryOrder"]] = relationship(back_populates="lottery")
    tickets: Mapped[list["Ticket"]] = relationship(back_populates="lottery")
    draw: Mapped[Optional["Draw"]] = relationship(back_populates="lottery")


class LotteryOrder(Base):
    """Unified single- or multi-number reservation order and payment settlement state."""

    __tablename__ = "lottery_orders"
    __table_args__ = (
        CheckConstraint("ticket_count > 0", name="ck_order_ticket_count_positive"),
        CheckConstraint(
            "unit_amount_minor >= 0", name="ck_order_unit_amount_nonneg"
        ),
        CheckConstraint(
            "total_amount_minor >= 0", name="ck_order_total_amount_nonneg"
        ),
        CheckConstraint(
            "status IN ('pending', 'pending_admin_review', 'confirmed', 'cancelled', 'rejected', 'expired')",
            name="ck_order_status_valid",
        ),
        Index(
            "ix_lottery_orders_lottery_user_status",
            "lottery_id",
            "user_id",
            "status",
        ),
    )

    id: Mapped[int] = mapped_column(PK_INT, primary_key=True, autoincrement=True)
    order_code: Mapped[str] = mapped_column(
        String(32), unique=True, nullable=False, index=True
    )
    lottery_id: Mapped[int] = mapped_column(
        PK_INT, ForeignKey("lotteries.id", ondelete="RESTRICT"), nullable=False
    )
    user_id: Mapped[int] = mapped_column(
        PK_INT, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    selected_numbers_json: Mapped[str] = mapped_column(Text, nullable=False)
    ticket_count: Mapped[int] = mapped_column(Integer, nullable=False)
    unit_amount_minor: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    total_amount_minor: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    currency: Mapped[str] = mapped_column(String(8), default="ETB", nullable=False)
    status: Mapped[str] = mapped_column(
        String(32), default="pending", nullable=False, index=True
    )
    payment_method: Mapped[str] = mapped_column(
        String(32), default="telebirr_sms", nullable=False
    )
    claimed_tx_ref: Mapped[Optional[str]] = mapped_column(
        String(64), nullable=True, index=True
    )
    verified_tx_ref: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    screenshot_file_id: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    screenshot_file_type: Mapped[Optional[str]] = mapped_column(
        String(32), nullable=True
    )
    screenshot_caption: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    screenshot_submitted_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    confirmed_by: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    reviewed_by_telegram_id: Mapped[Optional[int]] = mapped_column(
        BigInteger, nullable=True
    )
    review_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    reviewed_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    confirmed_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    cancelled_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    lottery: Mapped["Lottery"] = relationship(back_populates="orders")
    user: Mapped["User"] = relationship(back_populates="orders")
    tickets: Mapped[list["Ticket"]] = relationship(back_populates="order")

    @property
    def selected_numbers(self) -> list[int]:
        """Decode JSON list of reserved ticket numbers."""
        return [int(n) for n in json.loads(self.selected_numbers_json)]


class Ticket(Base):
    """Confirmed lottery ticket assigned to a user."""

    __tablename__ = "tickets"
    __table_args__ = (
        UniqueConstraint(
            "lottery_id", "ticket_number", name="uq_ticket_lottery_number"
        ),
        CheckConstraint("ticket_number > 0", name="ck_ticket_number_positive"),
        CheckConstraint("status IN ('active', 'void')", name="ck_ticket_status_valid"),
        Index("ix_tickets_lottery_user", "lottery_id", "user_id"),
    )

    id: Mapped[int] = mapped_column(PK_INT, primary_key=True, autoincrement=True)
    lottery_id: Mapped[int] = mapped_column(
        PK_INT, ForeignKey("lotteries.id", ondelete="RESTRICT"), nullable=False
    )
    user_id: Mapped[int] = mapped_column(
        PK_INT, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    order_id: Mapped[Optional[int]] = mapped_column(
        PK_INT, ForeignKey("lottery_orders.id", ondelete="SET NULL"), nullable=True
    )
    ticket_number: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="active", nullable=False)
    issued_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )

    lottery: Mapped["Lottery"] = relationship(back_populates="tickets")
    user: Mapped["User"] = relationship(back_populates="tickets")
    order: Mapped[Optional["LotteryOrder"]] = relationship(back_populates="tickets")


class SmsTransaction(Base):
    """Deduplicated parsed Telebirr credit SMS forwarded by the Android SMS Forwarder."""

    __tablename__ = "sms_transactions"
    __table_args__ = (
        CheckConstraint("amount_minor > 0", name="ck_sms_amount_positive"),
        CheckConstraint(
            "status IN ('matched', 'unmatched', 'ambiguous', 'ignored_amount_mismatch', "
            "'late_conflict_needs_review', 'manually_resolved')",
            name="ck_sms_status_valid",
        ),
    )

    id: Mapped[int] = mapped_column(PK_INT, primary_key=True, autoincrement=True)
    tx_number: Mapped[str] = mapped_column(
        String(64), unique=True, nullable=False, index=True
    )
    sender: Mapped[str] = mapped_column(String(32), nullable=False)
    sim: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    receiver_name: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    payer_name: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    payer_masked_phone: Mapped[str] = mapped_column(String(32), nullable=False)
    amount_minor: Mapped[int] = mapped_column(Integer, nullable=False)
    currency: Mapped[str] = mapped_column(String(8), default="ETB", nullable=False)
    sms_timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    sent_stamp_ms: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    received_stamp_ms: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    raw_text_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    matched_order_id: Mapped[Optional[int]] = mapped_column(
        PK_INT, ForeignKey("lottery_orders.id", ondelete="SET NULL"), nullable=True
    )
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    processed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )


class Draw(Base):
    """Exactly-once cryptographic draw record per lottery."""

    __tablename__ = "draws"
    __table_args__ = (
        CheckConstraint(
            "eligible_ticket_count > 0", name="ck_draw_eligible_positive"
        ),
    )

    id: Mapped[int] = mapped_column(PK_INT, primary_key=True, autoincrement=True)
    lottery_id: Mapped[int] = mapped_column(
        PK_INT,
        ForeignKey("lotteries.id", ondelete="RESTRICT"),
        unique=True,
        nullable=False,
    )
    winning_ticket_id: Mapped[int] = mapped_column(
        PK_INT,
        ForeignKey("tickets.id", ondelete="RESTRICT"),
        unique=True,
        nullable=False,
    )
    winning_ticket_number: Mapped[int] = mapped_column(Integer, nullable=False)
    winner_user_id: Mapped[int] = mapped_column(
        PK_INT, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    eligible_ticket_count: Mapped[int] = mapped_column(Integer, nullable=False)
    frozen_entries_json: Mapped[str] = mapped_column(Text, nullable=False)
    entries_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    algorithm_version: Mapped[str] = mapped_column(
        String(64),
        default="secrets.choice-v1-sha256-canonical-json",
        nullable=False,
    )
    announcement_sent: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False
    )
    announcement_sent_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    drawn_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )

    lottery: Mapped["Lottery"] = relationship(back_populates="draw")


class AuditEvent(Base):
    """Append-only operational and security audit log."""

    __tablename__ = "audit_events"

    id: Mapped[int] = mapped_column(PK_INT, primary_key=True, autoincrement=True)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    actor_telegram_id: Mapped[Optional[int]] = mapped_column(
        BigInteger, nullable=True, index=True
    )
    actor_type: Mapped[str] = mapped_column(String(32), nullable=False)
    lottery_id: Mapped[Optional[int]] = mapped_column(
        PK_INT, ForeignKey("lotteries.id", ondelete="SET NULL"), nullable=True
    )
    details_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False, index=True
    )
