"""Async Telegram bot handler tests covering phone gate, grids, Tx ID claim, screenshots, and admin commands."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.bot.handlers import (
    admin_create_command,
    admin_draw_command,
    admin_open_command,
    callback_handler,
    contact_handler,
    lottery_command,
    proof_upload_handler,
    start_command,
    text_message_handler,
)
from app.services.sms import process_incoming_sms


def _make_context(session_factory, settings, bot, *, args=None, user_data=None):
    ctx = SimpleNamespace()
    ctx.application = SimpleNamespace(
        bot_data={"session_factory": session_factory, "settings": settings}
    )
    ctx.bot = bot
    ctx.args = args or []
    ctx.user_data = {} if user_data is None else user_data
    return ctx


def _make_message(text=None, contact=None, photo=None, caption=None):
    msg = MagicMock()
    msg.text = text
    msg.contact = contact
    msg.photo = photo
    msg.document = None
    msg.caption = caption
    msg.reply_text = AsyncMock()
    return msg


def _make_update(user_id: int, *, username="player1", first_name="Player", message=None, callback_query=None):
    upd = SimpleNamespace()
    upd.effective_user = SimpleNamespace(
        id=user_id, username=username, first_name=first_name, last_name=None
    )
    upd.effective_chat = SimpleNamespace(id=user_id, send_message=AsyncMock())
    upd.effective_message = message or (callback_query.message if callback_query else None)
    upd.callback_query = callback_query
    return upd


@pytest.mark.asyncio
async def test_phone_gate_onboarding_and_no_free_ticket_button(
    session_factory, test_settings, create_test_lottery
):
    lot = create_test_lottery(capacity=5, ticket_price_minor=5000)
    bot = MagicMock()
    bot.send_message = AsyncMock()
    ctx = _make_context(session_factory, test_settings, bot)

    # /start without verified phone must ask for contact and NOT render number grid.
    msg_start = _make_message(text="/start")
    await start_command(_make_update(8001, message=msg_start), ctx)
    assert msg_start.reply_text.await_count == 1
    reply_kwargs = msg_start.reply_text.call_args.kwargs
    assert "Share My Phone Number" in str(reply_kwargs["reply_markup"].keyboard)

    # /pick before sharing phone is blocked and prompts for phone.
    msg_pick = _make_message(text="/pick")
    await lottery_command(_make_update(8001, message=msg_pick), ctx)
    assert "Phone verification is required" in msg_pick.reply_text.call_args.args[0]

    # Spoofed contact fails.
    spoof_msg = _make_message(
        contact=SimpleNamespace(user_id=9999, phone_number="0912344462")
    )
    await contact_handler(_make_update(8001, message=spoof_msg), ctx)
    assert "own Telegram contact" in spoof_msg.reply_text.call_args.args[0]

    # Own contact verifies phone, shows menu (with Pick Numbers, no free ticket), and opens grid.
    own_msg = _make_message(
        contact=SimpleNamespace(user_id=8001, phone_number="0912344462")
    )
    await contact_handler(_make_update(8001, message=own_msg), ctx)
    menu_markup = own_msg.reply_text.call_args_list[0].kwargs["reply_markup"]
    flat_buttons = [btn.text for row in menu_markup.keyboard for btn in row]
    assert "Pick Numbers" in flat_buttons
    assert "Get Free Test Ticket" not in flat_buttons
    grid_markup = own_msg.reply_text.call_args_list[1].kwargs["reply_markup"]
    assert f"pick:{lot.id}:1:1" in str(grid_markup.inline_keyboard)


@pytest.mark.asyncio
async def test_bot_multi_select_tx_claim_screenshot_and_admin_draw(
    session_factory, test_settings, create_test_user
):
    bot = MagicMock()
    bot.send_message = AsyncMock()
    bot.send_photo = AsyncMock()

    # Non-admin blocked from /admin_create.
    non_admin_msg = _make_message(text="/admin_create")
    await admin_create_command(
        _make_update(8002, message=non_admin_msg),
        _make_context(session_factory, test_settings, bot, args=["2|50|500|Test"]),
    )
    assert "not authorized" in non_admin_msg.reply_text.call_args.args[0].lower()

    # Admin creates and opens 2-slot paid lottery (ETB 50 ticket, ETB 500 prize).
    admin_msg = _make_message(text="/admin_create")
    await admin_create_command(
        _make_update(999001, message=admin_msg),
        _make_context(
            session_factory,
            test_settings,
            bot,
            args=["2", "|", "50", "|", "500", "|", "Mini", "Draw", "|", "Cash", "|", "2", "|", "auto"],
        ),
    )
    assert "Created Lottery #1" in admin_msg.reply_text.call_args.args[0]

    open_msg = _make_message(text="/admin_open")
    await admin_open_command(
        _make_update(999001, message=open_msg),
        _make_context(session_factory, test_settings, bot, args=["1"]),
    )
    assert "OPEN" in open_msg.reply_text.call_args.args[0]

    # Verified player 1 toggles #1 and creates 1-ticket order -> uses Tx ID fallback.
    create_test_user(8002, username=None, first_name="HiddenWinner", phone_number="+251911000001")
    user_ctx = _make_context(session_factory, test_settings, bot)

    cb_toggle = MagicMock()
    cb_toggle.data = "toggle:1:1:1"
    cb_toggle.answer = AsyncMock()
    cb_toggle.edit_message_text = AsyncMock()
    cb_toggle.message = _make_message()
    await callback_handler(_make_update(8002, username=None, callback_query=cb_toggle), user_ctx)

    cb_create = MagicMock()
    cb_create.data = "create_order:1:1"
    cb_create.answer = AsyncMock()
    cb_create.edit_message_text = AsyncMock()
    cb_create.message = _make_message()
    upd_create = _make_update(8002, username=None, callback_query=cb_create)
    await callback_handler(upd_create, user_ctx)
    assert "0911223344" in upd_create.effective_chat.send_message.call_args.kwargs["text"]

    # Unmatched Telebirr SMS arrives (different phone mask) -> player enters Tx ID!
    sms_text = (
        "Dear Taddeal\n"
        "You have received ETB 50.00 from Friend(2519****9999) on 02/12/2026 20:23:20. "
        "Your transaction number is BOTTX12345. Your current E-Money Account balance is ETB 500.00."
    )
    sms_res = process_incoming_sms(
        session_factory, test_settings, sender="127", text=sms_text
    )
    assert sms_res.outcome == "unmatched"

    cb_tx = MagicMock()
    cb_tx.data = "enter_tx:1"
    cb_tx.answer = AsyncMock()
    cb_tx.message = _make_message()
    await callback_handler(_make_update(8002, username=None, callback_query=cb_tx), user_ctx)

    tx_msg = _make_message(text="BOTTX12345")
    await text_message_handler(_make_update(8002, username=None, message=tx_msg), user_ctx)
    assert any(
        "CONFIRMED" in str(call) for call in bot.send_message.call_args_list
    )

    # Verified player 2 picks #2 -> uploads screenshot -> admin approves -> triggers auto-draw!
    create_test_user(8003, username="second_player", phone_number="+251922000002")
    p2_ctx = _make_context(session_factory, test_settings, bot)
    cb_pick2 = MagicMock()
    cb_pick2.data = "pick:1:2:1"
    cb_pick2.answer = AsyncMock()
    cb_pick2.edit_message_text = AsyncMock()
    cb_pick2.message = _make_message()
    await callback_handler(_make_update(8003, username="second_player", callback_query=cb_pick2), p2_ctx)

    photo_msg = _make_message(
        photo=[SimpleNamespace(file_id="receipt-photo-123")], caption="Paid #2"
    )
    await proof_upload_handler(
        _make_update(8003, username="second_player", message=photo_msg), p2_ctx
    )
    assert bot.send_photo.await_count == 1

    cb_approve = MagicMock()
    cb_approve.data = "pay_approve:2"
    cb_approve.answer = AsyncMock()
    cb_approve.edit_message_text = AsyncMock()
    cb_approve.message = _make_message()
    await callback_handler(
        _make_update(999001, callback_query=cb_approve),
        _make_context(session_factory, test_settings, bot),
    )

    # Verify channel announcement never leaks PII (phone or real name HiddenWinner).
    channel_calls = [
        call.kwargs["text"]
        for call in bot.send_message.call_args_list
        if call.kwargs.get("chat_id") == "@test_lottery_channel"
    ]
    assert len(channel_calls) == 1
    assert "HiddenWinner" not in channel_calls[0]
    assert "+251911000001" not in channel_calls[0]
    assert "+251922000002" not in channel_calls[0]

    # Admin private payout DM DOES receive winner phone so admin can pay out.
    admin_payout_calls = [
        call.kwargs["text"]
        for call in bot.send_message.call_args_list
        if call.kwargs.get("chat_id") == 999001
        and "WINNER PAYOUT ALERT" in call.kwargs.get("text", "")
    ]
    assert len(admin_payout_calls) == 1
    assert "Verified Phone: +2519" in admin_payout_calls[0]

    # Manual /admin_draw on already drawn lottery safely reports error.
    draw_msg = _make_message(text="/admin_draw 1")
    await admin_draw_command(
        _make_update(999001, message=draw_msg),
        _make_context(session_factory, test_settings, bot, args=["1"]),
    )
    assert "already been drawn" in draw_msg.reply_text.call_args.args[0].lower()
