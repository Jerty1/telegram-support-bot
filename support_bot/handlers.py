"""Telegram transport: wizard, pagination, operator actions and error handling."""

import logging
from datetime import datetime, timedelta, timezone

from aiogram import BaseMiddleware, Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from support_bot.commands import sync_chat_commands
from support_bot.domain import (
    CATEGORIES,
    MAX_SUBJECT,
    MAX_TEXT,
    PAGE_SIZE,
    PRIORITIES,
    STATUSES,
    AccessDenied,
    DomainError,
    valid_text,
)
from support_bot.service import TicketService
from support_bot.ui import (
    choices,
    history_message,
    keyboard,
    menu,
    ticket_actions,
    ticket_header,
    ticket_list,
)

logger = logging.getLogger(__name__)


class NewTicket(StatesGroup):
    category = State()
    priority = State()
    subject = State()
    description = State()
    confirm = State()


class Compose(StatesGroup):
    text = State()


class ErrorMiddleware(BaseMiddleware):
    async def __call__(self, handler, event, data):
        try:
            return await handler(event, data)
        except DomainError as error:
            text = str(error)
        except TelegramAPIError as error:
            logger.warning("Telegram request failed: %s", type(error).__name__)
            text = "Не удалось отправить ответ. Повторите /my или /queue."
        except Exception as error:
            logger.error("Handler failed: %s", type(error).__name__)
            text = "Временная ошибка. Повторите действие или используйте /cancel."
        try:
            if isinstance(event, CallbackQuery):
                await event.answer()
                if isinstance(event.message, Message):
                    await event.message.answer(text)
            elif isinstance(event, Message):
                await event.answer(text)
        except TelegramAPIError:
            logger.warning("Could not send error response")
        return None


def require_customer(actor_id: int, service: TicketService) -> None:
    if service.is_operator(actor_id):
        raise AccessDenied("Вы вошли как оператор. Откройте очередь через /queue.")


async def start_creation(
    message: Message, state: FSMContext, service: TicketService, actor_id: int
) -> None:
    require_customer(actor_id, service)
    await state.clear()
    await state.set_state(NewTicket.category)
    await message.answer(
        "Выберите категорию обращения. Отмена на любом шаге: /cancel.",
        reply_markup=choices(CATEGORIES, "category"),
    )


async def show_mine(message: Message, actor_id: int, service: TicketService, page=0):
    require_customer(actor_id, service)
    result = await service.list_mine(actor_id, page)
    text, markup = ticket_list(result, "my")
    await message.answer(text, reply_markup=markup)


async def show_queue(
    message: Message,
    actor_id: int,
    service: TicketService,
    status="active",
    category="all",
    page=0,
):
    result = await service.list_queue(actor_id, status, category, page)
    text, markup = ticket_list(result, "queue", status, category)
    await message.answer(text, reply_markup=markup)


