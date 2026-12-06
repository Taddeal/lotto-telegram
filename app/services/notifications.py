"""Post-commit Telegram notifications for confirmations, draws, and SMS escalations."""

from __future__ import annotations

import logging
from typing import Optional

from sqlalchemy.orm import Session, sessionmaker
from telegram import Bot

from app.config import Settings
from app.services.draw import DrawResult, mark_draw_announcement_sent
from app.services.exceptions import format_minor_amount
from app.services.orders import OrderConfirmationOutcome

logger = logging.getLogger(__name__)


async def _safe_send(bot: Optional[Bot], chat_id: int | str, text: str) -> bool:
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


async def notify_draw_result(
    bot: Optional[Bot],
    session_factory: sessionmaker[Session],
    settings: Settings,
    draw_result: DrawResult,
) -> None:
    """Announce draw result to channel (privacy-safe), winner, and admins (payout details)."""
    if bot is None:
        return

    lottery = draw_result.lottery
    draw = draw_result.draw
    winner = draw_result.winner_user
    prize_text = lottery.prize_description or format_minor_amount(
        lottery.prize_amount_minor, lottery.currency
    )

    if settings.TELEGRAM_ANNOUNCEMENT_CHANNEL_ID:
        channel_msg = (
            f"🎉 LOTTERY DRAW COMPLETED!\n\n"
            f"Lottery: {lottery.title} (#{lottery.id})\n"
            f"🏆 Prize: {prize_text}\n"
            f"🎟️ Winning Ticket: #{draw.winning_ticket_number}\n"
            f"👤 Winner: {draw_result.winner_public_display}\n"
            f"📊 Eligible Tickets: {draw.eligible_ticket_count}\n"
            f"🔐 SHA-256 Proof: {draw.entries_sha256[:16]}..."
        )
        if await _safe_send(bot, settings.TELEGRAM_ANNOUNCEMENT_CHANNEL_ID, channel_msg):
            mark_draw_announcement_sent(session_factory, draw.id)

    winner_msg = (
        f"🎊 CONGRATULATIONS! You WON '{lottery.title}'!\n\n"
        f"🎟️ Winning Ticket: #{draw.winning_ticket_number}\n"
        f"🏆 Prize: {prize_text}\n"
        f"An admin will contact you shortly regarding your prize payout."
    )
    await _safe_send(bot, winner.telegram_user_id, winner_msg)

    username_label = f"@{winner.username}" if winner.username else "(no username)"
    full_name = " ".join(
        part for part in (winner.first_name, winner.last_name) if part
    ).strip() or "N/A"
    admin_msg = (
        f"🏆 WINNER PAYOUT ALERT — {lottery.title} (#{lottery.id})\n"
        f"Winning Ticket: #{draw.winning_ticket_number}\n"
        f"Prize: {prize_text}\n"
        f"Winner Name: {full_name}\n"
        f"Username: {username_label}\n"
        f"Telegram ID: {winner.telegram_user_id}\n"
        f"Verified Phone: {winner.phone_number or 'not set'}\n"
        f"Public Alias: {draw_result.winner_public_display}\n"
        f"Proof SHA-256: {draw.entries_sha256}"
    )
    for admin_id in settings.ADMIN_IDS:
        await _safe_send(bot, admin_id, admin_msg)


async def notify_order_confirmed(
    bot: Optional[Bot],
    session_factory: sessionmaker[Session],
    settings: Settings,
    outcome: OrderConfirmationOutcome,
) -> None:
    """Notify buyer (and admins/channel if draw triggered) after DB commit."""
    if bot is None:
        return

    numbers_str = ", ".join(f"#{t.ticket_number}" for t in outcome.tickets)
    reclaim_note = (
        "\n(Your hold had just expired, and all your numbers were still free so your order was reclaimed automatically!)"
        if outcome.reclaimed_from_expired
        else ""
    )
    buyer_msg = (
        f"✅ Order {outcome.order.order_code} CONFIRMED!\n\n"
        f"Lottery: {outcome.lottery.title}\n"
        f"🎟️ Your Ticket(s): {numbers_str}\n"
        f"💰 Amount: {format_minor_amount(outcome.order.total_amount_minor, outcome.order.currency)}"
        f"{reclaim_note}\n\n"
        f"Good luck! Check /mytickets anytime."
    )
    await _safe_send(bot, outcome.user.telegram_user_id, buyer_msg)

    if outcome.draw_result is not None:
        await notify_draw_result(bot, session_factory, settings, outcome.draw_result)


async def notify_sms_escalation(
    bot: Optional[Bot],
    settings: Settings,
    *,
    outcome: str,
    tx_number: Optional[str],
    amount_minor: Optional[int],
    currency: str,
    payer_masked_phone: Optional[str],
    conflict_order_code: Optional[str] = None,
    conflict_user_telegram_id: Optional[int] = None,
    reason: Optional[str] = None,
) -> None:
    """Alert admins (and affected buyer on late conflict) when an SMS needs manual attention."""
    if bot is None:
        return

    amt_text = (
        format_minor_amount(amount_minor, currency)
        if amount_minor is not None
        else "unknown"
    )

    if outcome in ("ambiguous", "late_conflict_needs_review", "ignored_amount_mismatch", "unmatched"):
        admin_text = (
            f"⚠️ Telebirr SMS Needs Attention ({outcome})\n"
            f"Tx ID: {tx_number}\n"
            f"Amount: {amt_text}\n"
            f"Payer Mask: {payer_masked_phone or 'N/A'}\n"
            f"Order: {conflict_order_code or 'None'}\n"
            f"Details: {reason or 'Review via /admin_sms or /admin_payments'}"
        )
        for admin_id in settings.ADMIN_IDS:
            await _safe_send(bot, admin_id, admin_text)

    if (
        outcome == "late_conflict_needs_review"
        and conflict_user_telegram_id is not None
    ):
        buyer_text = (
            f"⚠️ Payment Received After Hold Expiry\n\n"
            f"We received {amt_text} (Tx ID: {tx_number}) for order {conflict_order_code}, "
            f"but your 10-minute hold expired and the numbers were no longer available.\n"
            f"An admin has been alerted to assist you."
        )
        await _safe_send(bot, conflict_user_telegram_id, buyer_text)
