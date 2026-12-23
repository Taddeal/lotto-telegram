"""Telegram WebApp initData HMAC-SHA256 verification and Admin API/Mini App guards."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
from typing import Any, Optional
from urllib.parse import parse_qsl

from fastapi import HTTPException, Request, status
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.database.connection import write_transaction
from app.database.models import User
from app.services.exceptions import AuthorizationError
from app.services.registration import register_or_update_user, require_admin


def verify_telegram_init_data(
    init_data: str,
    *,
    bot_token: str,
    max_age_seconds: int = 86_400,
    now_ts: Optional[int] = None,
) -> dict[str, Any]:
    """Verify Telegram Mini App initData signature and freshness."""
    if not init_data or not init_data.strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing Telegram initData.",
        )
    if not bot_token:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="TELEGRAM_BOT_TOKEN is not configured for initData verification.",
        )

    pairs = parse_qsl(init_data, keep_blank_values=True)
    data_map = dict(pairs)
    provided_hash = data_map.pop("hash", None)
    if not provided_hash:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing initData signature hash.",
        )

    auth_date_raw = data_map.get("auth_date")
    try:
        auth_date = int(auth_date_raw or "")
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid initData auth_date.",
        ) from exc

    current_ts = now_ts if now_ts is not None else int(time.time())
    if current_ts - auth_date > max_age_seconds:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Telegram session expired. Please reopen the Mini App.",
        )

    data_check_string = "\n".join(
        f"{k}={v}" for k, v in sorted(data_map.items(), key=lambda kv: kv[0])
    )
    secret_key = hmac.new(
        b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256
    ).digest()
    expected_hash = hmac.new(
        secret_key, data_check_string.encode("utf-8"), hashlib.sha256
    ).hexdigest()

    if not secrets.compare_digest(expected_hash, provided_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Telegram initData signature.",
        )

    raw_user = data_map.get("user")
    if not raw_user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing user payload in initData.",
        )
    try:
        user_obj = json.loads(raw_user)
        tg_id = int(user_obj["id"])
    except (ValueError, KeyError, TypeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Malformed user JSON in initData.",
        ) from exc

    return {
        "telegram_user_id": tg_id,
        "username": user_obj.get("username"),
        "first_name": user_obj.get("first_name"),
        "last_name": user_obj.get("last_name"),
    }


def _extract_init_data(request: Request) -> Optional[str]:
    return (
        request.headers.get("X-Telegram-Init-Data")
        or request.query_params.get("initData")
    )


def resolve_authenticated_user(
    request: Request, *, allow_optional: bool = False
) -> Optional[User]:
    """Authenticate Mini App request via initData (or optional dev bypass) and upsert User."""
    settings: Settings = request.app.state.settings
    session_factory: sessionmaker[Session] = request.app.state.session_factory

    raw_init_data = _extract_init_data(request)
    tg_info: Optional[dict[str, Any]] = None

    if raw_init_data:
        tg_info = verify_telegram_init_data(
            raw_init_data,
            bot_token=settings.TELEGRAM_BOT_TOKEN or "",
            max_age_seconds=settings.INIT_DATA_MAX_AGE_SECONDS,
        )
    elif (
        settings.APP_ENV == "development"
        and settings.ALLOW_DEV_AUTH_BYPASS
        and request.headers.get("X-Dev-Telegram-Id")
    ):
        try:
            dev_id = int(request.headers["X-Dev-Telegram-Id"])
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid X-Dev-Telegram-Id.") from exc
        tg_info = {
            "telegram_user_id": dev_id,
            "username": request.headers.get("X-Dev-Username") or f"dev_{dev_id}",
            "first_name": "Dev",
            "last_name": "User",
        }
    elif allow_optional:
        return None
    else:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing X-Telegram-Init-Data header.",
        )

    with session_factory() as session:
        with write_transaction(session):
            user = register_or_update_user(
                session,
                telegram_user_id=tg_info["telegram_user_id"],
                username=tg_info["username"],
                first_name=tg_info["first_name"],
                last_name=tg_info["last_name"],
            )
            session.flush()
            session.expunge(user)
            return user


def resolve_admin_actor_id(request: Request) -> int:
    """Authorize either via X-Admin-API-Key OR verified Mini App ADMIN_IDS user."""
    settings: Settings = request.app.state.settings
    session_factory: sessionmaker[Session] = request.app.state.session_factory

    api_key = request.headers.get("X-Admin-API-Key")
    if api_key is not None:
        if not settings.ADMIN_API_KEY:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="ADMIN_API_KEY is not configured.",
            )
        if not secrets.compare_digest(api_key, settings.ADMIN_API_KEY):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Invalid ADMIN_API_KEY.",
            )
        return settings.ADMIN_IDS[0] if settings.ADMIN_IDS else 0

    user = resolve_authenticated_user(request, allow_optional=False)
    assert user is not None
    try:
        require_admin(
            session_factory,
            user.telegram_user_id,
            settings,
            action="miniapp_admin_api",
        )
    except AuthorizationError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)
        ) from exc
    return user.telegram_user_id
