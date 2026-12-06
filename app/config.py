"""Application configuration and credential-redacting structured JSON logging."""

from __future__ import annotations

import json
import logging
import re
from functools import lru_cache
from typing import Annotated, Any, Literal, Optional

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

_TELEGRAM_TOKEN_URL_RE = re.compile(r"(https://api\.telegram\.org/bot)[^/\s\"']+")
_DB_PASSWORD_RE = re.compile(r"([a-zA-Z0-9+_-]+://[^:@/\s]+:)([^@/\s]+)(@)")


def _parse_str_list(raw: Any) -> list[str]:
    if raw is None or raw == "":
        return []
    if isinstance(raw, list):
        return [str(item).strip() for item in raw if str(item).strip()]
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return []
        if text.startswith("["):
            parsed = json.loads(text)
            if not isinstance(parsed, list):
                raise ValueError("Expected JSON list")
            return [str(item).strip() for item in parsed if str(item).strip()]
        return [part.strip() for part in text.split(",") if part.strip()]
    raise ValueError("Expected list or comma-separated string")


class Settings(BaseSettings):
    """Runtime settings loaded from environment variables / .env."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    APP_NAME: str = "Telegram Lottery Bot"
    APP_ENV: str = "development"
    LOG_LEVEL: str = "INFO"
    HOST: str = "0.0.0.0"
    PORT: int = 8000

    DATABASE_URL: str = "sqlite:///./lottery_dev.db"

    TELEGRAM_BOT_TOKEN: Optional[str] = None
    BOT_MODE: Literal["polling", "webhook", "disabled"] = "polling"
    TELEGRAM_ANNOUNCEMENT_CHANNEL_ID: Optional[str] = None
    TELEGRAM_WEBHOOK_URL: Optional[str] = None
    RENDER_EXTERNAL_URL: Optional[str] = None
    TELEGRAM_WEBHOOK_SECRET: Optional[str] = None

    SMS_WEBHOOK_TOKEN: Optional[str] = None
    ALLOWED_SMS_SENDERS: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["127"]
    )
    ALLOWED_SMS_SIMS: Annotated[list[str], NoDecode] = Field(default_factory=list)
    TELEBIRR_MERCHANT_PHONE: str = "0911000000"
    TELEBIRR_MERCHANT_NAME: str = "Merchant Name"
    TELEBIRR_EXPECTED_RECEIVER_NAME: Optional[str] = None
    SMS_TIMEZONE_OFFSET_HOURS: int = 3

    ADMIN_IDS: Annotated[list[int], NoDecode] = Field(default_factory=list)
    ADMIN_API_KEY: Optional[str] = None
    WINNER_HASH_SALT: str = "dev-winner-salt-change-me"

    DEFAULT_LOTTERY_CAPACITY: int = 25
    DEFAULT_MAX_TICKETS_PER_USER: Optional[int] = 1
    MAX_PENDING_ORDERS_PER_USER: int = 2
    ORDER_EXPIRY_MINUTES: int = 10
    ADMIN_REVIEW_EXPIRY_MINUTES: int = 120
    LATE_PAYMENT_RECLAIM_MINUTES: int = 60
    SEED_DEMO_LOTTERY: bool = False

    @field_validator(
        "TELEGRAM_BOT_TOKEN",
        "TELEGRAM_ANNOUNCEMENT_CHANNEL_ID",
        "TELEGRAM_WEBHOOK_URL",
        "RENDER_EXTERNAL_URL",
        "TELEGRAM_WEBHOOK_SECRET",
        "SMS_WEBHOOK_TOKEN",
        "TELEBIRR_EXPECTED_RECEIVER_NAME",
        "ADMIN_API_KEY",
        mode="before",
    )
    @classmethod
    def _empty_str_to_none(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            return None
        return value.strip() if isinstance(value, str) else value

    @field_validator("DEFAULT_MAX_TICKETS_PER_USER", mode="before")
    @classmethod
    def _parse_optional_positive_int(cls, value: Any) -> Any:
        if value is None:
            return None
        if isinstance(value, str) and not value.strip():
            return None
        parsed = int(value)
        if parsed < 1:
            raise ValueError("DEFAULT_MAX_TICKETS_PER_USER must be >= 1")
        return parsed

    @field_validator("DATABASE_URL", mode="before")
    @classmethod
    def _normalize_database_url(cls, value: Any) -> str:
        raw = str(value).strip()
        if raw.startswith("postgres://"):
            return "postgresql+psycopg://" + raw[len("postgres://") :]
        if raw.startswith("postgresql://"):
            return "postgresql+psycopg://" + raw[len("postgresql://") :]
        return raw

    @field_validator("ADMIN_IDS", mode="before")
    @classmethod
    def _parse_admin_ids(cls, value: Any) -> list[int]:
        if value is None or value == "":
            return []
        if isinstance(value, int):
            return [value]
        if isinstance(value, list):
            return [int(item) for item in value]
        if isinstance(value, str):
            text = value.strip()
            if not text:
                return []
            if text.startswith("["):
                parsed = json.loads(text)
                if not isinstance(parsed, list):
                    raise ValueError("ADMIN_IDS JSON value must be a list")
                return [int(item) for item in parsed]
            return [int(part.strip()) for part in text.split(",") if part.strip()]
        raise ValueError("ADMIN_IDS must be a list or comma-separated integers")

    @field_validator("ALLOWED_SMS_SENDERS", "ALLOWED_SMS_SIMS", mode="before")
    @classmethod
    def _parse_string_lists(cls, value: Any) -> list[str]:
        return _parse_str_list(value)

    @field_validator("DEFAULT_LOTTERY_CAPACITY")
    @classmethod
    def _validate_capacity(cls, value: int) -> int:
        if value < 1:
            raise ValueError("DEFAULT_LOTTERY_CAPACITY must be >= 1")
        return value

    @field_validator(
        "MAX_PENDING_ORDERS_PER_USER",
        "ORDER_EXPIRY_MINUTES",
        "ADMIN_REVIEW_EXPIRY_MINUTES",
    )
    @classmethod
    def _validate_positive_limits(cls, value: int) -> int:
        if value < 1:
            raise ValueError("Limit/expiry settings must be >= 1")
        return value

    @field_validator("LATE_PAYMENT_RECLAIM_MINUTES")
    @classmethod
    def _validate_reclaim_window(cls, value: int) -> int:
        if value < 0:
            raise ValueError("LATE_PAYMENT_RECLAIM_MINUTES must be >= 0")
        return value

    @model_validator(mode="after")
    def _validate_bot_configuration(self) -> "Settings":
        if self.BOT_MODE != "disabled" and not self.TELEGRAM_BOT_TOKEN:
            raise ValueError(
                "TELEGRAM_BOT_TOKEN is required when BOT_MODE is 'polling' or 'webhook'"
            )
        if self.BOT_MODE == "webhook" and not self.TELEGRAM_WEBHOOK_URL:
            if self.RENDER_EXTERNAL_URL:
                self.TELEGRAM_WEBHOOK_URL = self.RENDER_EXTERNAL_URL
            else:
                raise ValueError(
                    "TELEGRAM_WEBHOOK_URL is required when BOT_MODE is 'webhook'"
                )
        return self

    def redacted_secrets(self) -> list[str]:
        """Return configured secret strings that must never appear in logs."""
        candidates = [
            self.TELEGRAM_BOT_TOKEN,
            self.ADMIN_API_KEY,
            self.TELEGRAM_WEBHOOK_SECRET,
            self.SMS_WEBHOOK_TOKEN,
            self.WINNER_HASH_SALT,
        ]
        return [s for s in candidates if s and len(s) >= 6]


def redact_sensitive_text(text: str, secrets_list: list[str] | None = None) -> str:
    """Strip bot tokens, database passwords, and configured secrets from log output."""
    sanitized = _TELEGRAM_TOKEN_URL_RE.sub(r"\1[REDACTED]", text)
    sanitized = _DB_PASSWORD_RE.sub(r"\1[REDACTED]\3", sanitized)
    for secret in secrets_list or []:
        if secret and secret in sanitized:
            sanitized = sanitized.replace(secret, "[REDACTED]")
    return sanitized


class CredentialRedactingFilter(logging.Filter):
    """Logging filter that scrubs credentials from messages and context payloads."""

    def __init__(self, secrets_list: list[str] | None = None) -> None:
        super().__init__()
        self.secrets_list = secrets_list or []

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
        except Exception:
            rendered = str(record.msg)
        record.msg = redact_sensitive_text(rendered, self.secrets_list)
        record.args = ()

        context = getattr(record, "context", None)
        if context is not None:
            try:
                serialized = json.dumps(context, default=str)
                redacted = redact_sensitive_text(serialized, self.secrets_list)
                record.context = json.loads(redacted)
            except Exception:
                record.context = redact_sensitive_text(str(context), self.secrets_list)
        return True


class StructuredFormatter(logging.Formatter):
    """Single-line JSON log formatter."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": self.formatTime(record, datefmt="%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        context = getattr(record, "context", None)
        if context is not None:
            payload["context"] = context
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False, default=str)


def configure_logging(settings: Settings) -> None:
    """Configure root JSON logging with credential redaction and quiet HTTP client logs."""
    root = logging.getLogger()
    root.setLevel(getattr(logging, settings.LOG_LEVEL.upper(), logging.INFO))

    handler = logging.StreamHandler()
    handler.setFormatter(StructuredFormatter())
    handler.addFilter(CredentialRedactingFilter(settings.redacted_secrets()))

    root.handlers.clear()
    root.addHandler(handler)

    for noisy in ("httpx", "httpcore", "apscheduler"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


@lru_cache
def get_settings() -> Settings:
    """Cached application settings loader."""
    return Settings()
