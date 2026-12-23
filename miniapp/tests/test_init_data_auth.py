"""Tests for Telegram WebApp initData HMAC-SHA256 verification and admin auth."""

from __future__ import annotations

import time

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.database.models import AuditEvent
from app.main import create_app
from tests.conftest import build_init_data


def test_init_data_hmac_verification_and_admin_guard(make_settings):
    cfg = make_settings(ADMIN_IDS=[999001])
    app = create_app(cfg)
    with TestClient(app) as client:
        # Missing initData rejected
        assert client.get("/api/me").status_code == 401

        # Tampered hash rejected
        valid_init = build_init_data(1001, username="alice")
        tampered = valid_init[:-4] + "dead"
        assert (
            client.get("/api/me", headers={"X-Telegram-Init-Data": tampered}).status_code
            == 401
        )

        # Expired auth_date rejected
        stale = build_init_data(1001, auth_date=int(time.time()) - 90_000)
        assert (
            client.get("/api/me", headers={"X-Telegram-Init-Data": stale}).status_code
            == 401
        )

        # Valid non-admin user gets /api/me (is_admin=False) and 403 on /api/admin/overview
        me_res = client.get("/api/me", headers={"X-Telegram-Init-Data": valid_init})
        assert me_res.status_code == 200
        assert me_res.json()["is_admin"] is False

        admin_denied = client.get(
            "/api/admin/overview", headers={"X-Telegram-Init-Data": valid_init}
        )
        assert admin_denied.status_code == 403

        with app.state.session_factory() as session:
            ev = session.scalar(
                select(AuditEvent).where(
                    AuditEvent.event_type == "unauthorized_admin_attempt",
                    AuditEvent.actor_telegram_id == 1001,
                )
            )
            assert ev is not None

        # Valid admin user accesses /api/admin/overview
        admin_init = build_init_data(999001, username="boss")
        admin_ok = client.get(
            "/api/admin/overview", headers={"X-Telegram-Init-Data": admin_init}
        )
        assert admin_ok.status_code == 200
