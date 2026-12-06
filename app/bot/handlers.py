"""Telegram bot handlers for onboarding, number selection, orders, Tx ID claims, screenshots, and admin tools."""

from __future__ import annotations

import logging
import re
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker
from telegram import Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from app.bot.keyboards import (
    admin_order_review_keyboard,
    build_lottery_grid_keyboard,
    main_menu_keyboard,
    order_actions_keyboard,
    phone_share_keyboard,
)
from app.config import Settings
from app.database.connection import write_transaction
from app.database.models import Lottery, LotteryOrder, SmsTransaction, Ticket, User, ensure_utc, utcnow
from app.services.draw import execute_draw_locked
from app.services.exceptions import (
    DomainError,
    format_minor_amount,
    parse_major_to_minor,
)
from app.services.lottery import (
    close_lottery,
    create_lottery,
    get_active_lottery,
    get_lottery_board,
    lock_lottery,
    open_lottery,
    require_admin,
)
from app.services.notifications import notify_draw_result, notify_order_confirmed
from app.services.orders import (
    OrderConfirmationOutcome,
    approve_order_manually,
    cancel_order,
    claim_order_tx_ref,
    create_order,
    expire_stale_orders,
    reject_order_manually,
    submit_order_screenshot,
)
from app.services.registration import (
    mask_phone_for_display,
    register_or_update_user,
    update_user_phone,
)

logger = logging.getLogger(__name__)

_TX_HEURISTIC_RE = re.compile(r"^(?=.*[A-Za-z])(?=.*\d)[A-Za-z0-9]{6,24}$")


def _get_deps(context: ContextTypes.DEFAULT_TYPE) -> tuple[sessionmaker[Session], Settings]:
    bot_data = context.application.bot_data
    return bot_data["session_factory"], bot_data["settings"]


def _get_carts(context: ContextTypes.DEFAULT_TYPE) -> dict[int, set[int]]:
    carts = context.user_data.setdefault("carts", {})
    return carts


def _format_board_text(board: dict) -> str:
    price_text = (
        "FREE"
        if board["ticket_price_minor"] == 0
        else format_minor_amount(board["ticket_price_minor"], board["currency"])
    )
    prize_text = board["prize_description"] or format_minor_amount(
        board["prize_amount_minor"], board["currency"]
    )
    max_per_user = board["max_tickets_per_user"] or "Unlimited"
    lines = [
        f"🎰 {board['title']} (#{board['id']})",
        f"Status: {board['status'].upper()} | Slots: {board['tickets_assigned']}/{board['capacity']} (Open: {board['available_count']})",
        f"🎫 Ticket Price: {price_text}",
        f"🏆 Winning Prize: {prize_text}",
        f"👤 Max per user: {max_per_user}",
        "",
        "🟢 Available   🟡 Reserved   🔴 Taken",
    ]
    if board["draw"]:
        draw = board["draw"]
        lines.extend(
            [
                "",
                f"🎉 Winner: {draw['winner_display']} (Ticket #{draw['winning_ticket_number']})",
                f"🔐 Proof: {draw['entries_sha256'][:16]}...",
            ]
        )
    return "\n".join(lines)


def _format_order_card(order: LotteryOrder, lottery: Lottery, settings: Settings) -> str:
    nums = ", ".join(f"#{n}" for n in order.selected_numbers)
    total_text = format_minor_amount(order.total_amount_minor, order.currency)
    return (
        f"🧾 Order {order.order_code} Placed!\n\n"
        f"Lottery: {lottery.title}\n"
        f"Selected Number(s): {nums} ({order.ticket_count} ticket(s))\n"
        f"💰 Exact Amount to Pay: {total_text}\n\n"
        f"📲 Pay via Telebirr to:\n"
        f"• Number: {settings.TELEBIRR_MERCHANT_PHONE}\n"
        f"• Name: {settings.TELEBIRR_MERCHANT_NAME}\n\n"
        f"⏱️ Hold expires in {settings.ORDER_EXPIRY_MINUTES} minutes.\n"
        f"• Pay exact amount ({total_text}) from your registered phone for instant auto-approval.\n"
        f"• Paid from another phone or want to speed up verification? Tap '🧾 Enter Tx ID' or '📸 Upload Screenshot'."
    )


async def _ensure_user_and_phone(
    update: Update, context: ContextTypes.DEFAULT_TYPE, *, require_phone: bool = True
) -> Optional[User]:
    tg_user = update.effective_user
    if tg_user is None:
        return None
    session_factory, _ = _get_deps(context)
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

    if require_phone and not user.phone_number:
        msg = (
            "📱 Phone verification is required before picking numbers or placing orders "
            "so we can automatically verify your Telebirr payments.\n\n"
            "Tap the button below to share your verified Telegram phone number:"
        )
        if update.callback_query:
            await update.callback_query.answer(
                "Please share your phone number first.", show_alert=True
            )
            await update.effective_chat.send_message(msg, reply_markup=phone_share_keyboard())
        elif update.effective_message:
            await update.effective_message.reply_text(
                msg, reply_markup=phone_share_keyboard()
            )
        return None
    return user


