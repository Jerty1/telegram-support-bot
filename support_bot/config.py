"""Validated environment configuration. Secret values are never logged."""

import os
from dataclasses import dataclass, field

from aiogram.utils.token import TokenValidationError, validate_token
from dotenv import load_dotenv
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError


@dataclass(frozen=True)
class Settings:
    bot_token: str = field(repr=False)
    operator_ids: frozenset[int]
    database_url: str = field(default="sqlite+aiosqlite:///data/support.db", repr=False)

    @classmethod
    def from_env(cls) -> "Settings":
        load_dotenv()
        token = os.getenv("BOT_TOKEN", "").strip()
        try:
            validate_token(token)
        except TokenValidationError:
            raise ValueError("Укажите корректный BOT_TOKEN в .env.") from None
        raw_ids = os.getenv("OPERATOR_IDS", "").strip()
        try:
            parts = raw_ids.split(",")
            if not raw_ids or any(not part.strip().isdigit() for part in parts):
                raise ValueError
            operators = frozenset(int(part.strip()) for part in parts)
            if any(uid <= 0 for uid in operators):
                raise ValueError
        except ValueError:
            raise ValueError(
                "OPERATOR_IDS: нужны положительные Telegram ID через запятую."
            ) from None
        url = os.getenv("DATABASE_URL", cls.database_url).strip()
        try:
            driver = make_url(url).drivername
        except ArgumentError:
            raise ValueError("Некорректный DATABASE_URL.") from None
        if driver not in {"sqlite+aiosqlite", "postgresql+asyncpg"}:
            raise ValueError(
                "DATABASE_URL должен использовать sqlite+aiosqlite "
                "или postgresql+asyncpg."
            )
        return cls(token, operators, url)
