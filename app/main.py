"""FastAPI application factory, lifespan manager, and --bot-only polling entrypoint."""

from __future__ import annotations

import argparse
import logging
from contextlib import asynccontextmanager
from typing import Any, Optional

from fastapi import FastAPI
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from telegram import Bot
from telegram.ext import Application

from app.api.routes import router
from app.bot.handlers import register_bot_handlers
from app.config import Settings, configure_logging, get_settings
from app.database.connection import create_db_engine, create_session_factory, init_db
from app.services.lottery import ensure_demo_lottery

logger = logging.getLogger(__name__)


def bootstrap_database(settings: Settings) -> tuple[Engine, sessionmaker[Session]]:
    """Initialize SQLAlchemy engine, create schema, and optionally seed demo lottery."""
    engine = create_db_engine(settings.DATABASE_URL)
    init_db(engine)
    session_factory = create_session_factory(engine)
    ensure_demo_lottery(session_factory, settings)
    return engine, session_factory


def create_app(settings: Optional[Settings] = None) -> FastAPI:
    """Build configured FastAPI application with managed DB and Telegram bot lifespan."""
    cfg = settings or get_settings()
    configure_logging(cfg)

    @asynccontextmanager
    async def lifespan(fastapi_app: FastAPI):
        engine, session_factory = bootstrap_database(cfg)
        fastapi_app.state.settings = cfg
        fastapi_app.state.engine = engine
        fastapi_app.state.session_factory = session_factory
        fastapi_app.state.bot_app = None
        fastapi_app.state.outbound_bot = None

        bot_app: Optional[Application] = None
        if cfg.BOT_MODE in ("polling", "webhook"):
            bot_app = Application.builder().token(cfg.TELEGRAM_BOT_TOKEN).build()
            register_bot_handlers(
                bot_app, session_factory=session_factory, settings=cfg
            )
            await bot_app.initialize()
            await bot_app.start()

            if cfg.BOT_MODE == "polling":
                assert bot_app.updater is not None
                await bot_app.updater.start_polling(drop_pending_updates=True)
                logger.info("Telegram bot polling started.")
            elif cfg.BOT_MODE == "webhook":
                webhook_url = f"{cfg.TELEGRAM_WEBHOOK_URL.rstrip('/')}/telegram/webhook"
                await bot_app.bot.set_webhook(
                    url=webhook_url,
                    secret_token=cfg.TELEGRAM_WEBHOOK_SECRET,
                    drop_pending_updates=True,
                )
                logger.info(
                    "Telegram webhook registered.",
                    extra={"context": {"webhook_url": webhook_url}},
                )

            fastapi_app.state.bot_app = bot_app
            fastapi_app.state.outbound_bot = bot_app.bot
        elif cfg.TELEGRAM_BOT_TOKEN:
            fastapi_app.state.outbound_bot = Bot(token=cfg.TELEGRAM_BOT_TOKEN)

        try:
            yield
        finally:
            if bot_app is not None:
                if bot_app.updater is not None and bot_app.updater.running:
                    await bot_app.updater.stop()
                await bot_app.stop()
                await bot_app.shutdown()
            engine.dispose()

    fastapi_app = FastAPI(title=cfg.APP_NAME, lifespan=lifespan)
    fastapi_app.include_router(router)
    return fastapi_app


def run_polling_worker(settings: Optional[Settings] = None) -> None:
    """Run standalone Telegram polling worker without FastAPI server."""
    cfg = settings or get_settings()
    configure_logging(cfg)
    if not cfg.TELEGRAM_BOT_TOKEN:
        raise ValueError("TELEGRAM_BOT_TOKEN is required to run --bot-only worker.")

    engine, session_factory = bootstrap_database(cfg)
    try:
        application = Application.builder().token(cfg.TELEGRAM_BOT_TOKEN).build()
        register_bot_handlers(
            application, session_factory=session_factory, settings=cfg
        )
        logger.info("Starting standalone Telegram bot polling worker.")
        application.run_polling(drop_pending_updates=True)
    finally:
        engine.dispose()


def __getattr__(name: str) -> Any:
    """Lazily instantiate module-level ASGI app when imported by Uvicorn."""
    if name == "app":
        return create_app()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Telegram Lottery Bot Runner")
    parser.add_argument(
        "--bot-only",
        action="store_true",
        help="Run Telegram polling worker without FastAPI HTTP server.",
    )
    args = parser.parse_args()
    if args.bot_only:
        run_polling_worker()
    else:
        import uvicorn

        cfg = get_settings()
        uvicorn.run(create_app(cfg), host=cfg.HOST, port=cfg.PORT)
