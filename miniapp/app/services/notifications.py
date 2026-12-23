"""Post-commit Telegram notifications for wallet credits, withdrawals, and room draws."""

from __future__ import annotations

import logging
from typing import Optional

from telegram import Bot

from app.config import Settings
from app.services.draw import DrawOutcome
from app.services.exceptions import format_minor_amount

logger = logging.getLogger(__name__)


async def safe_send(bot: Optional[Bot], chat_id: int | str, text: str) -> bool:
    """Best-effort Telegram DM/channel post after transaction commit."""
    if bot is None:
        return False
    try:
        await bot.send_message(chat_id=chat_id, text=text)
        return True
    except Exception as exc:
        logger.warning(
            "Telegram notification failed",
            extra={"context": {"chat_id": str(chat_id), "error": str(exc)}},
        )
        return False


async def notify_wallet_deposit_credited(
    bot: Optional[Bot],
    *,
    telegram_user_id: int,
    amount_minor: int,
    new_balance_minor: int,
    tx_ref: Optional[str],
) -> None:
    """Notify user when Telebirr deposit is credited."""
    msg = (
        f"✅ Deposit Credited!\n"
        f"Amount: +{format_minor_amount(amount_minor)}\n"
        f"Tx Ref: {tx_ref or '-'}\n"
        f"New Wallet Balance: {format_minor_amount(new_balance_minor)}"
    )
    await safe_send(bot, telegram_user_id, msg)


async def notify_draw_published(
    bot: Optional[Bot],
    settings: Settings,
    outcome: DrawOutcome,
) -> None:
    """Notify winners, admins (including offline payout alerts), and announcement channel."""
    if bot is None:
        return

    room = outcome.room
    winner_lines = []
    offline_lines = []

    for w in outcome.winner_records:
        amt = format_minor_amount(w["prize_minor"])
        winner_lines.append(
            f"Rank #{w['rank']}: Ticket #{w['ticket_number']} — {w['public_display']} ({amt})"
        )
        if w["payout_status"] == "credited_wallet" and w["telegram_user_id"]:
            await safe_send(
                bot,
                w["telegram_user_id"],
                f"🎊 Congratulations! You won Rank #{w['rank']} in '{room.title}'!\n"
                f"🎟️ Ticket #{w['ticket_number']}\n"
                f"💰 +{amt} has been credited directly to your Wallet!",
            )
        elif w["payout_status"] == "offline_payout_needed":
            offline_lines.append(
                f"Rank #{w['rank']} Ticket #{w['ticket_number']}: {w['buyer_name']} "
                f"({w['buyer_phone'] or 'no phone'}) — {amt}"
            )

    if settings.TELEGRAM_ANNOUNCEMENT_CHANNEL_ID:
        video_note = f"\n🎬 Video: {room.video_url}" if room.video_url else ""
        channel_msg = (
            f"🏆 DRAW RESULTS — {room.title} ({room.round_code})\n\n"
            + "\n".join(winner_lines)
            + video_note
        )
        await safe_send(bot, settings.TELEGRAM_ANNOUNCEMENT_CHANNEL_ID, channel_msg)

    if offline_lines:
        admin_msg = (
            f"📞 OFFLINE PAYOUT NEEDED — {room.title} ({room.round_code})\n"
            + "\n".join(offline_lines)
        )
        for admin_id in settings.ADMIN_IDS:
            await safe_send(bot, admin_id, admin_msg)


async def notify_room_timer_closed(
    bot: Optional[Bot],
    settings: Settings,
    room_summary: dict[str, Any],
) -> None:
    """Notify admins when a timed room reaches 00:00 and auto-closes for draw."""
    if bot is None or not settings.ADMIN_IDS:
        return
    msg = (
        f"⏰ Selection Timer Ended — {room_summary['title']} ({room_summary['round_code']})\n"
        f"Status: CLOSED ({room_summary['tickets_sold']}/{room_summary['capacity']} sold).\n"
        "Open Admin in the Mini App to publish winning numbers or Re-open selection."
    )
    for admin_id in settings.ADMIN_IDS:
        await safe_send(bot, admin_id, msg)
