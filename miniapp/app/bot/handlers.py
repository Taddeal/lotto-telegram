"""Telegram bot handlers for phone-first verification, Mini App launch, video upload, and admin actions."""

from __future__ import annotations

import logging
import re
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker
from telegram import MenuButtonWebApp, Update, WebAppInfo
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from app.bot.keyboards import (
    miniapp_launch_keyboard,
    miniapp_reply_keyboard,
    phone_share_keyboard,
)
from app.config import Settings
from app.database.connection import write_transaction
from app.database.models import DepositRequest, User, WithdrawalRequest
from app.services.draw import attach_draw_video
from app.services.exceptions import DomainError, format_minor_amount
from app.services.notifications import notify_wallet_deposit_credited, safe_send
from app.services.registration import (
    mask_phone_for_display,
    register_or_update_user,
    require_admin,
    update_user_phone,
)
from app.services.wallet import (
    approve_deposit_manually,
    approve_withdrawal_manually,
    reject_deposit_manually,
    reject_withdrawal_manually,
)

logger = logging.getLogger(__name__)
_SET_VIDEO_RE = re.compile(r"^/set_video\s+(\d+)\s*$", re.IGNORECASE)


def _deps(context: ContextTypes.DEFAULT_TYPE) -> tuple[sessionmaker[Session], Settings]:
    return context.application.bot_data["session_factory"], context.application.bot_data["settings"]


async def _send_miniapp_launcher(
    update: Update, settings: Settings, user: User
) -> None:
    if update.effective_message is None:
        return
    url = settings.MINIAPP_URL
    bal = format_minor_amount(user.main_balance_minor)
    if url and url.startswith("https://"):
        await update.effective_message.reply_text(
            f"✅ Phone verified ({mask_phone_for_display(user.phone_number)}).\n"
            f"💰 Wallet Balance: {bal}\n\n"
            "Tap below to open the Sheger Equb Mini App:",
            reply_markup=miniapp_launch_keyboard(url),
        )
        await update.effective_message.reply_text(
            "Quick Menu:",
            reply_markup=miniapp_reply_keyboard(url),
        )
    else:
        await update.effective_message.reply_text(
            f"✅ Phone verified ({mask_phone_for_display(user.phone_number)}).\n"
            f"💰 Wallet Balance: {bal}\n\n"
            "Set an HTTPS MINIAPP_URL (automatic on Render) to enable the in-Telegram Mini App button.",
        )


async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Phone-first /start gate before launching Mini App."""
    tg_user = update.effective_user
    if tg_user is None or update.effective_message is None:
        return
    session_factory, settings = _deps(context)
    with session_factory() as session:
        with write_transaction(session):
            user = register_or_update_user(
                session,
                telegram_user_id=tg_user.id,
                username=tg_user.username,
                first_name=tg_user.first_name,
                last_name=tg_user.last_name,
            )
            session.flush()
            session.expunge(user)

    if not user.phone_number:
        await update.effective_message.reply_text(
            f"👋 Welcome to {settings.APP_NAME}, {tg_user.first_name or 'Player'}!\n\n"
            "Before entering the Mini App, please share your verified phone number "
            "so we can credit your Telebirr deposits and process withdrawals automatically.",
            reply_markup=phone_share_keyboard(),
        )
        return

    await _send_miniapp_launcher(update, settings, user)


async def phone_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Prompt user to share or update verified phone number."""
    if update.effective_message is None:
        return
    await update.effective_message.reply_text(
        "📱 Tap below to share your verified Telegram phone number:",
        reply_markup=phone_share_keyboard(),
    )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Show quick user/admin help."""
    if update.effective_message is None:
        return
    await update.effective_message.reply_text(
        "ℹ️ Sheger Equb Mini App:\n"
        "1. Share your phone number (/start or /phone).\n"
        "2. Open the Mini App to view live rooms, pick numbers, deposit via Telebirr, view draw videos, and withdraw.\n"
        "Admins: send a draw video with caption `/set_video <room_id>` to attach Telegram video evidence directly."
    )


async def contact_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Verify Telegram contact ownership, store E.164 phone, and show Mini App button."""
    message = update.effective_message
    tg_user = update.effective_user
    if message is None or tg_user is None or message.contact is None:
        return
    session_factory, settings = _deps(context)
    try:
        user = update_user_phone(
            session_factory,
            actor_telegram_id=tg_user.id,
            contact_user_id=message.contact.user_id,
            raw_phone=message.contact.phone_number,
            username=tg_user.username,
            first_name=tg_user.first_name,
            last_name=tg_user.last_name,
        )
    except DomainError as exc:
        await message.reply_text(f"❌ {exc}", reply_markup=phone_share_keyboard())
        return

    await _send_miniapp_launcher(update, settings, user)


