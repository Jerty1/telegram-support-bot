"""Telegram command suggestions for customers and operator chats."""

import logging

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import BotCommand, BotCommandScopeChat

logger = logging.getLogger(__name__)

SHARED_COMMANDS = [
    BotCommand(command="ticket", description="Открыть обращение по номеру"),
    BotCommand(command="cancel", description="Отменить ввод"),
    BotCommand(command="help", description="Помощь"),
]
USER_COMMANDS = [
    BotCommand(command="new", description="Создать обращение"),
    BotCommand(command="my", description="Мои обращения"),
    *SHARED_COMMANDS,
]
OPERATOR_COMMANDS = [
    BotCommand(command="queue", description="Очередь обращений"),
    BotCommand(command="stats", description="Статистика обращений"),
    *SHARED_COMMANDS,
]


async def sync_chat_commands(bot: Bot, chat_id: int, *, operator: bool) -> None:
    scope = BotCommandScopeChat(chat_id=chat_id)
    try:
        if operator:
            await bot.set_my_commands(OPERATOR_COMMANDS, scope=scope)
        else:
            await bot.delete_my_commands(scope=scope)
    except TelegramAPIError as error:
        # A newly configured operator may not have opened a chat yet.
        logger.warning("Could not sync chat commands: %s", type(error).__name__)
