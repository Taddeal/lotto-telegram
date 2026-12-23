"""Telegram bot reply, WebApp launcher, and admin inline keyboards."""

from __future__ import annotations

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
    WebAppInfo,
)


def phone_share_keyboard() -> ReplyKeyboardMarkup:
    """One-tap verified Telegram phone share keyboard."""
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton("📱 Share My Phone Number", request_contact=True)]],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def miniapp_launch_keyboard(miniapp_url: str) -> InlineKeyboardMarkup:
    """Inline WebApp launcher button."""
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    "🚀 Open Sheger Equb Mini App",
                    web_app=WebAppInfo(url=miniapp_url),
                )
            ]
        ]
    )


def miniapp_reply_keyboard(miniapp_url: str) -> ReplyKeyboardMarkup:
    """Persistent reply keyboard with Mini App button and profile shortcut."""
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton("🎮 Open Mini App", web_app=WebAppInfo(url=miniapp_url))],
            ["📱 Update Phone", "ℹ️ Help"],
        ],
        resize_keyboard=True,
    )


def admin_deposit_review_keyboard(deposit_id: int) -> InlineKeyboardMarkup:
    """Inline approve/reject buttons for manual screenshot deposits."""
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    "✅ Approve Deposit", callback_data=f"dep_approve:{deposit_id}"
                ),
                InlineKeyboardButton(
                    "❌ Reject Deposit", callback_data=f"dep_reject:{deposit_id}"
                ),
            ]
        ]
    )


def admin_withdrawal_review_keyboard(withdrawal_id: int) -> InlineKeyboardMarkup:
    """Inline mark-paid/reject buttons for withdrawal requests."""
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    "✅ Mark Paid", callback_data=f"wdr_approve:{withdrawal_id}"
                ),
                InlineKeyboardButton(
                    "❌ Reject", callback_data=f"wdr_reject:{withdrawal_id}"
                ),
            ]
        ]
    )