async def _send_active_board(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    *,
    lottery_id: Optional[int] = None,
    page: int = 1,
    multi_mode: bool = False,
    edit_message: bool = False,
) -> None:
    session_factory, settings = _get_deps(context)
    with session_factory() as session:
        if lottery_id is not None:
            board = get_lottery_board(session, lottery_id, settings)
        else:
            active = get_active_lottery(session)
            if active is None:
                text = "No lotteries are available right now. Check back soon!"
                if update.callback_query and edit_message:
                    await update.callback_query.edit_message_text(text)
                elif update.effective_message:
                    await update.effective_message.reply_text(
                        text, reply_markup=main_menu_keyboard()
                    )
                return
            board = get_lottery_board(session, active.id, settings)

    selected = _get_carts(context).get(board["id"], set()) if multi_mode else set()
    text = _format_board_text(board)
    markup = (
        build_lottery_grid_keyboard(
            lottery_id=board["id"],
            capacity=board["capacity"],
            taken_numbers=set(board["taken_numbers"]),
            reserved_numbers=set(board["reserved_numbers"]),
            page=page,
            multi_mode=multi_mode,
            selected_numbers=selected,
        )
        if board["status"] == "open"
        else None
    )

    if update.callback_query and edit_message:
        await update.callback_query.edit_message_text(text=text, reply_markup=markup)
    elif update.effective_message:
        await update.effective_message.reply_text(text=text, reply_markup=markup)
    elif update.effective_chat:
        await context.bot.send_message(
            chat_id=update.effective_chat.id, text=text, reply_markup=markup
        )


async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /start: register user, request phone if missing, or show active lottery."""
    tg_user = update.effective_user
    if tg_user is None or update.effective_message is None:
        return
    user = await _ensure_user_and_phone(update, context, require_phone=False)
    assert user is not None

    if not user.phone_number:
        await update.effective_message.reply_text(
            f"👋 Welcome, {tg_user.first_name or 'Player'}!\n\n"
            "Before selecting numbers or placing orders, please share your verified phone number "
            "using the button below so we can match your Telebirr payments automatically.",
            reply_markup=phone_share_keyboard(),
        )
        return

    await update.effective_message.reply_text(
        f"👋 Welcome back, {tg_user.first_name or 'Player'}!\n"
        f"Verified phone: {mask_phone_for_display(user.phone_number)}",
        reply_markup=main_menu_keyboard(),
    )
    await _send_active_board(update, context)


async def register_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /register and Register menu button."""
    await start_command(update, context)


async def phone_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /phone: prompt user to share or update verified phone contact."""
    if update.effective_message is None:
        return
    await _ensure_user_and_phone(update, context, require_phone=False)
    await update.effective_message.reply_text(
        "📱 Tap the button below to share your verified Telegram phone number:",
        reply_markup=phone_share_keyboard(),
    )


async def contact_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle Telegram contact share, verify ownership, save phone, and open board."""
    message = update.effective_message
    tg_user = update.effective_user
    if message is None or tg_user is None or message.contact is None:
        return
    session_factory, _ = _get_deps(context)
    contact = message.contact
    try:
        user = update_user_phone(
            session_factory,
            actor_telegram_id=tg_user.id,
            contact_user_id=contact.user_id,
            raw_phone=contact.phone_number,
            username=tg_user.username,
            first_name=tg_user.first_name,
            last_name=tg_user.last_name,
        )
    except DomainError as exc:
        await message.reply_text(f"❌ {exc}", reply_markup=phone_share_keyboard())
        return

    await message.reply_text(
        f"✅ Phone verified: {mask_phone_for_display(user.phone_number)}\n"
        "You can now pick numbers and place orders!",
        reply_markup=main_menu_keyboard(),
    )
    await _send_active_board(update, context)


async def profile_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /profile: show user registration & phone verification status."""
    if update.effective_message is None:
        return
    user = await _ensure_user_and_phone(update, context, require_phone=False)
    if user is None:
        return
    uname = f"@{user.username}" if user.username else "(none)"
    phone_txt = mask_phone_for_display(user.phone_number)
    await update.effective_message.reply_text(
        f"👤 Your Profile\n"
        f"Telegram ID: {user.telegram_user_id}\n"
        f"Username: {uname}\n"
        f"Verified Phone: {phone_txt}",
        reply_markup=main_menu_keyboard(),
    )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /help and Help menu button."""
    if update.effective_message is None:
        return
    await update.effective_message.reply_text(
        "ℹ️ How to Play:\n"
        "1. Share your verified phone number (/phone).\n"
        "2. Tap 'Pick Numbers' (or /pick) and select one or multiple 🟢 numbers.\n"
        "3. Pay the exact Telebirr amount shown on your Order Card.\n"
        "4. Auto-confirmation runs when our Telebirr SMS arrives—or tap 'Enter Tx ID' / 'Upload Screenshot'.\n\n"
        "Commands: /start, /phone, /lottery, /pick, /mytickets, /profile, /cancel",
        reply_markup=main_menu_keyboard(),
    )


