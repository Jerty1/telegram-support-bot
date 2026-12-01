from datetime import datetime, timezone

import pytest
from aiogram import Bot, Dispatcher
from aiogram.client.default import Default
from aiogram.client.session.base import BaseSession
from aiogram.fsm.storage.memory import MemoryStorage, SimpleEventIsolation
from aiogram.methods import (
    AnswerCallbackQuery,
    DeleteMyCommands,
    GetMe,
    SendMessage,
    SetMyCommands,
)
from aiogram.types import CallbackQuery, Chat, Message, Update, User

from support_bot.handlers import build_router
from tests.conftest import OPERATOR, OTHER, USER

# Syntactically valid placeholder for offline tests; this is not a real token.
TEST_TOKEN = "123456:TEST_ONLY_NOT_A_REAL_TELEGRAM_TOKEN"
BOT_USER = User(
    id=123456, is_bot=True, first_name="Support", username="support_test_bot"
)


class FakeTelegramSession(BaseSession):
    def __init__(self):
        super().__init__()
        self.sent = []
        self.command_scopes = {}

    async def close(self):
        pass

    async def make_request(self, bot, method, timeout=None):
        if isinstance(method, GetMe):
            return BOT_USER
        if isinstance(method, AnswerCallbackQuery):
            return True
        if isinstance(method, SetMyCommands):
            self.command_scopes[method.scope.chat_id] = [
                c.command for c in method.commands
            ]
            return True
        if isinstance(method, DeleteMyCommands):
            self.command_scopes.pop(method.scope.chat_id, None)
            return True
        if isinstance(method, SendMessage):
            assert bot.default.parse_mode is None
            self.sent.append(method)
            return Message(
                message_id=len(self.sent),
                date=datetime.now(timezone.utc),
                chat=Chat(id=method.chat_id, type="private"),
                from_user=BOT_USER,
                text=method.text,
            )
        raise AssertionError(f"Unexpected API method: {type(method).__name__}")

    async def stream_content(self, *args, **kwargs):
        yield b""


@pytest.fixture
async def telegram(service):
    session = FakeTelegramSession()
    bot = Bot(TEST_TOKEN, session=session)
    dispatcher = Dispatcher(
        storage=MemoryStorage(), events_isolation=SimpleEventIsolation()
    )
    dispatcher.include_router(build_router())
    sequence = 0

    async def feed(user_id, text=None, callback=None, chat_type="private"):
        nonlocal sequence
        sequence += 1
        user = User(id=user_id, is_bot=False, first_name="Тест", username="test")
        message = Message(
            message_id=sequence,
            date=datetime.now(timezone.utc),
            chat=Chat(id=user_id, type=chat_type),
            from_user=user if callback is None else BOT_USER,
            text=text if callback is None else "Кнопки",
        )
        if callback:
            update = Update(
                update_id=sequence,
                callback_query=CallbackQuery(
                    id=str(sequence),
                    from_user=user,
                    chat_instance="test",
                    message=message,
                    data=callback,
                ),
            )
        else:
            update = Update(update_id=sequence, message=message)
        before = len(session.sent)
        await dispatcher.feed_update(bot, update, service=service)
        return session.sent[before:]

    yield feed, session
    await dispatcher.storage.close()
    await dispatcher.fsm.events_isolation.close()
    await bot.session.close()


async def test_entire_user_and_operator_flow_via_telegram_updates(telegram, service):
    feed, session = telegram
    await feed(USER, text="/start")
    await feed(USER, callback="menu:new")
    await feed(USER, callback="category:technical")
    await feed(USER, callback="priority:high")
    await feed(USER, text="Не работает вход")
    await feed(USER, text="После ввода пароля возникает ошибка")
    replies = await feed(USER, callback="create:confirm")
    assert "Статус: new" in replies[-1].text
    ticket = (await service.list_mine(USER)).items[0]
    # A repeated confirmation must not create another ticket.
    await feed(USER, callback="create:confirm")
    assert (await service.list_mine(USER)).total == 1
    assert "Не работает вход" in (await feed(USER, text="/my"))[-1].text
    await feed(OPERATOR, text="/queue")
    await feed(OPERATOR, callback=f"view:{ticket.id}:0")
    await feed(OPERATOR, callback=f"status:{ticket.id}:in_progress")
    await feed(OPERATOR, callback=f"write:operator:{ticket.id}")
    await feed(OPERATOR, text="Попробуйте ещё раз, доступ восстановлен")
    await feed(USER, callback=f"write:user:{ticket.id}")
    await feed(USER, text="Спасибо, теперь работает")
    await feed(OPERATOR, callback=f"status:{ticket.id}:closed")
    assert (await service.view(USER, ticket.id)).ticket.status == "closed"
    replies = await feed(USER, text=f"/ticket {ticket.id}")
    assert any("доступ восстановлен" in item.text for item in replies)
    assert all(
        item.parse_mode is None or isinstance(item.parse_mode, Default)
        for item in session.sent
    )


