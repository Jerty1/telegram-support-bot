"""Entry point: python -m support_bot."""

import asyncio
import logging
from contextlib import suppress

from aiogram import Bot, Dispatcher
from aiogram.fsm.storage.memory import MemoryStorage, SimpleEventIsolation
from aiogram.types import BotCommand

from support_bot.config import Settings
from support_bot.database import Database
from support_bot.handlers import build_router
from support_bot.notifications import NotificationWorker
from support_bot.service import TicketService


async def run(settings: Settings) -> None:
    database = Database(settings.database_url)
    bot = Bot(settings.bot_token)
    dispatcher = Dispatcher(
        storage=MemoryStorage(), events_isolation=SimpleEventIsolation()
    )
    worker = None
    try:
        await database.create_schema()
        dispatcher.include_router(build_router())
        await bot.set_my_commands(
            [
                BotCommand(command="new", description="Создать обращение"),
                BotCommand(command="my", description="Мои обращения"),
                BotCommand(command="ticket", description="Открыть: /ticket 123"),
                BotCommand(command="id", description="Мой Telegram ID"),
                BotCommand(command="cancel", description="Отменить ввод"),
                BotCommand(command="help", description="Помощь"),
            ]
        )
        # Preserve pending updates rather than silently dropping user messages.
        await bot.delete_webhook(drop_pending_updates=False)
        service = TicketService(database.sessions, settings.operator_ids)
        worker = asyncio.create_task(NotificationWorker(database, bot).run())
        await dispatcher.start_polling(
            bot,
            service=service,
            close_bot_session=False,
            allowed_updates=dispatcher.resolve_used_update_types(),
        )
    finally:
        if worker is not None:
            worker.cancel()
            with suppress(asyncio.CancelledError):
                await worker
        await dispatcher.storage.close()
        await dispatcher.fsm.events_isolation.close()
        await bot.session.close()
        await database.close()


def main() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    try:
        settings = Settings.from_env()
    except ValueError as error:
        raise SystemExit(str(error)) from None
    try:
        asyncio.run(run(settings))
    except KeyboardInterrupt:
        pass
    except Exception as error:
        # No raw DB URLs, bot URLs, payloads or tokens in startup errors.
        logging.getLogger(__name__).error(
            "Startup/runtime failure: %s. Проверьте конфигурацию, БД и сеть.",
            type(error).__name__,
        )
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
