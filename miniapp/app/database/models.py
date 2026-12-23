"""SQLAlchemy 2.x models for the Mini App Wallet, Timed Rooms, Phone Reservations, and Draws."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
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
    """Normalize naive SQLite datetimes to UTC-aware datetimes."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class Base(DeclarativeBase):
    """Declarative base."""


class User(Base):
    """Telegram user profile, verified phone, and wallet balance."""

    __tablename__ = "ma_users"
    __table_args__ = (
        CheckConstraint(
            "main_balance_minor >= 0", name="ck_ma_user_main_balance_nonneg"
        ),
        CheckConstraint(
            "reserved_balance_minor >= 0", name="ck_ma_user_reserved_balance_nonneg"
        ),
    )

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
    main_balance_minor: Mapped[int] = mapped_column(
        Integer, default=0, nullable=False
    )
    reserved_balance_minor: Mapped[int] = mapped_column(
        Integer, default=0, nullable=False
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    registered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )


class WalletLedgerTx(Base):
    """Immutable audit trail of every wallet credit, debit, lock, and unlock."""

    __tablename__ = "ma_wallet_ledger_txs"
    __table_args__ = (
        CheckConstraint("amount_minor > 0", name="ck_ma_wallet_tx_amount_positive"),
        CheckConstraint(
            "tx_type IN ('deposit_sms', 'deposit_manual', 'ticket_purchase', 'prize_win', "
            "'withdrawal_hold', 'withdrawal_paid', 'withdrawal_rejected')",
            name="ck_ma_wallet_tx_type_valid",
        ),
        CheckConstraint(
            "direction IN ('credit', 'debit', 'lock', 'unlock')",
            name="ck_ma_wallet_tx_direction_valid",
        ),
    )

    id: Mapped[int] = mapped_column(PK_INT, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        PK_INT, ForeignKey("ma_users.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    tx_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    direction: Mapped[str] = mapped_column(String(16), nullable=False)
    amount_minor: Mapped[int] = mapped_column(Integer, nullable=False)
    balance_after_minor: Mapped[int] = mapped_column(Integer, nullable=False)
    reserved_after_minor: Mapped[int] = mapped_column(Integer, nullable=False)
    reference_code: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False, index=True
    )


class DepositRequest(Base):
    """User wallet deposit claim via Telebirr Tx ID or screenshot fallback."""

    __tablename__ = "ma_deposit_requests"
    __table_args__ = (
        CheckConstraint(
            "expected_amount_minor IS NULL OR expected_amount_minor > 0",
            name="ck_ma_deposit_expected_positive",
        ),
        CheckConstraint(
            "credited_amount_minor IS NULL OR credited_amount_minor > 0",
            name="ck_ma_deposit_credited_positive",
        ),
        CheckConstraint(
            "status IN ('pending_tx', 'pending_admin_review', 'approved', 'rejected')",
            name="ck_ma_deposit_status_valid",
        ),
    )

    id: Mapped[int] = mapped_column(PK_INT, primary_key=True, autoincrement=True)
    deposit_code: Mapped[str] = mapped_column(
        String(32), unique=True, nullable=False, index=True
    )
    user_id: Mapped[int] = mapped_column(
        PK_INT, ForeignKey("ma_users.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    expected_amount_minor: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    credited_amount_minor: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    currency: Mapped[str] = mapped_column(String(8), default="ETB", nullable=False)
    method: Mapped[str] = mapped_column(
        String(32), default="tx_claim", nullable=False
    )
    status: Mapped[str] = mapped_column(
        String(32), default="pending_tx", nullable=False, index=True
    )
    claimed_tx_ref: Mapped[Optional[str]] = mapped_column(
        String(64), nullable=True, index=True
    )
    verified_tx_ref: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    screenshot_file_id: Mapped[Optional[str]] = mapped_column(
        String(256), nullable=True
    )
    screenshot_caption: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    confirmed_by: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    reviewed_by_telegram_id: Mapped[Optional[int]] = mapped_column(
        BigInteger, nullable=True
    )
    review_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    resolved_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class WithdrawalRequest(Base):
    """User request to withdraw wallet funds to their verified Telebirr phone."""

    __tablename__ = "ma_withdrawal_requests"
    __table_args__ = (
        CheckConstraint("amount_minor > 0", name="ck_ma_withdrawal_amount_positive"),
        CheckConstraint(
            "status IN ('pending', 'paid', 'rejected')",
            name="ck_ma_withdrawal_status_valid",
        ),
    )

    id: Mapped[int] = mapped_column(PK_INT, primary_key=True, autoincrement=True)
    withdrawal_code: Mapped[str] = mapped_column(
        String(32), unique=True, nullable=False, index=True
    )
    user_id: Mapped[int] = mapped_column(
        PK_INT, ForeignKey("ma_users.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    amount_minor: Mapped[int] = mapped_column(Integer, nullable=False)
    currency: Mapped[str] = mapped_column(String(8), default="ETB", nullable=False)
    destination_phone: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(
        String(24), default="pending", nullable=False, index=True
    )
    payout_tx_ref: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    reviewed_by_telegram_id: Mapped[Optional[int]] = mapped_column(
        BigInteger, nullable=True
    )
    review_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    resolved_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class Room(Base):
    """Equb / lottery room round with fixed prize tiers and optional selection timer."""

    __tablename__ = "ma_rooms"
    __table_args__ = (
        CheckConstraint("capacity > 0", name="ck_ma_room_capacity_positive"),
        CheckConstraint("tickets_sold >= 0", name="ck_ma_room_sold_nonneg"),
        CheckConstraint("tickets_sold <= capacity", name="ck_ma_room_sold_lte_capacity"),
        CheckConstraint("stake_minor > 0", name="ck_ma_room_stake_positive"),
        CheckConstraint("total_prize_minor >= 0", name="ck_ma_room_total_prize_nonneg"),
        CheckConstraint(
            "max_picks_per_user IS NULL OR max_picks_per_user > 0",
            name="ck_ma_room_max_picks_positive",
        ),
        CheckConstraint(
            "status IN ('draft', 'open', 'closed', 'drawn')",
            name="ck_ma_room_status_valid",
        ),
    )

    id: Mapped[int] = mapped_column(PK_INT, primary_key=True, autoincrement=True)
    round_code: Mapped[str] = mapped_column(
        String(32), unique=True, nullable=False, index=True
    )
    round_number: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    category_tag: Mapped[str] = mapped_column(String(64), default="Zema", nullable=False)
    capacity: Mapped[int] = mapped_column(Integer, default=50, nullable=False)
    tickets_sold: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    stake_minor: Mapped[int] = mapped_column(Integer, nullable=False)
    currency: Mapped[str] = mapped_column(String(8), default="ETB", nullable=False)
    max_picks_per_user: Mapped[Optional[int]] = mapped_column(
        Integer, nullable=True
    )
    prize_tiers_json: Mapped[str] = mapped_column(Text, nullable=False)
    total_prize_minor: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), default="draft", nullable=False, index=True
    )
    duration_minutes: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    selection_ends_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    video_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    telegram_video_file_id: Mapped[Optional[str]] = mapped_column(
        String(256), nullable=True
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

    draw: Mapped[Optional["Draw"]] = relationship(back_populates="room")

    @property
    def prize_tiers(self) -> list[dict[str, int]]:
        """Decode fixed rank prize list sorted by rank ascending."""
        items: list[dict[str, Any]] = json.loads(self.prize_tiers_json)
        return sorted(
            [
                {"rank": int(i["rank"]), "amount_minor": int(i["amount_minor"])}
                for i in items
            ],
            key=lambda x: x["rank"],
        )


class AdminPhoneReservation(Base):
    """Admin-managed offline phone reservation (immediate accepted OR 10-min unaccepted hold)."""

    __tablename__ = "ma_admin_phone_reservations"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending_payment', 'accepted', 'expired', 'released')",
            name="ck_ma_phone_res_status_valid",
        ),
    )

    id: Mapped[int] = mapped_column(PK_INT, primary_key=True, autoincrement=True)
    room_id: Mapped[int] = mapped_column(
        PK_INT, ForeignKey("ma_rooms.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    reservation_code: Mapped[str] = mapped_column(
        String(32), unique=True, nullable=False, index=True
    )
    selected_numbers_json: Mapped[str] = mapped_column(Text, nullable=False)
    buyer_name: Mapped[str] = mapped_column(String(128), nullable=False)
    buyer_phone: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    linked_user_id: Mapped[Optional[int]] = mapped_column(
        PK_INT, ForeignKey("ma_users.id", ondelete="SET NULL"), nullable=True
    )
    status: Mapped[str] = mapped_column(
        String(24), default="pending_payment", nullable=False, index=True
    )
    payment_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    reverify_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    expires_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )
    created_by_telegram_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    accepted_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    released_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    @property
    def selected_numbers(self) -> list[int]:
        """Decode reserved ticket numbers."""
        return [int(n) for n in json.loads(self.selected_numbers_json)]


class Ticket(Base):
    """Issued ticket (wallet-purchased or admin phone accepted)."""

    __tablename__ = "ma_tickets"
    __table_args__ = (
        UniqueConstraint("room_id", "ticket_number", name="uq_ma_room_ticket_number"),
        CheckConstraint("ticket_number > 0", name="ck_ma_ticket_number_positive"),
        CheckConstraint("stake_minor >= 0", name="ck_ma_ticket_stake_nonneg"),
        CheckConstraint("source IN ('wallet', 'admin_phone')", name="ck_ma_ticket_source"),
        CheckConstraint("status IN ('active', 'won', 'lost')", name="ck_ma_ticket_status"),
        CheckConstraint(
            "payout_status IN ('none', 'credited_wallet', 'offline_payout_needed', 'offline_paid')",
            name="ck_ma_ticket_payout_status",
        ),
        Index("ix_ma_tickets_room_user", "room_id", "user_id"),
    )

    id: Mapped[int] = mapped_column(PK_INT, primary_key=True, autoincrement=True)
    room_id: Mapped[int] = mapped_column(
        PK_INT, ForeignKey("ma_rooms.id", ondelete="RESTRICT"), nullable=False
    )
    user_id: Mapped[Optional[int]] = mapped_column(
        PK_INT, ForeignKey("ma_users.id", ondelete="RESTRICT"), nullable=True
    )
    phone_reservation_id: Mapped[Optional[int]] = mapped_column(
        PK_INT,
        ForeignKey("ma_admin_phone_reservations.id", ondelete="SET NULL"),
        nullable=True,
    )
    ticket_number: Mapped[int] = mapped_column(Integer, nullable=False)
    stake_minor: Mapped[int] = mapped_column(Integer, nullable=False)
    source: Mapped[str] = mapped_column(String(24), default="wallet", nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="active", nullable=False)
    win_rank: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    prize_won_minor: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    payout_status: Mapped[str] = mapped_column(
        String(32), default="none", nullable=False
    )
    issued_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )


class Draw(Base):
    """Admin-recorded draw outcome and video evidence metadata for a room."""

    __tablename__ = "ma_draws"

    id: Mapped[int] = mapped_column(PK_INT, primary_key=True, autoincrement=True)
    room_id: Mapped[int] = mapped_column(
        PK_INT,
        ForeignKey("ma_rooms.id", ondelete="RESTRICT"),
        unique=True,
        nullable=False,
    )
    winners_json: Mapped[str] = mapped_column(Text, nullable=False)
    video_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    telegram_video_file_id: Mapped[Optional[str]] = mapped_column(
        String(256), nullable=True
    )
    drawn_by_telegram_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    announcement_sent: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False
    )
    drawn_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )

    room: Mapped["Room"] = relationship(back_populates="draw")


