"""FastAPI application factory, Mini App SPA static serving, and bot lifecycle."""

from __future__ import annotations

import argparse
import asyncio
import logging
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from telegram import Bot
from telegram.ext import Application

from app.api.routes import router
from app.bot.handlers import configure_bot_menu_button, register_bot_handlers
from app.config import Settings, configure_logging, get_settings
from app.database.connection import (
    create_db_engine,
    create_session_factory,
    init_db,
    write_transaction,
)
from app.database.models import Room, utcnow
from app.services.notifications import notify_room_timer_closed
from app.services.rooms import lock_room, sync_room_expirations

logger = logging.getLogger(__name__)

STATIC_DIST_DIR = Path(__file__).resolve().parent / "static_dist"


def bootstrap_database(settings: Settings) -> tuple[Engine, sessionmaker[Session]]:
    """Create DB engine and schema tables."""
    engine = create_db_engine(settings.DATABASE_URL)
    init_db(engine)
    session_factory = create_session_factory(engine)
    return engine, session_factory


def _tick_expired_rooms(session_factory: sessionmaker[Session]) -> list[dict[str, Any]]:
    with session_factory() as session:
        with write_transaction(session):
            return close_expired_open_rooms(session)


async def _room_expiration_watcher(
    session_factory: sessionmaker[Session],
    settings: Settings,
    bot: Optional[Bot],
) -> None:
    while True:
        await asyncio.sleep(15)
        try:
            closed_list = await asyncio.to_thread(_tick_expired_rooms, session_factory)
            for item in closed_list:
                await notify_room_timer_closed(bot, settings, item)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                "Room expiration watcher tick failed",
                extra={"context": {"error": str(exc)}},
            )


def create_app(settings: Optional[Settings] = None) -> FastAPI:
    """Create configured FastAPI app serving Mini App APIs, webhooks, and built frontend."""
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
        watcher_task: Optional[asyncio.Task[None]] = None
        if cfg.BOT_MODE in ("polling", "webhook"):
            bot_app = Application.builder().token(cfg.TELEGRAM_BOT_TOKEN).build()
            register_bot_handlers(
                bot_app, session_factory=session_factory, settings=cfg
            )
            await bot_app.initialize()
            await bot_app.start()
            await configure_bot_menu_button(bot_app, cfg)

            if cfg.BOT_MODE == "polling":
                assert bot_app.updater is not None
                await bot_app.updater.start_polling(drop_pending_updates=True)
                logger.info("Mini App Telegram bot polling started.")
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
            watcher_task = asyncio.create_task(
                _room_expiration_watcher(session_factory, cfg, bot_app.bot)
            )
        elif cfg.TELEGRAM_BOT_TOKEN:
            fastapi_app.state.outbound_bot = Bot(token=cfg.TELEGRAM_BOT_TOKEN)

        try:
            yield
        finally:
            if watcher_task is not None:
                watcher_task.cancel()
                with suppress(asyncio.CancelledError):
                    await watcher_task
            if bot_app is not None:
                if bot_app.updater is not None and bot_app.updater.running:
                    await bot_app.updater.stop()
                await bot_app.stop()
                await bot_app.shutdown()
            engine.dispose()

    fastapi_app = FastAPI(title=cfg.APP_NAME, lifespan=lifespan)
    fastapi_app.include_router(router)

    @fastapi_app.get("/favicon.ico")
    def favicon():
        return Response(status_code=204)

    if STATIC_DIST_DIR.exists():
        assets_dir = STATIC_DIST_DIR / "assets"
        if assets_dir.exists():
            fastapi_app.mount(
                "/assets", StaticFiles(directory=str(assets_dir)), name="assets"
            )

        @fastapi_app.api_route("/", methods=["GET", "HEAD"])
        def serve_spa_root():
            index_file = STATIC_DIST_DIR / "index.html"
            if not index_file.exists():
                raise HTTPException(status_code=404, detail="Mini App bundle missing.")
            return FileResponse(str(index_file))
    else:
        @fastapi_app.api_route("/", methods=["GET", "HEAD"])
        def serve_missing_spa():
            return HTMLResponse(
                "<h3>Sheger Equb Mini App bundle not built yet.</h3>",
                status_code=503,
            )

    return fastapi_app


def run_polling_worker(settings: Optional[Settings] = None) -> None:
    """Run standalone Telegram bot polling worker."""
    cfg = settings or get_settings()
    configure_logging(cfg)
    if not cfg.TELEGRAM_BOT_TOKEN:
        raise ValueError("TELEGRAM_BOT_TOKEN is required for --bot-only worker.")

    engine, session_factory = bootstrap_database(cfg)
    try:
        application = Application.builder().token(cfg.TELEGRAM_BOT_TOKEN).build()
        register_bot_handlers(
            application, session_factory=session_factory, settings=cfg
        )
        application.run_polling(drop_pending_updates=True)
    finally:
        engine.dispose()


def __getattr__(name: str) -> Any:
    """Lazily instantiate module-level ASGI app for Uvicorn."""
    if name == "app":
        return create_app()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Sheger Equb Mini App Runner")
    parser.add_argument("--bot-only", action="store_true")
    args = parser.parse_args()
    if args.bot_only:
        run_polling_worker()
    else:
        import uvicorn

        cfg = get_settings()
        uvicorn.run(create_app(cfg), host=cfg.HOST, port=cfg.PORT)
