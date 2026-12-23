"""End-to-end FastAPI Mini App, SMS webhook, and Telegram bot handler tests."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

from app.bot.handlers import admin_video_handler, contact_handler, start_command
from app.main import create_app
from tests.conftest import build_init_data


def test_full_miniapp_end_to_end_api_flow(make_settings):
    cfg = make_settings(ADMIN_IDS=[999001], SMS_WEBHOOK_TOKEN="tok77")
    app = create_app(cfg)
    admin_hdr = {"X-Telegram-Init-Data": build_init_data(999001, username="admin")}
    player_hdr = {"X-Telegram-Init-Data": build_init_data(6001, username="zekaryas")}

    with TestClient(app) as client:
        mock_bot = MagicMock()
        mock_bot.send_message = AsyncMock()
        mock_bot.send_photo = AsyncMock(return_value=SimpleNamespace(photo=[]))
        mock_bot.send_video = AsyncMock(
            return_value=SimpleNamespace(video=SimpleNamespace(file_id="tg_vid_99"))
        )
        app.state.outbound_bot = mock_bot

        assert client.get("/ping").status_code == 200
        assert client.get("/health").status_code == 200
        assert client.head("/").status_code == 200
        spa_res = client.get("/")
        assert spa_res.status_code == 200
        assert "Sheger Equb Mini App" in spa_res.text

        # Player registers via /api/me and verifies phone via bot contact_handler
        me0 = client.get("/api/me", headers=player_hdr).json()
        assert me0["phone_verified"] is False

        from app.services.registration import update_user_phone

        update_user_phone(
            app.state.session_factory,
            actor_telegram_id=6001,
            contact_user_id=6001,
            raw_phone="0912344462",
            username="zekaryas",
        )

        # Admin creates & opens room
        r_room = client.post(
            "/api/admin/rooms",
            headers=admin_hdr,
            json={
                "title": "Quick 50 Jar",
                "capacity": 20,
                "stake_etb": "50",
                "prize_tiers": [{"rank": 1, "amount_etb": "500"}],
                "max_picks_per_user": 3,
                "duration_minutes": 30,
                "open_immediately": True,
            },
        )
        assert r_room.status_code == 201
        room_id = r_room.json()["id"]

        # Buying with 0 Br returns 402 insufficient_balance and does NOT hold #3
        r_low = client.post(
            f"/api/rooms/{room_id}/buy",
            headers=player_hdr,
            json={"numbers": [3]},
        )
        assert r_low.status_code == 402
        assert r_low.json()["shortfall_minor"] == 5000

        # Telebirr 127 SMS deposits 100 Br directly into player's wallet
        sms_res = client.post(
            "/webhooks/sms/tok77",
            json={
                "from": "127",
                "text": (
                    "Dear Taddeal \n"
                    "You have received ETB 100.00 from Zekaryas Fantahun(2519****4462)  on 02/12/2026 20:23:20. "
                    "Your transaction number is E2ETX100. Your current E-Money Account balance is ETB 700.00."
                ),
                "sentStamp": 1796512849000,
                "receivedStamp": 1796512850565,
                "sim": "sim2",
            },
        )
        assert sms_res.status_code == 200
        assert sms_res.json()["status"] == "matched"
        assert sms_res.json()["new_balance_minor"] == 10_000

        # Player now buys #3 cleanly
        r_buy = client.post(
            f"/api/rooms/{room_id}/buy",
            headers=player_hdr,
            json={"numbers": [3]},
        )
        assert r_buy.status_code == 200
        assert r_buy.json()["main_balance_minor"] == 5000
        assert r_buy.json()["purchased_numbers"] == [3]

        # Draft room stays out of /api/rooms even for admins
        r_draft = client.post(
            "/api/admin/rooms",
            headers=admin_hdr,
            json={
                "title": "Draft Hidden Room",
                "capacity": 10,
                "stake_etb": "10",
                "total_prize_etb": "50",
                "max_picks_per_user": 2,
                "open_immediately": False,
            },
        )
        assert r_draft.status_code == 201
        draft_id = r_draft.json()["id"]
        assert all(r["id"] != draft_id for r in client.get("/api/rooms", headers=admin_hdr).json())
        assert any(r["id"] == room_id for r in client.get("/api/rooms", headers=player_hdr).json())

        # Player uploads screenshot deposit & admin views screenshot file inside Mini App API
        r_ss = client.post(
            "/api/wallet/deposits/screenshot",
            headers=player_hdr,
            files={"file": ("receipt.jpg", b"fake-jpeg-bytes", "image/jpeg")},
            data={"expected_amount_etb": "50"},
        )
        assert r_ss.status_code == 200
        overview_before = client.get("/api/admin/overview", headers=admin_hdr).json()
        ss_dep = next(
            d for d in overview_before["pending_deposits"] if d["deposit_code"] == r_ss.json()["deposit_code"]
        )
        assert ss_dep["has_screenshot"] is True
        r_ss_img = client.get(f"/api/admin/deposits/{ss_dep['id']}/screenshot", headers=admin_hdr)
        assert r_ss_img.status_code == 200
        assert r_ss_img.content == b"fake-jpeg-bytes"
        assert r_ss_img.headers["x-content-type-options"] == "nosniff"
        assert client.get(f"/api/admin/deposits/{ss_dep['id']}/screenshot", headers=player_hdr).status_code == 403

        # Admin draws #3 with YouTube link -> drawn room disappears from Game Lobby (/api/rooms)
        r_draw = client.post(
            f"/api/admin/rooms/{room_id}/draw",
            headers=admin_hdr,
            json={
                "winning_assignments": [{"rank": 1, "ticket_number": 3}],
                "video_url": "https://youtu.be/dQw4w9WgXcQ",
            },
        )
        assert r_draw.status_code == 200
        assert all(r["id"] != room_id for r in client.get("/api/rooms", headers=player_hdr).json())
        assert all(r["id"] != room_id for r in client.get("/api/rooms", headers=admin_hdr).json())

        # History shows WIN +500 Br and YouTube embed ID
        hist = client.get("/api/history", headers=player_hdr).json()
        assert hist["summary"]["total_wins"] == 1
        assert hist["summary"]["total_prizes_minor"] == 50_000
        assert hist["items"][0]["youtube_embed_id"] == "dQw4w9WgXcQ"

        # Player balance is now 50 + 500 = 550 Br -> can withdraw 500 Br!
        r_wd = client.post(
            "/api/wallet/withdraw",
            headers=player_hdr,
            json={"amount_etb": "500"},
        )
        assert r_wd.status_code == 200
        assert r_wd.json()["main_balance_minor"] == 5000
        assert r_wd.json()["reserved_balance_minor"] == 50_000


@pytest.mark.asyncio
async def test_bot_phone_gate_and_admin_video_handler(
    session_factory, test_settings, create_test_room
):
    room = create_test_room(open_immediately=True)
    ctx = SimpleNamespace(
        application=SimpleNamespace(
            bot_data={"session_factory": session_factory, "settings": test_settings}
        ),
        bot=MagicMock(),
    )

    msg1 = MagicMock()
    msg1.text = "/start"
    msg1.reply_text = AsyncMock()
    upd1 = SimpleNamespace(
        effective_user=SimpleNamespace(
            id=7771, username="u7771", first_name="Abebe", last_name=None
        ),
        effective_message=msg1,
    )
    await start_command(upd1, ctx)
    assert "Share My Phone Number" in str(msg1.reply_text.call_args.kwargs["reply_markup"].keyboard)

    msg_contact = MagicMock()
    msg_contact.contact = SimpleNamespace(user_id=7771, phone_number="0911223344")
    msg_contact.reply_text = AsyncMock()
    upd2 = SimpleNamespace(
        effective_user=upd1.effective_user,
        effective_message=msg_contact,
    )
    await contact_handler(upd2, ctx)
    assert "Open Sheger Equb Mini App" in str(
        msg_contact.reply_text.call_args_list[0].kwargs["reply_markup"].inline_keyboard
    )

    # Admin attaches Telegram video via /set_video <room_id>
    vid_msg = MagicMock()
    vid_msg.video = SimpleNamespace(file_id="tg_vid_from_chat")
    vid_msg.caption = f"/set_video {room.id}"
    vid_msg.reply_text = AsyncMock()
    upd_vid = SimpleNamespace(
        effective_user=SimpleNamespace(
            id=999001, username="admin", first_name="Admin", last_name=None
        ),
        effective_message=vid_msg,
    )
    await admin_video_handler(upd_vid, ctx)
    assert "Video attached" in vid_msg.reply_text.call_args.args[0]


def test_shared_v1_database_does_not_collide_with_miniapp_tables(make_settings):
    from sqlalchemy import text
    from app.database.connection import create_db_engine, init_db
    from app.main import create_app

    cfg = make_settings()
    engine = create_db_engine(cfg.DATABASE_URL)
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE users (id INTEGER PRIMARY KEY, telegram_user_id BIGINT UNIQUE)"
            )
        )
    init_db(engine)
    engine.dispose()

    with TestClient(create_app(cfg)) as client:
        me = client.get(
            "/api/me", headers={"X-Telegram-Init-Data": build_init_data(8881)}
        )
        assert me.status_code == 200
        assert me.json()["main_balance_minor"] == 0
