"""Single-worker outbox with ordering, retry and restart recovery."""

import asyncio
import logging
from datetime import timedelta

from aiogram import Bot
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramRetryAfter,
    TelegramServerError,
)
from sqlalchemy import exists, select
from sqlalchemy.orm import aliased

from support_bot.database import Database
from support_bot.domain import utcnow
from support_bot.models import Notification

logger = logging.getLogger(__name__)


class NotificationWorker:
    """Run exactly one worker per database (one polling bot instance)."""

    def __init__(self, database: Database, bot: Bot):
        self.database = database
        self.bot = bot

    async def deliver_batch(self) -> int:
        now = utcnow()
        previous = aliased(Notification)
        # Do not deliver a later event to the same person while an earlier
        # event is waiting for retry; otherwise status messages could reorder.
        async with self.database.sessions() as session:
            items = list(
                await session.scalars(
                    select(Notification)
                    .where(
                        Notification.delivered_at.is_(None),
                        Notification.failed_at.is_(None),
                        Notification.next_attempt <= now,
                        ~exists(
                            select(previous.id).where(
                                previous.recipient_id == Notification.recipient_id,
                                previous.id < Notification.id,
                                previous.delivered_at.is_(None),
                                previous.failed_at.is_(None),
                            )
                        ),
                    )
                    .order_by(Notification.id)
                    .limit(30)
                )
            )
        for item in items:
            delay = None
            permanent = False
            try:
                await self.bot.send_message(
                    item.recipient_id, item.text, parse_mode=None
                )
            except TelegramRetryAfter as error:
                delay = error.retry_after + 1
            except (TelegramForbiddenError, TelegramBadRequest):
                permanent = True
            except (TelegramNetworkError, TelegramServerError):
                delay = min(300, 2 ** min(item.attempts + 1, 8))
            async with self.database.sessions.begin() as session:
                stored = await session.get(Notification, item.id)
                stored.attempts += 1
                if permanent:
                    stored.failed_at = utcnow()
                    logger.warning(
                        "Notification %s: permanent delivery failure", item.id
                    )
                elif delay is not None:
                    stored.next_attempt = utcnow() + timedelta(seconds=delay)
                else:
                    stored.delivered_at = utcnow()
        return len(items)

    async def run(self) -> None:
        while True:
            try:
                delivered = await self.deliver_batch()
            except asyncio.CancelledError:
                raise
            except Exception as error:
                # Log class only: DB/HTTP exception details may contain secrets
                # or users' messages. The committed outbox remains retryable.
                logger.error("Outbox iteration failed: %s", type(error).__name__)
                delivered = 0
            await asyncio.sleep(0.1 if delivered else 1)