async def admin_video_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Allow admins to upload a draw video directly in Telegram with caption '/set_video <room_id>'."""
    message = update.effective_message
    tg_user = update.effective_user
    if message is None or tg_user is None or message.video is None:
        return
    caption = (message.caption or "").strip()
    match = _SET_VIDEO_RE.match(caption)
    if not match:
        await message.reply_text(
            "To attach this video to a room draw, resend with caption: `/set_video <room_id>`"
        )
        return
    room_id = int(match.group(1))
    session_factory, settings = _deps(context)
    try:
        require_admin(session_factory, tg_user.id, settings, action="set_video", room_id=room_id)
        with session_factory() as session:
            with write_transaction(session):
                room = attach_draw_video(
                    session,
                    room_id=room_id,
                    admin_telegram_id=tg_user.id,
                    telegram_video_file_id=message.video.file_id,
                )
        await message.reply_text(
            f"🎬 Video attached to '{room.title}' ({room.round_code})! Players can now watch it in History."
        )
    except DomainError as exc:
        await message.reply_text(f"❌ {exc}")


async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle admin deposit/withdrawal approval inline buttons in Telegram chat."""
    query = update.callback_query
    tg_user = update.effective_user
    if query is None or query.data is None or tg_user is None:
        return
    parts = query.data.split(":")
    action = parts[0]
    if action not in ("dep_approve", "dep_reject", "wdr_approve", "wdr_reject"):
        await query.answer()
        return

    session_factory, settings = _deps(context)
    target_id = int(parts[1])
    try:
        require_admin(session_factory, tg_user.id, settings, action=action)
    except DomainError as exc:
        await query.answer(str(exc), show_alert=True)
        return

    await query.answer()
    try:
        if action == "dep_approve":
            with session_factory() as session:
                dep = session.scalar(
                    select(DepositRequest).where(DepositRequest.id == target_id)
                )
                if dep is None or dep.expected_amount_minor is None:
                    await query.message.reply_text(
                        "Open the Mini App Admin tab to enter the exact credited ETB amount."
                    )
                    return
                with write_transaction(session):
                    dep, buyer = approve_deposit_manually(
                        session,
                        deposit_id=target_id,
                        amount_minor=dep.expected_amount_minor,
                        admin_telegram_id=tg_user.id,
                    )
            await notify_wallet_deposit_credited(
                context.bot,
                telegram_user_id=buyer.telegram_user_id,
                amount_minor=dep.credited_amount_minor or 0,
                new_balance_minor=buyer.main_balance_minor,
                tx_ref=dep.deposit_code,
            )
            await query.edit_message_caption(
                caption=f"✅ Deposit {dep.deposit_code} APPROVED ({format_minor_amount(dep.credited_amount_minor or 0)})."
            )
            return

        if action == "dep_reject":
            with session_factory() as session:
                with write_transaction(session):
                    dep, buyer = reject_deposit_manually(
                        session, deposit_id=target_id, admin_telegram_id=tg_user.id
                    )
            await safe_send(
                context.bot,
                buyer.telegram_user_id,
                f"❌ Deposit {dep.deposit_code} was rejected by admin.",
            )
            await query.edit_message_caption(
                caption=f"❌ Deposit {dep.deposit_code} REJECTED."
            )
            return

        if action == "wdr_approve":
            with session_factory() as session:
                with write_transaction(session):
                    wd, buyer = approve_withdrawal_manually(
                        session, withdrawal_id=target_id, admin_telegram_id=tg_user.id
                    )
            await safe_send(
                context.bot,
                buyer.telegram_user_id,
                f"✅ Withdrawal {wd.withdrawal_code} ({format_minor_amount(wd.amount_minor)}) has been sent to {wd.destination_phone}!",
            )
            await query.edit_message_text(
                f"✅ Withdrawal {wd.withdrawal_code} marked PAID."
            )
            return

        if action == "wdr_reject":
            with session_factory() as session:
                with write_transaction(session):
                    wd, buyer = reject_withdrawal_manually(
                        session, withdrawal_id=target_id, admin_telegram_id=tg_user.id
                    )
            await safe_send(
                context.bot,
                buyer.telegram_user_id,
                f"❌ Withdrawal {wd.withdrawal_code} was rejected. {format_minor_amount(wd.amount_minor)} returned to your Main Balance.",
            )
            await query.edit_message_text(
                f"❌ Withdrawal {wd.withdrawal_code} REJECTED (funds unlocked)."
            )
    except DomainError as exc:
        await query.message.reply_text(f"❌ {exc}")


async def text_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle reply button shortcuts."""
    if update.effective_message is None or not update.effective_message.text:
        return
    txt = update.effective_message.text.strip()
    if txt == "📱 Update Phone":
        await phone_command(update, context)
    elif txt == "ℹ️ Help":
        await help_command(update, context)
    else:
        await start_command(update, context)


async def configure_bot_menu_button(application: Application, settings: Settings) -> None:
    """Set persistent Telegram chat menu button to launch Mini App when HTTPS URL is known."""
    url = settings.MINIAPP_URL
    if url and url.startswith("https://"):
        try:
            await application.bot.set_chat_menu_button(
                menu_button=MenuButtonWebApp(
                    text="Sheger Equb", web_app=WebAppInfo(url=url)
                )
            )
        except Exception as exc:
            logger.warning("Could not set chat menu button: %s", exc)


async def _bot_error_handler(
    update: object, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Log unhandled bot handler exceptions cleanly."""
    logger.error(
        "Unhandled Telegram bot update error",
        exc_info=context.error,
        extra={"context": {"has_update": update is not None}},
    )


def register_bot_handlers(
    application: Application,
    *,
    session_factory: sessionmaker[Session],
    settings: Settings,
) -> None:
    """Register Mini App launcher, phone verification, video upload, and review callbacks."""
    application.bot_data["session_factory"] = session_factory
    application.bot_data["settings"] = settings

    application.add_error_handler(_bot_error_handler)
    application.add_handler(CommandHandler("start", start_command))
    application.add_handler(CommandHandler("phone", phone_command))
    application.add_handler(CommandHandler("help", help_command))
    application.add_handler(CallbackQueryHandler(callback_handler))
    application.add_handler(MessageHandler(filters.CONTACT, contact_handler))
    application.add_handler(MessageHandler(filters.VIDEO, admin_video_handler))
    application.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND, text_handler)
    )