async def test_menus_and_actions_follow_account_roles(telegram, service):
    feed, session = telegram
    session.command_scopes[USER] = ["queue"]
    customer_message = (await feed(USER, text="/start"))[-1]
    operator_message = (await feed(OPERATOR, text="/start"))[-1]
    assert [
        row[0].callback_data for row in customer_message.reply_markup.inline_keyboard
    ] == [
        "menu:new",
        "menu:my",
    ]
    assert (
        operator_message.reply_markup.inline_keyboard[0][0].callback_data
        == "menu:queue"
    )
    assert len(operator_message.reply_markup.inline_keyboard) == 1
    assert "/id" not in customer_message.text
    assert "/id" not in operator_message.text
    assert USER not in session.command_scopes
    assert session.command_scopes[OPERATOR] == [
        "queue",
        "stats",
        "ticket",
        "cancel",
        "help",
    ]
    assert str(USER) in (await feed(USER, text="/id"))[-1].text
    for command in ["/new", "/my"]:
        assert "как оператор" in (await feed(OPERATOR, text=command))[-1].text
    for callback in ["menu:new", "menu:my", "mine:0"]:
        assert "как оператор" in (await feed(OPERATOR, callback=callback))[-1].text
    assert (await service.list_queue(OPERATOR)).total == 0


async def test_forged_operator_callbacks_and_foreign_ticket_do_not_leak_data(
    telegram, service, ticket
):
    feed, _ = telegram
    for command in ["/queue", "/stats"]:
        assert "только оператору" in (await feed(USER, text=command))[-1].text
    for callback in [
        "menu:queue",
        f"status:{ticket.id}:in_progress",
        "queue:active:all:0",
        f"write:operator:{ticket.id}",
    ]:
        assert "оператор" in (await feed(USER, callback=callback))[-1].text
    assert "недоступно" in (await feed(OTHER, text=f"/ticket {ticket.id}"))[-1].text
    assert "недоступно" in (await feed(OTHER, callback=f"view:{ticket.id}:0"))[-1].text
    assert (await service.view(USER, ticket.id)).ticket.status == "new"


async def test_group_messages_are_ignored(telegram):
    feed, session = telegram
    await feed(USER, text="/new", chat_type="group")
    assert session.sent == []


async def test_wizard_validates_input_and_cancel_discards_draft(telegram, service):
    feed, _ = telegram
    await feed(USER, text="/new")
    assert "кнопкой" in (await feed(USER, text="Оплата"))[-1].text
    await feed(USER, callback="category:payment")
    await feed(USER, callback="priority:normal")
    assert "150" in (await feed(USER, text="x" * 151))[-1].text
    await feed(USER, text="Платёж")
    assert "3000" in (await feed(USER, text="x" * 3001))[-1].text
    await feed(USER, text="Описание")
    await feed(USER, text="/cancel")
    await feed(USER, callback="create:confirm")
    assert (await service.list_mine(USER)).total == 0


async def test_old_reply_button_rechecks_current_status(telegram, service, ticket):
    feed, _ = telegram
    await service.change_status(OPERATOR, ticket.id, "in_progress")
    await feed(OPERATOR, callback=f"write:operator:{ticket.id}")
    await service.change_status(OPERATOR, ticket.id, "closed")
    replies = await feed(OPERATOR, text="Ответ из уже открытой формы")
    assert "в работе" in replies[-1].text
    assert (await service.view(USER, ticket.id)).total == 3


async def test_stats_rejects_bad_dates_and_supports_inclusive_period(telegram, ticket):
    feed, _ = telegram
    assert "Формат" in (await feed(OPERATOR, text="/stats вчера сегодня"))[-1].text
    assert (
        "раньше" in (await feed(OPERATOR, text="/stats 2026-12-10 2026-12-01"))[-1].text
    )
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    result = (await feed(OPERATOR, text=f"/stats {today} {today}"))[-1].text
    assert "Новое: 1" in result
    assert "Техническая проблема: 1" in result