async def lottery_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /lottery, /pick, View Lottery, and Pick Numbers."""
    user = await _ensure_user_and_phone(update, context, require_phone=True)
    if user is None:
        return
    await _send_active_board(update, context)


async def mytickets_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /mytickets and My Tickets menu button."""
    if update.effective_message is None:
        return
    user = await _ensure_user_and_phone(update, context, require_phone=False)
    if user is None:
        return
    session_factory, _ = _get_deps(context)
    now = utcnow()
    with session_factory() as session:
        tickets = session.scalars(
            select(Ticket)
            .where(Ticket.user_id == user.id, Ticket.status == "active")
            .order_by(Ticket.lottery_id.desc(), Ticket.ticket_number.asc())
        ).all()
        pending_orders = session.scalars(
            select(LotteryOrder)
            .where(
                LotteryOrder.user_id == user.id,
                LotteryOrder.status.in_(("pending", "pending_admin_review")),
            )
            .order_by(LotteryOrder.id.desc())
        ).all()
        lotteries_by_id = {
            lot.id: lot
            for lot in session.scalars(select(Lottery)).all()
        }

    lines: list[str] = ["🎟️ Your Confirmed Tickets:"]
    if not tickets:
        lines.append("• None yet.")
    else:
        for t in tickets:
            lot = lotteries_by_id.get(t.lottery_id)
            title = lot.title if lot else f"Lottery #{t.lottery_id}"
            lines.append(f"• {title}: Ticket #{t.ticket_number}")

    active_holds = [
        o
        for o in pending_orders
        if (exp := ensure_utc(o.expires_at)) is not None and exp > now
    ]
    if active_holds:
        lines.append("\n⏳ Active Pending Orders:")
        for o in active_holds:
            lot = lotteries_by_id.get(o.lottery_id)
            title = lot.title if lot else f"Lottery #{o.lottery_id}"
            nums = ", ".join(f"#{n}" for n in o.selected_numbers)
            amt = format_minor_amount(o.total_amount_minor, o.currency)
            lines.append(f"• {o.order_code} ({title}): {nums} | {amt} [{o.status}]")

    await update.effective_message.reply_text(
        "\n".join(lines), reply_markup=main_menu_keyboard()
    )


