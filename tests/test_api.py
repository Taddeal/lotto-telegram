"""FastAPI endpoint tests for /health, /lotteries/*, /admin/*, and /webhooks/sms."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

from fastapi.testclient import TestClient

from app.database.connection import write_transaction
from app.main import create_app
from app.services.orders import create_order
from app.services.registration import register_or_update_user

SAMPLE_SMS_BODY = (
    "Dear Taddeal \n"
    "You have received ETB 50.00 from Zekaryas Fantahun(2519****4462)  on 02/12/2026 20:23:20. "
    "Your transaction number is API777TX01. Your current E-Money Account balance is ETB 618.77."
)


def test_api_health_and_admin_auth(make_settings):
    cfg_no_key = make_settings(ADMIN_API_KEY=None)
    with TestClient(create_app(cfg_no_key)) as client:
        r_ping = client.get("/ping")
        assert r_ping.status_code == 200
        assert r_ping.json()["status"] == "ok"

        r = client.get("/health")
        assert r.status_code == 200
        assert r.json()["database"] == "connected"
        assert "real_money_enabled" not in r.json()

        r_unconfigured = client.post(
            "/admin/lotteries",
            json={"title": "Test", "capacity": 5},
        )
        assert r_unconfigured.status_code == 503

    cfg = make_settings(ADMIN_API_KEY="secret-admin-key")
    with TestClient(create_app(cfg)) as client:
        r_forbidden = client.post(
            "/admin/lotteries",
            json={"title": "Test", "capacity": 5},
            headers={"X-Admin-API-Key": "wrong"},
        )
        assert r_forbidden.status_code == 403

        r_created = client.post(
            "/admin/lotteries",
            json={
                "title": "API Prize Draw",
                "capacity": 10,
                "ticket_price_etb": "50.00",
                "prize_amount_etb": "1000.00",
                "open_immediately": True,
            },
            headers={"X-Admin-API-Key": "secret-admin-key"},
        )
        assert r_created.status_code == 201
        lot = r_created.json()
        assert lot["ticket_price_minor"] == 5000
        assert lot["prize_amount_minor"] == 100_000
        assert lot["status"] == "open"

        r_active = client.get("/lotteries/active")
        assert r_active.status_code == 200
        assert r_active.json()["id"] == lot["id"]


def test_api_sms_webhook_token_and_post_commit_notifications(make_settings):
    cfg = make_settings(
        SMS_WEBHOOK_TOKEN="tok99",
        ADMIN_API_KEY="admin99",
        ADMIN_IDS=[999001],
    )
    app = create_app(cfg)
    with TestClient(app) as client:
        mock_bot = MagicMock()
        mock_bot.send_message = AsyncMock()
        app.state.outbound_bot = mock_bot

        # Create & open 1-slot lottery so SMS triggers auto-draw!
        r_lot = client.post(
            "/admin/lotteries",
            json={
                "title": "1-Slot SMS Draw",
                "capacity": 1,
                "ticket_price_minor": 5000,
                "prize_amount_minor": 5000,
                "auto_draw_on_full": True,
                "open_immediately": True,
            },
            headers={"X-Admin-API-Key": "admin99"},
        )
        assert r_lot.status_code == 201
        lot_id = r_lot.json()["id"]

        sf = app.state.session_factory
        with sf() as session:
            with write_transaction(session):
                user = register_or_update_user(
                    session, telegram_user_id=7001, username="buyer7001"
                )
                user.phone_number = "+251912344462"
                session.flush()
                create_order(
                    session,
                    settings=cfg,
                    lottery_id=lot_id,
                    user_id=user.id,
                    numbers=[1],
                )

        # Missing/bad URL token returns 403; NO header auth needed for valid token.
        bad_res = client.post(
            "/webhooks/sms",
            json={
                "from": "127",
                "text": SAMPLE_SMS_BODY,
                "sentStamp": 1796512849000,
                "receivedStamp": 1796512850565,
                "sim": "sim2",
            },
        )
        assert bad_res.status_code == 403

        ok_res = client.post(
            "/webhooks/sms/tok99",
            json={
                "from": "127",
                "text": SAMPLE_SMS_BODY,
                "sentStamp": 1796512849000,
                "receivedStamp": 1796512850565,
                "sim": "sim2",
            },
        )
        assert ok_res.status_code == 200
        body = ok_res.json()
        assert body["status"] == "matched"
        assert body["ticket_numbers"] == [1]
        assert body["draw_triggered"] is True

        # Post-commit notifications sent to buyer, channel, winner, and admin!
        assert mock_bot.send_message.await_count >= 4

        # Double-draw via API returns 409 Conflict.
        r_draw = client.post(
            f"/admin/lotteries/{lot_id}/draw",
            headers={"X-Admin-API-Key": "admin99"},
        )
        assert r_draw.status_code == 409

        r_sms_list = client.get(
            "/admin/sms-transactions",
            headers={"X-Admin-API-Key": "admin99"},
        )
        assert r_sms_list.status_code == 200
        assert len(r_sms_list.json()) == 1
        assert r_sms_list.json()[0]["tx_number"] == "API777TX01"

        # Query-param URL token (?token=tok99) also hits the exact same single handler.
        query_res = client.post(
            "/webhooks/sms?token=tok99",
            json={
                "from": "127",
                "text": SAMPLE_SMS_BODY,
                "sentStamp": 1796512849000,
                "receivedStamp": 1796512850565,
                "sim": "sim2",
            },
        )
        assert query_res.status_code == 200
        assert query_res.json()["status"] == "duplicate"


def test_credential_redaction_and_open_sms_dev_mode(make_settings):
    from app.config import redact_sensitive_text

    cfg = make_settings(
        SMS_WEBHOOK_TOKEN=None,
        ADMIN_API_KEY="super-secret-admin",
        DATABASE_URL="sqlite:///./unused.db",
    )
    scrubbed = redact_sensitive_text(
        "POST https://api.telegram.org/bot12345:SECRETTOKEN/sendMessage postgresql+psycopg://user:dbpass@host/db super-secret-admin",
        cfg.redacted_secrets(),
    )
    assert "SECRETTOKEN" not in scrubbed
    assert "dbpass" not in scrubbed
    assert "super-secret-admin" not in scrubbed

    with TestClient(create_app(cfg)) as client:
        r = client.post(
            "/webhooks/sms",
            json={
                "from": "+251911130947",
                "text": "Dkg ,gh \u12A0\u12A8586 686",
                "sentStamp": 1796512849000,
                "receivedStamp": 1796512850565,
                "sim": "sim2",
            },
        )
        assert r.status_code == 200
        assert r.json()["status"] == "ignored_sender"


def test_render_external_url_fallback_and_multiple_sms_senders(make_settings):
    cfg = make_settings(
        BOT_MODE="webhook",
        TELEGRAM_BOT_TOKEN="123456:TESTTOKEN",
        TELEGRAM_WEBHOOK_URL="",
        RENDER_EXTERNAL_URL="https://lotto-bot.onrender.com",
        ALLOWED_SMS_SENDERS="127, something, +251911223344",
    )
    assert cfg.TELEGRAM_WEBHOOK_URL == "https://lotto-bot.onrender.com"
    assert cfg.ALLOWED_SMS_SENDERS == ["127", "something", "+251911223344"]
