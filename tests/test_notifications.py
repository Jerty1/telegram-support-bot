from datetime import timedelta
from unittest.mock import AsyncMock

from aiogram.exceptions import (
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramRetryAfter,
)
from aiogram.methods import SendMessage
from sqlalchemy import select

from support_bot.domain import utcnow
from support_bot.models import Notification
from support_bot.notifications import NotificationWorker
from tests.conftest import OPERATOR, USER


async def test_delivery_survives_worker_recreation(database, service, ticket):
    bot = AsyncMock()
    worker = NotificationWorker(database, bot)
    assert await worker.deliver_batch() == 2
    assert bot.send_message.await_count == 2
    replacement = NotificationWorker(database, bot)
    assert await replacement.deliver_batch() == 0
    assert bot.send_message.await_count == 2


async def test_network_failure_retries_without_losing_notification(database):
    async with database.sessions.begin() as session:
        session.add(Notification(recipient_id=USER, text="Важное уведомление"))
    bot = AsyncMock()
    bot.send_message.side_effect = TelegramNetworkError(
        method=SendMessage(chat_id=USER, text="x"), message="offline"
    )
    worker = NotificationWorker(database, bot)
    await worker.deliver_batch()
    async with database.sessions.begin() as session:
        item = await session.scalar(select(Notification))
        assert item.delivered_at is None and item.failed_at is None
        assert item.attempts == 1
        item.next_attempt = utcnow() - timedelta(seconds=1)
    bot.send_message.side_effect = None
    await worker.deliver_batch()
    async with database.sessions() as session:
        item = await session.scalar(select(Notification))
        assert item.delivered_at is not None and item.attempts == 2


async def test_retry_after_preserves_order_for_each_recipient(database):
    async with database.sessions.begin() as session:
        session.add_all(
            [
                Notification(recipient_id=USER, text="Сначала"),
                Notification(recipient_id=USER, text="Потом"),
                Notification(recipient_id=OPERATOR, text="Другой адресат"),
            ]
        )
    bot = AsyncMock()
    bot.send_message.side_effect = [
        TelegramRetryAfter(
            method=SendMessage(chat_id=USER, text="x"), message="Wait", retry_after=60
        ),
        None,
    ]
    worker = NotificationWorker(database, bot)
    assert await worker.deliver_batch() == 2
    assert [call.args[1] for call in bot.send_message.await_args_list] == [
        "Сначала",
        "Другой адресат",
    ]
    assert await worker.deliver_batch() == 0
    async with database.sessions.begin() as session:
        first = await session.scalar(select(Notification).order_by(Notification.id))
        first.next_attempt = utcnow() - timedelta(seconds=1)
    bot.send_message.side_effect = None
    assert await worker.deliver_batch() == 1
    assert await worker.deliver_batch() == 1
    assert bot.send_message.await_args_list[-1].args[1] == "Потом"


async def test_blocked_user_does_not_block_other_recipients(database):
    async with database.sessions.begin() as session:
        session.add_all(
            [
                Notification(recipient_id=USER, text="Клиент"),
                Notification(recipient_id=OPERATOR, text="Оператор"),
            ]
        )
    bot = AsyncMock()
    bot.send_message.side_effect = [
        TelegramForbiddenError(
            method=SendMessage(chat_id=USER, text="x"), message="Blocked"
        ),
        None,
    ]
    await NotificationWorker(database, bot).deliver_batch()
    async with database.sessions() as session:
        rows = list(
            await session.scalars(select(Notification).order_by(Notification.id))
        )
        assert rows[0].failed_at is not None
        assert rows[1].delivered_at is not None


async def test_long_emoji_reply_is_split_into_telegram_safe_notifications(
    database, service, ticket
):
    await service.change_status(OPERATOR, ticket.id, "in_progress")
    await service.reply(OPERATOR, ticket.id, "😀" * 3000)
    async with database.sessions() as session:
        texts = list(await session.scalars(select(Notification.text)))
    assert all(len(text.encode("utf-16-le")) // 2 <= 4096 for text in texts)
    assert sum(text.count("😀") for text in texts) == 3000