async def cancel_input_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Clear any awaiting Tx ID or screenshot input prompt."""
    context.user_data.pop("awaiting_tx_order_id", None)
    context.user_data.pop("awaiting_screenshot_order_id", None)
    if update.effective_message:
        await update.effective_message.reply_text(
            "Cancelled current input.", reply_markup=main_menu_keyboard()
        )


async def _place_and_respond_order(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    *,
    user: User,
    lottery_id: int,
    numbers: list[int],
) -> None:
    session_factory, settings = _get_deps(context)
    outcome: Optional[OrderConfirmationOutcome] = None
    with session_factory() as session:
        with write_transaction(session):
            order, outcome = create_order(
                session,
                settings=settings,
                lottery_id=lottery_id,
                user_id=user.id,
                numbers=numbers,
            )
            lottery = session.scalar(select(Lottery).where(Lottery.id == lottery_id))
            assert lottery is not None
            session.expunge(order)
            session.expunge(lottery)

    if outcome is not None:
        await notify_order_confirmed(context.bot, session_factory, settings, outcome)
        return

    card_text = _format_order_card(order, lottery, settings)
    await update.effective_chat.send_message(
        text=card_text, reply_markup=order_actions_keyboard(order.id)
    )


async def _handle_tx_claim_text(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    *,
    user: User,
    order_id: int,
    raw_tx: str,
) -> None:
    session_factory, settings = _get_deps(context)
    outcome: Optional[OrderConfirmationOutcome] = None
    try:
        with session_factory() as session:
            with write_transaction(session):
                order, outcome = claim_order_tx_ref(
                    session,
                    settings=settings,
                    order_id=order_id,
                    user_id=user.id,
                    raw_tx_ref=raw_tx,
                )
                session.expunge(order)
    except DomainError as exc:
        await update.effective_message.reply_text(f"❌ {exc}")
        return

    context.user_data.pop("awaiting_tx_order_id", None)
    if outcome is not None:
        await notify_order_confirmed(context.bot, session_factory, settings, outcome)
        return

    await update.effective_message.reply_text(
        f"✅ Saved Transaction ID `{order.claimed_tx_ref}` for order {order.order_code}.\n"
        f"Your tickets will auto-confirm as soon as our Telebirr SMS arrives!",
        reply_markup=order_actions_keyboard(order.id),
    )


async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle all inline keyboard callbacks for grid picking, multi-select, orders, and admin review."""
    query = update.callback_query
    if query is None or query.data is None or update.effective_user is None:
        return
    data = query.data
    if data == "noop":
        await query.answer()
        return

    parts = data.split(":")
    action = parts[0]
    session_factory, settings = _get_deps(context)

    if action in ("pay_approve", "pay_reject"):
        order_id = int(parts[1])
        try:
            require_admin(
                session_factory,
                update.effective_user.id,
                settings,
                action=f"callback_{action}",
            )
        except DomainError as exc:
            await query.answer(str(exc), show_alert=True)
            return

        await query.answer()
        if action == "pay_approve":
            try:
                with session_factory() as session:
                    with write_transaction(session):
                        outcome = approve_order_manually(
                            session,
                            settings=settings,
                            order_id=order_id,
                            admin_telegram_id=update.effective_user.id,
                        )
                await notify_order_confirmed(
                    context.bot, session_factory, settings, outcome
                )
                await query.edit_message_text(
                    f"✅ Order {outcome.order.order_code} manually APPROVED by admin."
                )
            except DomainError as exc:
                await query.message.reply_text(f"❌ Cannot approve order #{order_id}: {exc}")
            return

        try:
            with session_factory() as session:
                with write_transaction(session):
                    order = reject_order_manually(
                        session,
                        order_id=order_id,
                        admin_telegram_id=update.effective_user.id,
                        review_note="Rejected by admin",
                    )
                    buyer = session.scalar(select(User).where(User.id == order.user_id))
            if buyer is not None:
                await context.bot.send_message(
                    chat_id=buyer.telegram_user_id,
                    text=f"❌ Order {order.order_code} was rejected by an admin. Your numbers have been released.",
                )
            await query.edit_message_text(
                f"❌ Order {order.order_code} REJECTED by admin."
            )
        except DomainError as exc:
            await query.message.reply_text(f"❌ Cannot reject order #{order_id}: {exc}")
        return

    user = await _ensure_user_and_phone(update, context, require_phone=True)
    if user is None:
        return

    if action == "taken":
        num = int(parts[2])
        await query.answer(f"Ticket #{num} is already sold.", show_alert=True)
        return

    if action == "reserved":
        num = int(parts[2])
        await query.answer(
            f"Ticket #{num} is temporarily reserved by another buyer.", show_alert=True
        )
        return

    if action in ("status", "page"):
        lottery_id, page = int(parts[1]), int(parts[2])
        await query.answer()
        await _send_active_board(
            update, context, lottery_id=lottery_id, page=page, multi_mode=False, edit_message=True
        )
        return

    if action in ("multi", "multipage"):
        lottery_id, page = int(parts[1]), int(parts[2])
        await query.answer()
        await _send_active_board(
            update, context, lottery_id=lottery_id, page=page, multi_mode=True, edit_message=True
        )
        return

    if action == "toggle":
        lottery_id, num, page = int(parts[1]), int(parts[2]), int(parts[3])
        carts = _get_carts(context)
        cart = carts.setdefault(lottery_id, set())
        if num in cart:
            cart.remove(num)
        else:
            cart.add(num)
        await query.answer(f"Selected: {len(cart)}")
        await _send_active_board(
            update, context, lottery_id=lottery_id, page=page, multi_mode=True, edit_message=True
        )
        return

    if action == "clear_cart":
        lottery_id, page = int(parts[1]), int(parts[2])
        _get_carts(context)[lottery_id] = set()
        await query.answer("Selection cleared.")
        await _send_active_board(
            update, context, lottery_id=lottery_id, page=page, multi_mode=True, edit_message=True
        )
        return

    if action == "pick":
        lottery_id, num, page = int(parts[1]), int(parts[2]), int(parts[3])
        await query.answer()
        try:
            await _place_and_respond_order(
                update, context, user=user, lottery_id=lottery_id, numbers=[num]
            )
        except DomainError as exc:
            await query.message.reply_text(f"❌ {exc}")
        await _send_active_board(
            update, context, lottery_id=lottery_id, page=page, multi_mode=False, edit_message=True
        )
        return

    if action == "create_order":
        lottery_id, page = int(parts[1]), int(parts[2])
        carts = _get_carts(context)
        selected = sorted(carts.get(lottery_id, set()))
        if not selected:
            await query.answer("Tap green numbers first to select them.", show_alert=True)
            return
        await query.answer()
        try:
            await _place_and_respond_order(
                update, context, user=user, lottery_id=lottery_id, numbers=selected
            )
            carts[lottery_id] = set()
        except DomainError as exc:
            await query.message.reply_text(f"❌ {exc}")
        await _send_active_board(
            update, context, lottery_id=lottery_id, page=page, multi_mode=False, edit_message=True
        )
        return

    if action == "enter_tx":
        order_id = int(parts[1])
        context.user_data["awaiting_tx_order_id"] = order_id
        context.user_data.pop("awaiting_screenshot_order_id", None)
        await query.answer()
        await query.message.reply_text(
            "🧾 Reply with your Telebirr Transaction ID (e.g. DL241J0ZDQ).\n"
            "Send /cancel to cancel."
        )
        return

    if action == "upload_proof":
        order_id = int(parts[1])
        context.user_data["awaiting_screenshot_order_id"] = order_id
        context.user_data.pop("awaiting_tx_order_id", None)
        await query.answer()
        await query.message.reply_text(
            "📸 Send your Telebirr payment screenshot (photo or image file).\n"
            "Send /cancel to cancel."
        )
        return

    if action == "cancel_order":
        order_id = int(parts[1])
        await query.answer()
        try:
            with session_factory() as session:
                with write_transaction(session):
                    order = cancel_order(session, order_id=order_id, user_id=user.id)
            await query.edit_message_text(
                f"❌ Order {order.order_code} cancelled. Numbers released."
            )
        except DomainError as exc:
            await query.message.reply_text(f"❌ {exc}")
        return

    await query.answer()