class SmsTransaction(Base):
    """Deduplicated parsed Telebirr 127 credit SMS forwarded for wallet deposits."""

    __tablename__ = "ma_sms_transactions"
    __table_args__ = (
        CheckConstraint("amount_minor > 0", name="ck_ma_sms_amount_positive"),
        CheckConstraint(
            "status IN ('matched', 'unmatched', 'ambiguous', 'manually_resolved')",
            name="ck_ma_sms_status_valid",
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
    matched_deposit_id: Mapped[Optional[int]] = mapped_column(
        PK_INT, ForeignKey("ma_deposit_requests.id", ondelete="SET NULL"), nullable=True
    )
    matched_user_id: Mapped[Optional[int]] = mapped_column(
        PK_INT, ForeignKey("ma_users.id", ondelete="SET NULL"), nullable=True
    )
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    processed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )


class AuditEvent(Base):
    """Append-only security and operational audit log."""

    __tablename__ = "ma_audit_events"

    id: Mapped[int] = mapped_column(PK_INT, primary_key=True, autoincrement=True)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    actor_telegram_id: Mapped[Optional[int]] = mapped_column(
        BigInteger, nullable=True, index=True
    )
    actor_type: Mapped[str] = mapped_column(String(32), nullable=False)
    room_id: Mapped[Optional[int]] = mapped_column(
        PK_INT, ForeignKey("ma_rooms.id", ondelete="SET NULL"), nullable=True
    )
    details_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False, index=True
    )


class DepositScreenshot(Base):
    """Binary image bytes stored for admin review inside Mini App & offline fallback."""

    __tablename__ = "ma_deposit_screenshots"

    id: Mapped[int] = mapped_column(PK_INT, primary_key=True, autoincrement=True)
    deposit_id: Mapped[int] = mapped_column(
        PK_INT,
        ForeignKey("ma_deposit_requests.id", ondelete="CASCADE"),
        unique=True,
        nullable=False,
        index=True,
    )
    content_type: Mapped[str] = mapped_column(
        String(64), default="image/jpeg", nullable=False
    )
    image_bytes: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