async def show_ticket(
    message: Message, actor_id: int, service: TicketService, ticket_id: int, page=0
):
    view = await service.view(actor_id, ticket_id, page)
    operator = service.is_operator(actor_id)
    await message.answer(ticket_header(view, operator))
    # Each stored message is sent separately, safely below Telegram's 4096
    # character limit even with maximal user input and emoji (UTF-16 units).
    for item in view.messages:
        text = history_message(item)
        for chunk in split_text(text):
            await message.answer(chunk)
    pages = max(1, (view.total + PAGE_SIZE - 1) // PAGE_SIZE)
    await message.answer(
        f"История: страница {view.page + 1}/{pages}.",
        reply_markup=ticket_actions(view, actor_id, operator),
    )


def split_text(text: str, limit: int = 1900) -> list[str]:
    """1900 Unicode code points fit 4096 UTF-16 units even with emoji."""
    return [text[index : index + limit] for index in range(0, len(text), limit)]


def positive_int(value: str) -> int:
    try:
        result = int(value)
        if result <= 0 or result > 2**31 - 1:
            raise ValueError
        return result
    except (ValueError, TypeError):
        raise DomainError("Укажите номер обращения: /ticket 123.") from None


def build_router() -> Router:
    router = Router(name="support")
    router.message.filter(F.chat.type == "private")
    router.callback_query.filter(F.message.chat.type == "private")
    router.message.middleware(ErrorMiddleware())
    router.callback_query.middleware(ErrorMiddleware())

    @router.message(CommandStart())
    @router.message(Command("help"))
    async def welcome(
        message: Message, state: FSMContext, service: TicketService, bot: Bot
    ):
        await state.clear()
        operator = service.is_operator(message.from_user.id)
        text = "SupportDesk — служба поддержки\n\n"
        if operator:
            text += (
                "🎀 Откройте очередь, чтобы взять обращение в работу, ответить "
                "пользователю или закрыть тикет.\n\n"
                "/queue — очередь и фильтры\n"
                "/ticket 123 — открыть обращение и историю\n"
                "/stats — статистика за 7 дней\n"
                "/stats 2026-12-01 2026-12-07 — за период включительно (UTC)\n"
                "/cancel — отменить ввод"
            )
        else:
            text += (
                "Нужна помощь? Нажмите «🩷 Создать обращение» и расскажите, "
                "что случилось. Оператор ответит здесь, в чате.\n\n"
                "В разделе «🌸 Мои обращения» можно проверить статус, "
                "прочитать ответ и дополнить открытое обращение."
            )
        await message.answer(text, reply_markup=menu(operator))
        await sync_chat_commands(bot, message.chat.id, operator=operator)

    @router.message(Command("cancel"))
    async def cancel(message: Message, state: FSMContext, service: TicketService):
        await state.clear()
        await message.answer(
            "Ввод отменён. Выберите действие.",
            reply_markup=menu(service.is_operator(message.from_user.id)),
        )

    @router.message(Command("id"))
    async def identify(message: Message):
        await message.answer(f"Ваш Telegram ID: {message.from_user.id}")

    @router.message(Command("new"))
    async def new(message: Message, state: FSMContext, service: TicketService):
        await start_creation(message, state, service, message.from_user.id)

    @router.message(Command("my"))
    async def mine(message: Message, state: FSMContext, service: TicketService):
        await state.clear()
        await show_mine(message, message.from_user.id, service)

    @router.message(Command("queue"))
    async def queue(message: Message, state: FSMContext, service: TicketService):
        service.require_operator(message.from_user.id)
        await state.clear()
        await show_queue(message, message.from_user.id, service)

    @router.message(Command("ticket"))
    async def ticket(
        message: Message,
        command: CommandObject,
        state: FSMContext,
        service: TicketService,
    ):
        ticket_id = positive_int(command.args)
        await state.clear()
        await show_ticket(message, message.from_user.id, service, ticket_id)

    @router.message(Command("stats"))
    async def stats(
        message: Message,
        command: CommandObject,
        state: FSMContext,
        service: TicketService,
    ):
        service.require_operator(message.from_user.id)
        today = datetime.now(timezone.utc).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        start, end = today - timedelta(days=6), today + timedelta(days=1)
        if command.args:
            try:
                left, right = command.args.split()
                start = datetime.strptime(left, "%Y-%m-%d").replace(tzinfo=timezone.utc)
                end = datetime.strptime(right, "%Y-%m-%d").replace(
                    tzinfo=timezone.utc
                ) + timedelta(days=1)
            except (ValueError, OverflowError):
                raise DomainError(
                    "Формат: /stats ГГГГ-ММ-ДД ГГГГ-ММ-ДД, например "
                    "/stats 2026-12-01 2026-12-07."
                ) from None
        result = await service.statistics(message.from_user.id, start, end)
        await state.clear()
        lines = [
            f"Статистика {start:%d.%m.%Y} - {end - timedelta(days=1):%d.%m.%Y}, UTC",
            "\nСозданы за период (по текущему статусу):",
        ]
        for code, label in STATUSES.items():
            lines.append(f"{label}: {result['by_status'].get(code, 0)}")
        lines.append("\nСозданы за период (по категории):")
        for code, label in CATEGORIES.items():
            lines.append(f"{label}: {result['by_category'].get(code, 0)}")
        lines.append(f"\nЗакрыты за период: {result['closed_in_period']}")
        await message.answer("\n".join(lines))

    @router.callback_query(F.data.startswith("menu:"))
    async def navigate(
        callback: CallbackQuery, state: FSMContext, service: TicketService
    ):
        await callback.answer()
        action = callback.data.split(":")[1]
        if action == "new":
            await start_creation(
                callback.message, state, service, callback.from_user.id
            )
        elif action == "my":
            await state.clear()
            await show_mine(callback.message, callback.from_user.id, service)
        elif action == "queue":
            service.require_operator(callback.from_user.id)
            await state.clear()
            await show_queue(callback.message, callback.from_user.id, service)

    @router.callback_query(NewTicket.category, F.data.startswith("category:"))
    async def category(callback: CallbackQuery, state: FSMContext):
        code = callback.data.split(":")[1]
        if code not in CATEGORIES:
            raise DomainError("Выберите категорию кнопкой.")
        await callback.answer()
        await state.update_data(category=code)
        await state.set_state(NewTicket.priority)
        await callback.message.answer(
            "Выберите приоритет.", reply_markup=choices(PRIORITIES, "priority")
        )

    @router.callback_query(NewTicket.priority, F.data.startswith("priority:"))
    async def priority(callback: CallbackQuery, state: FSMContext):
        code = callback.data.split(":")[1]
        if code not in PRIORITIES:
            raise DomainError("Выберите приоритет кнопкой.")
        await callback.answer()
        await state.update_data(priority=code)
        await state.set_state(NewTicket.subject)
        await callback.message.answer(f"Укажите тему (1-{MAX_SUBJECT} символов).")

    @router.message(NewTicket.subject, F.text, ~F.text.startswith("/"))
    async def subject(message: Message, state: FSMContext):
        text = valid_text(message.text, MAX_SUBJECT, "Тема")
        await state.update_data(subject=text)
        await state.set_state(NewTicket.description)
        await message.answer(f"Опишите проблему (1-{MAX_TEXT} символов).")

    @router.message(NewTicket.description, F.text, ~F.text.startswith("/"))
    async def description(message: Message, state: FSMContext):
        text = valid_text(message.text, MAX_TEXT, "Описание")
        await state.update_data(description=text)
        data = await state.get_data()
        await state.set_state(NewTicket.confirm)
        summary = (
            f"Проверьте обращение\nКатегория: {CATEGORIES[data['category']]}\n"
            f"Приоритет: {PRIORITIES[data['priority']]}\nТема: {data['subject']}\n\n"
            f"{text}"
        )
        for chunk in split_text(summary):
            await message.answer(chunk)
        await message.answer(
            "Отправить обращение? Для отмены - /cancel.",
            reply_markup=keyboard([[("💌 Отправить", "create:confirm")]]),
        )

    @router.callback_query(NewTicket.confirm, F.data == "create:confirm")
    async def confirm(
        callback: CallbackQuery, state: FSMContext, service: TicketService
    ):
        await callback.answer()
        data = await state.get_data()
        user = callback.from_user
        require_customer(user.id, service)
        ticket = await service.create(
            user.id,
            user.full_name,
            user.username,
            data["category"],
            data["subject"],
            data["description"],
            data["priority"],
        )
        await state.clear()
        await callback.message.answer(
            f"Обращение #{ticket.id} создано. Статус: new.\n"
            "Ответ и смена статуса придут сообщением в этот чат.",
            reply_markup=keyboard([[("🌸 Открыть обращение", f"view:{ticket.id}:0")]]),
        )

    @router.callback_query(F.data.startswith("mine:"))
    async def mine_page(callback: CallbackQuery, service: TicketService):
        await callback.answer()
        page = int(callback.data.split(":")[1])
        await show_mine(callback.message, callback.from_user.id, service, page)

    @router.callback_query(F.data.startswith("queue:"))
    async def queue_page(callback: CallbackQuery, service: TicketService):
        await callback.answer()
        _, status, category, page = callback.data.split(":")
        await show_queue(
            callback.message,
            callback.from_user.id,
            service,
            status,
            category,
            int(page),
        )

    @router.callback_query(F.data.startswith("view:"))
    async def view(callback: CallbackQuery, state: FSMContext, service: TicketService):
        await callback.answer()
        _, ticket_id, page = callback.data.split(":")
        await state.clear()
        await show_ticket(
            callback.message,
            callback.from_user.id,
            service,
            positive_int(ticket_id),
            int(page),
        )

    @router.callback_query(F.data.startswith("status:"))
    async def status(callback: CallbackQuery, service: TicketService):
        await callback.answer()
        _, ticket_id, target = callback.data.split(":")
        ticket = await service.change_status(
            callback.from_user.id, positive_int(ticket_id), target
        )
        await callback.message.answer(f"Обращение #{ticket.id}: {ticket.status}.")
        await show_ticket(callback.message, callback.from_user.id, service, ticket.id)

    @router.callback_query(F.data.startswith("write:"))
    async def write(callback: CallbackQuery, state: FSMContext, service: TicketService):
        await callback.answer()
        _, role, ticket_id = callback.data.split(":")
        ticket_id = positive_int(ticket_id)
        ticket = (await service.view(callback.from_user.id, ticket_id)).ticket
        if role == "operator":
            service.require_operator(callback.from_user.id)
            if ticket.status != "in_progress":
                raise DomainError("Сначала возьмите обращение в работу.")
        elif role == "user":
            require_customer(callback.from_user.id, service)
            if ticket.user_telegram_id != callback.from_user.id:
                raise AccessDenied("Нельзя дополнить чужое обращение.")
            if ticket.status == "closed":
                raise DomainError("Обращение закрыто. Создайте новое через /new.")
        else:
            raise DomainError("Неизвестное действие.")
        await state.clear()
        await state.set_state(Compose.text)
        await state.update_data(ticket_id=ticket_id, role=role)
        await callback.message.answer(
            f"Напишите сообщение для обращения #{ticket_id} "
            f"(1-{MAX_TEXT} символов). Отмена: /cancel."
        )

    @router.message(Compose.text, F.text, ~F.text.startswith("/"))
    async def send(message: Message, state: FSMContext, service: TicketService):
        data = await state.get_data()
        if data["role"] == "operator":
            await service.reply(message.from_user.id, data["ticket_id"], message.text)
        else:
            require_customer(message.from_user.id, service)
            await service.add_user_message(
                message.from_user.id, data["ticket_id"], message.text
            )
        await state.clear()
        await message.answer(
            "Сообщение сохранено.",
            reply_markup=keyboard(
                [[("🌸 Открыть обращение", f"view:{data['ticket_id']}:0")]]
            ),
        )

    @router.callback_query()
    async def stale_callback(callback: CallbackQuery):
        await callback.answer(
            "Кнопка устарела. Откройте меню через /help.", show_alert=True
        )

    @router.message()
    async def fallback(message: Message, state: FSMContext):
        current = await state.get_state()
        if current in {NewTicket.category.state, NewTicket.priority.state}:
            text = "Выберите вариант кнопкой выше. Отмена: /cancel."
        elif current == NewTicket.confirm.state:
            text = "Нажмите «Отправить» или отмените через /cancel."
        elif current:
            text = "Нужен текст сообщения. Вложения не поддерживаются. Отмена: /cancel."
        else:
            text = "Откройте меню через /help."
        await message.answer(text)

    return router