async def text_message_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle reply keyboard buttons and awaited Telebirr Tx ID text."""
    message = update.effective_message
    if message is None or not message.text:
        return
    text = message.text.strip()

    menu_routes = {
        "Register": register_command,
        "View Lottery": lottery_command,
        "Pick Numbers": lottery_command,
        "My Tickets": mytickets_command,
        "Help": help_command,
    }
    handler = menu_routes.get(text)
    if handler is not None:
        await handler(update, context)
        return

    user = await _ensure_user_and_phone(update, context, require_phone=False)
    if user is None:
        return

    awaiting_order_id = context.user_data.get("awaiting_tx_order_id")
    if awaiting_order_id is not None:
        await _handle_tx_claim_text(
            update, context, user=user, order_id=int(awaiting_order_id), raw_tx=text
        )
        return

    # Fallback if context.user_data cleared on restart: recognize Telebirr Tx ID when user has 1 pending order.
    if _TX_HEURISTIC_RE.match(text):
        session_factory, _ = _get_deps(context)
        now = utcnow()
        with session_factory() as session:
            pending = session.scalars(
                select(LotteryOrder).where(
                    LotteryOrder.user_id == user.id,
                    LotteryOrder.status.in_(("pending", "pending_admin_review")),
                )
            ).all()
            unexpired = [
                o
                for o in pending
                if (exp := ensure_utc(o.expires_at)) is not None and exp > now
            ]
        if len(unexpired) == 1:
            await _handle_tx_claim_text(
                update, context, user=user, order_id=unexpired[0].id, raw_tx=text
            )
            return

    await message.reply_text(
        "Use the menu buttons or /help for available commands.",
        reply_markup=main_menu_keyboard(),
    )


async def proof_upload_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle uploaded payment screenshots (photo or document) and forward to admins."""
    message = update.effective_message
    if message is None or update.effective_user is None:
        return

    user = await _ensure_user_and_phone(update, context, require_phone=True)
    if user is None:
        return

    if message.photo:
        file_id = message.photo[-1].file_id
        file_type = "photo"
    elif message.document:
        file_id = message.document.file_id
        file_type = "document"
    else:
        return

    session_factory, settings = _get_deps(context)
    target_order_id = context.user_data.get("awaiting_screenshot_order_id")

    if target_order_id is None:
        now = utcnow()
        with session_factory() as session:
            pending = session.scalars(
                select(LotteryOrder)
                .where(
                    LotteryOrder.user_id == user.id,
                    LotteryOrder.status.in_(("pending", "pending_admin_review")),
                )
                .order_by(LotteryOrder.id.desc())
            ).all()
            unexpired = [
                o
                for o in pending
                if (exp := ensure_utc(o.expires_at)) is not None and exp > now
            ]
        if len(unexpired) == 1:
            target_order_id = unexpired[0].id
        elif len(unexpired) > 1:
            await message.reply_text(
                "You have multiple pending orders. Tap '📸 Upload Screenshot' on the specific order card first."
            )
            return
        else:
            await message.reply_text(
                "You don't have an active pending order. Pick numbers first with /pick."
            )
            return

    try:
        with session_factory() as session:
            with write_transaction(session):
                order = submit_order_screenshot(
                    session,
                    settings=settings,
                    order_id=int(target_order_id),
                    user_id=user.id,
                    file_id=file_id,
                    file_type=file_type,
                    caption=message.caption,
                )
                lottery = session.scalar(
                    select(Lottery).where(Lottery.id == order.lottery_id)
                )
                assert lottery is not None
                session.expunge(order)
                session.expunge(lottery)
    except DomainError as exc:
        await message.reply_text(f"❌ {exc}")
        return

    context.user_data.pop("awaiting_screenshot_order_id", None)
    await message.reply_text(
        f"📸 Screenshot submitted for order {order.order_code}!\n"
        f"Your numbers are held while an admin reviews your payment."
    )

    nums = ", ".join(f"#{n}" for n in order.selected_numbers)
    admin_caption = (
        f"🕵️ Manual Payment Review Needed\n"
        f"Order: {order.order_code} (ID: {order.id})\n"
        f"Lottery: {lottery.title}\n"
        f"Numbers: {nums}\n"
        f"Amount: {format_minor_amount(order.total_amount_minor, order.currency)}\n"
        f"User: @{user.username or 'none'} (ID {user.telegram_user_id})\n"
        f"Phone: {user.phone_number or 'not set'}\n"
        f"Claimed Tx ID: {order.claimed_tx_ref or 'none'}"
    )
    markup = admin_order_review_keyboard(order.id)
    for admin_id in settings.ADMIN_IDS:
        try:
            if file_type == "photo":
                await context.bot.send_photo(
                    chat_id=admin_id,
                    photo=file_id,
                    caption=admin_caption,
                    reply_markup=markup,
                )
            else:
                await context.bot.send_document(
                    chat_id=admin_id,
                    document=file_id,
                    caption=admin_caption,
                    reply_markup=markup,
                )
        except Exception as exc:
            logger.warning(
                "Failed forwarding screenshot to admin",
                extra={"context": {"admin_id": admin_id, "error": str(exc)}},
            )


async def _require_admin_cmd(
    update: Update, context: ContextTypes.DEFAULT_TYPE, action: str
) -> bool:
    if update.effective_user is None or update.effective_message is None:
        return False
    session_factory, settings = _get_deps(context)
    try:
        require_admin(
            session_factory, update.effective_user.id, settings, action=action
        )
        return True
    except DomainError as exc:
        await update.effective_message.reply_text(f"⛔ {exc}")
        return False


async def admin_help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_admin_cmd(update, context, "admin_help"):
        return
    await update.effective_message.reply_text(
        "🛠️ Admin Commands:\n"
        "/admin_list — List lotteries\n"
        "/admin_create <capacity> | <ticket_price_etb> | <winning_prize_etb> | <title> [| <prize_desc>] [| <max_per_user|unlimited>] [| auto|manual]\n"
        "Example: /admin_create 25 | 50 | 1000 | Weekend Jackpot | ETB 1,000 Cash | 2 | auto\n"
        "/admin_open <id>\n"
        "/admin_close <id>\n"
        "/admin_draw <id>\n"
        "/admin_inspect <id>\n"
        "/admin_payments — Pending manual reviews\n"
        "/admin_sms — Recent Telebirr SMS events\n"
        "/admin_approve <order_id>\n"
        "/admin_reject <order_id> [reason]"
    )


async def admin_create_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_admin_cmd(update, context, "admin_create"):
        return
    raw_args = " ".join(context.args) if context.args else ""
    parts = [p.strip() for p in raw_args.split("|")]
    if len(parts) < 4:
        await update.effective_message.reply_text(
            "Usage:\n"
            "/admin_create <capacity> | <ticket_price_etb> | <winning_prize_etb> | <title> [| <prize_desc>] [| <max_per_user|unlimited>] [| auto|manual]\n"
            "Example:\n"
            "/admin_create 25 | 50 | 1000 | Weekend Jackpot"
        )
        return

    try:
        capacity = int(parts[0])
        ticket_price_minor = parse_major_to_minor(parts[1])
        prize_amount_minor = parse_major_to_minor(parts[2])
        title = parts[3]
        prize_desc = parts[4] if len(parts) >= 5 and parts[4] else ""
        max_per_user: Optional[int] = 1
        if len(parts) >= 6 and parts[5]:
            raw_max = parts[5].lower()
            max_per_user = None if raw_max in ("none", "unlimited", "0") else int(raw_max)
        auto_draw = True
        if len(parts) >= 7 and parts[6]:
            mode_str = parts[6].lower()
            if mode_str not in ("auto", "manual"):
                raise ValueError("Draw mode must be 'auto' or 'manual'")
            auto_draw = mode_str == "auto"
    except (ValueError, DomainError) as exc:
        await update.effective_message.reply_text(f"❌ Invalid arguments: {exc}")
        return

    session_factory, _ = _get_deps(context)
    try:
        with session_factory() as session:
            with write_transaction(session):
                lottery = create_lottery(
                    session,
                    title=title,
                    prize_description=prize_desc,
                    prize_amount_minor=prize_amount_minor,
                    ticket_price_minor=ticket_price_minor,
                    capacity=capacity,
                    max_tickets_per_user=max_per_user,
                    auto_draw_on_full=auto_draw,
                    created_by_telegram_id=update.effective_user.id,
                    open_immediately=False,
                )
    except DomainError as exc:
        await update.effective_message.reply_text(f"❌ {exc}")
        return

    await update.effective_message.reply_text(
        f"✅ Created Lottery #{lottery.id} ({lottery.title}) in DRAFT status.\n"
        f"Ticket Price: {format_minor_amount(lottery.ticket_price_minor, lottery.currency)}\n"
        f"Winning Prize: {lottery.prize_description}\n"
        f"Capacity: {lottery.capacity} | Auto-draw: {lottery.auto_draw_on_full}\n\n"
        f"Run /admin_open {lottery.id} to open it for buyers."
    )


async def admin_list_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_admin_cmd(update, context, "admin_list"):
        return
    session_factory, _ = _get_deps(context)
    with session_factory() as session:
        lotteries = session.scalars(
            select(Lottery).order_by(Lottery.id.desc()).limit(15)
        ).all()
    if not lotteries:
        await update.effective_message.reply_text("No lotteries found.")
        return
    lines = ["📋 Lotteries:"]
    for lot in lotteries:
        price = format_minor_amount(lot.ticket_price_minor, lot.currency)
        prize = lot.prize_description or format_minor_amount(
            lot.prize_amount_minor, lot.currency
        )
        lines.append(
            f"• #{lot.id} [{lot.status.upper()}] {lot.title} — {lot.tickets_assigned}/{lot.capacity} | Price: {price} | Prize: {prize}"
        )
    await update.effective_message.reply_text("\n".join(lines))


def _parse_int_id(raw: str) -> Optional[int]:
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


async def admin_open_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_admin_cmd(update, context, "admin_open"):
        return
    lottery_id = _parse_int_id(context.args[0]) if context.args else None
    if lottery_id is None:
        await update.effective_message.reply_text("Usage: /admin_open <lottery_id>")
        return
    session_factory, _ = _get_deps(context)
    try:
        with session_factory() as session:
            with write_transaction(session):
                lottery = open_lottery(
                    session,
                    lottery_id=lottery_id,
                    actor_telegram_id=update.effective_user.id,
                )
        await update.effective_message.reply_text(
            f"✅ Lottery #{lottery.id} ({lottery.title}) is now OPEN."
        )
    except DomainError as exc:
        await update.effective_message.reply_text(f"❌ {exc}")


async def admin_close_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_admin_cmd(update, context, "admin_close"):
        return
    lottery_id = _parse_int_id(context.args[0]) if context.args else None
    if lottery_id is None:
        await update.effective_message.reply_text("Usage: /admin_close <lottery_id>")
        return
    session_factory, _ = _get_deps(context)
    try:
        with session_factory() as session:
            with write_transaction(session):
                lottery = close_lottery(
                    session,
                    lottery_id=lottery_id,
                    actor_telegram_id=update.effective_user.id,
                )
        await update.effective_message.reply_text(
            f"🔒 Lottery #{lottery.id} ({lottery.title}) is now CLOSED."
        )
    except DomainError as exc:
        await update.effective_message.reply_text(f"❌ {exc}")


async def admin_draw_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_admin_cmd(update, context, "admin_draw"):
        return
    lottery_id = _parse_int_id(context.args[0]) if context.args else None
    if lottery_id is None:
        await update.effective_message.reply_text("Usage: /admin_draw <lottery_id>")
        return
    session_factory, settings = _get_deps(context)
    try:
        with session_factory() as session:
            with write_transaction(session):
                lottery = lock_lottery(session, lottery_id)
                draw_result = execute_draw_locked(
                    session,
                    lottery=lottery,
                    actor_telegram_id=update.effective_user.id,
                    actor_type="admin",
                    settings=settings,
                )
        await notify_draw_result(context.bot, session_factory, settings, draw_result)
        await update.effective_message.reply_text(
            f"🎉 Draw completed for Lottery #{lottery_id}! Winning Ticket: #{draw_result.draw.winning_ticket_number}"
        )
    except DomainError as exc:
        await update.effective_message.reply_text(f"❌ {exc}")


async def admin_inspect_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_admin_cmd(update, context, "admin_inspect"):
        return
    lottery_id = _parse_int_id(context.args[0]) if context.args else None
    if lottery_id is None:
        await update.effective_message.reply_text("Usage: /admin_inspect <lottery_id>")
        return
    session_factory, settings = _get_deps(context)
    try:
        with session_factory() as session:
            board = get_lottery_board(session, lottery_id, settings)
        await update.effective_message.reply_text(_format_board_text(board))
    except DomainError as exc:
        await update.effective_message.reply_text(f"❌ {exc}")


async def admin_payments_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_admin_cmd(update, context, "admin_payments"):
        return
    session_factory, _ = _get_deps(context)
    now = utcnow()
    with session_factory() as session:
        with write_transaction(session):
            expire_stale_orders(session, now=now)
        pending_orders = session.scalars(
            select(LotteryOrder)
            .where(LotteryOrder.status.in_(("pending_admin_review", "pending")))
            .order_by(LotteryOrder.id.desc())
            .limit(15)
        ).all()
        users_by_id = {
            u.id: u
            for u in session.scalars(select(User)).all()
        }

    if not pending_orders:
        await update.effective_message.reply_text("No pending orders for review.")
        return

    lines = ["💳 Active Pending / Review Orders:"]
    for o in pending_orders:
        u = users_by_id.get(o.user_id)
        phone = u.phone_number if u else "N/A"
        amt = format_minor_amount(o.total_amount_minor, o.currency)
        lines.append(
            f"• ID {o.id} ({o.order_code}) [{o.status}] | {amt} | Nums: {o.selected_numbers} | Phone: {phone} | Tx: {o.claimed_tx_ref or '-'}"
        )
    lines.append("\nUse /admin_approve <order_id> or /admin_reject <order_id> [reason].")
    await update.effective_message.reply_text("\n".join(lines))


async def admin_sms_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_admin_cmd(update, context, "admin_sms"):
        return
    session_factory, _ = _get_deps(context)
    with session_factory() as session:
        rows = session.scalars(
            select(SmsTransaction).order_by(SmsTransaction.id.desc()).limit(15)
        ).all()
    if not rows:
        await update.effective_message.reply_text("No Telebirr SMS transactions logged yet.")
        return
    lines = ["📩 Recent Telebirr SMS Transactions:"]
    for r in rows:
        amt = format_minor_amount(r.amount_minor, r.currency)
        lines.append(
            f"• Tx {r.tx_number} [{r.status}] | {amt} | From {r.payer_masked_phone} | OrderID: {r.matched_order_id or '-'}"
        )
    await update.effective_message.reply_text("\n".join(lines))


async def admin_approve_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_admin_cmd(update, context, "admin_approve"):
        return
    order_id = _parse_int_id(context.args[0]) if context.args else None
    if order_id is None:
        await update.effective_message.reply_text("Usage: /admin_approve <order_id>")
        return
    session_factory, settings = _get_deps(context)
    try:
        with session_factory() as session:
            with write_transaction(session):
                outcome = approve_order_manually(
                    session,
                    settings=settings,
                    order_id=order_id,
                    admin_telegram_id=update.effective_user.id,
                )
        await notify_order_confirmed(context.bot, session_factory, settings, outcome)
        await update.effective_message.reply_text(
            f"✅ Order {outcome.order.order_code} approved and tickets issued."
        )
    except DomainError as exc:
        await update.effective_message.reply_text(f"❌ {exc}")


async def admin_reject_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_admin_cmd(update, context, "admin_reject"):
        return
    order_id = _parse_int_id(context.args[0]) if context.args else None
    if order_id is None:
        await update.effective_message.reply_text(
            "Usage: /admin_reject <order_id> [reason]"
        )
        return
    reason = " ".join(context.args[1:]).strip() or "Rejected by admin"
    session_factory, _ = _get_deps(context)
    try:
        with session_factory() as session:
            with write_transaction(session):
                order = reject_order_manually(
                    session,
                    order_id=order_id,
                    admin_telegram_id=update.effective_user.id,
                    review_note=reason,
                )
                buyer = session.scalar(select(User).where(User.id == order.user_id))
        if buyer is not None:
            await context.bot.send_message(
                chat_id=buyer.telegram_user_id,
                text=f"❌ Order {order.order_code} was rejected ({reason}).",
            )
        await update.effective_message.reply_text(
            f"❌ Order {order.order_code} rejected."
        )
    except DomainError as exc:
        await update.effective_message.reply_text(f"❌ {exc}")


def register_bot_handlers(
    application: Application,
    *,
    session_factory: sessionmaker[Session],
    settings: Settings,
) -> None:
    """Attach dependencies and register all Telegram bot handlers."""
    application.bot_data["session_factory"] = session_factory
    application.bot_data["settings"] = settings

    application.add_handler(CommandHandler("start", start_command))
    application.add_handler(CommandHandler("register", register_command))
    application.add_handler(CommandHandler("phone", phone_command))
    application.add_handler(CommandHandler("profile", profile_command))
    application.add_handler(CommandHandler("help", help_command))
    application.add_handler(CommandHandler("lottery", lottery_command))
    application.add_handler(CommandHandler("pick", lottery_command))
    application.add_handler(CommandHandler("mytickets", mytickets_command))
    application.add_handler(CommandHandler("cancel", cancel_input_command))

    application.add_handler(CommandHandler("admin_help", admin_help_command))
    application.add_handler(CommandHandler("admin_create", admin_create_command))
    application.add_handler(CommandHandler("admin_list", admin_list_command))
    application.add_handler(CommandHandler("admin_open", admin_open_command))
    application.add_handler(CommandHandler("admin_close", admin_close_command))
    application.add_handler(CommandHandler("admin_draw", admin_draw_command))
    application.add_handler(CommandHandler("admin_inspect", admin_inspect_command))
    application.add_handler(CommandHandler("admin_payments", admin_payments_command))
    application.add_handler(CommandHandler("admin_sms", admin_sms_command))
    application.add_handler(CommandHandler("admin_approve", admin_approve_command))
    application.add_handler(CommandHandler("admin_reject", admin_reject_command))

    application.add_handler(CallbackQueryHandler(callback_handler))
    application.add_handler(MessageHandler(filters.CONTACT, contact_handler))
    application.add_handler(
        MessageHandler(filters.PHOTO | filters.Document.IMAGE, proof_upload_handler)
    )
    application.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND, text_message_handler)
    )
