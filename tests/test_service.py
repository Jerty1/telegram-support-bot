import asyncio
from datetime import timedelta

import pytest
from sqlalchemy import func, select

from support_bot.database import Database
from support_bot.domain import (
    AccessDenied,
    DomainError,
    InvalidTransition,
    NotFound,
    utcnow,
)
from support_bot.models import Notification, Ticket, TicketMessage
from support_bot.service import TicketService
from tests.conftest import OPERATOR, OTHER, SECOND_OPERATOR, USER


async def test_create_persists_description_history_and_operator_notifications(
    service, database, ticket
):
    view = await service.view(USER, ticket.id)
    assert view.ticket.status == "new"
    assert view.ticket.priority == "high"
    assert view.ticket.description == "Появляется ошибка 500"
    assert [(item.author_role, item.text) for item in view.messages] == [
        ("user", "Появляется ошибка 500")
    ]
    async with database.sessions() as session:
        rows = list(await session.scalars(select(Notification)))
    assert {row.recipient_id for row in rows} == {OPERATOR, SECOND_OPERATOR}


async def test_complete_conversation_and_status_notifications(
    service, database, ticket
):
    await service.add_user_message(USER, ticket.id, "Ещё детали")
    await service.change_status(OPERATOR, ticket.id, "in_progress")
    await service.reply(OPERATOR, ticket.id, "Исправили, проверьте")
    await service.change_status(SECOND_OPERATOR, ticket.id, "closed")
    view = await service.view(USER, ticket.id)
    assert view.ticket.status == "closed"
    assert view.ticket.closed_at is not None
    assert [item.author_role for item in view.messages] == [
        "user",
        "user",
        "system",
        "operator",
        "system",
    ]
    async with database.sessions() as session:
        texts = list(
            await session.scalars(
                select(Notification.text)
                .where(Notification.recipient_id == USER)
                .order_by(Notification.id)
            )
        )
    assert len(texts) == 3
    assert "new → in_progress" in texts[0]
    assert "Исправили, проверьте" in texts[1]
    assert "in_progress → closed" in texts[2]


async def test_owner_isolation_and_same_error_for_missing_ticket(service, ticket):
    with pytest.raises(NotFound) as foreign:
        await service.view(OTHER, ticket.id)
    with pytest.raises(NotFound) as missing:
        await service.view(OTHER, 99999)
    assert str(foreign.value) == str(missing.value)
    assert (await service.list_mine(OTHER)).total == 0
    assert (await service.list_mine(USER)).total == 1
    with pytest.raises(NotFound):
        await service.add_user_message(OTHER, ticket.id, "Чужое сообщение")
    # Operators can inspect but cannot pose as another ticket's owner.
    with pytest.raises(NotFound):
        await service.add_user_message(OPERATOR, ticket.id, "От имени клиента")


async def test_ordinary_user_cannot_invoke_operator_use_cases(service, ticket):
    with pytest.raises(AccessDenied):
        await service.list_queue(USER)
    with pytest.raises(AccessDenied):
        await service.change_status(USER, ticket.id, "in_progress")
    with pytest.raises(AccessDenied):
        await service.reply(USER, ticket.id, "Поддельный ответ")
    with pytest.raises(AccessDenied):
        await service.statistics(USER, utcnow() - timedelta(days=1), utcnow())


@pytest.mark.parametrize("target", ["closed", "new", "unknown"])
async def test_invalid_transitions_leave_no_partial_writes(
    service, database, ticket, target
):
    async with database.sessions() as session:
        before = await session.scalar(select(func.count()).select_from(Notification))
    with pytest.raises(InvalidTransition):
        await service.change_status(OPERATOR, ticket.id, target)
    view = await service.view(USER, ticket.id)
    assert view.ticket.status == "new"
    assert view.total == 1
    async with database.sessions() as session:
        assert (
            await session.scalar(select(func.count()).select_from(Notification))
            == before
        )


async def test_reply_only_in_progress_and_closed_ticket_is_read_only(service, ticket):
    with pytest.raises(DomainError):
        await service.reply(OPERATOR, ticket.id, "Слишком рано")
    await service.change_status(OPERATOR, ticket.id, "in_progress")
    await service.change_status(OPERATOR, ticket.id, "closed")
    with pytest.raises(DomainError):
        await service.reply(OPERATOR, ticket.id, "Поздно")
    with pytest.raises(DomainError):
        await service.add_user_message(USER, ticket.id, "Поздно")
    with pytest.raises(InvalidTransition):
        await service.change_status(OPERATOR, ticket.id, "in_progress")
    assert (await service.view(USER, ticket.id)).total == 3


async def test_concurrent_operators_cannot_take_ticket_twice(service, ticket):
    results = await asyncio.gather(
        service.change_status(OPERATOR, ticket.id, "in_progress"),
        service.change_status(SECOND_OPERATOR, ticket.id, "in_progress"),
        return_exceptions=True,
    )
    assert sum(isinstance(item, Ticket) for item in results) == 1
    assert sum(isinstance(item, InvalidTransition) for item in results) == 1
    assert (await service.view(USER, ticket.id)).total == 2


async def test_concurrent_reply_and_close_are_serialized(service, ticket):
    await service.change_status(OPERATOR, ticket.id, "in_progress")
    results = await asyncio.gather(
        service.change_status(OPERATOR, ticket.id, "closed"),
        service.reply(SECOND_OPERATOR, ticket.id, "Ответ одновременно с закрытием"),
        return_exceptions=True,
    )
    view = await service.view(USER, ticket.id)
    assert view.ticket.status == "closed"
    assert "closed" in view.messages[-1].text
    assert results[1] is None or isinstance(results[1], DomainError)
    assert view.total == (4 if results[1] is None else 3)


@pytest.mark.parametrize(
    "category,subject,description,priority",
    [
        ("bad", "Тема", "Описание", "normal"),
        ("other", "Тема", "Описание", "urgent"),
        ("other", " ", "Описание", "normal"),
        ("other", "x" * 151, "Описание", "normal"),
        ("other", "Тема", " ", "normal"),
        ("other", "Тема", "x" * 3001, "normal"),
    ],
)
async def test_invalid_creation_does_not_create_any_rows(
    service, database, category, subject, description, priority
):
    with pytest.raises(DomainError):
        await service.create(
            USER, "Имя", None, category, subject, description, priority
        )
    async with database.sessions() as session:
        assert await session.scalar(select(func.count()).select_from(Ticket)) == 0
        assert (
            await session.scalar(select(func.count()).select_from(TicketMessage)) == 0
        )
        assert await session.scalar(select(func.count()).select_from(Notification)) == 0


async def test_filters_and_pagination(service):
    for index in range(7):
        await service.create(
            USER,
            "Имя",
            None,
            "payment" if index < 6 else "other",
            f"Тема {index}",
            "Описание",
        )
    first = await service.list_queue(OPERATOR, category="payment")
    second = await service.list_queue(OPERATOR, category="payment", page=1)
    assert first.total == 6 and len(first.items) == 5
    assert len(second.items) == 1
    assert not {x.id for x in first.items} & {x.id for x in second.items}
    target = first.items[0].id
    await service.change_status(OPERATOR, target, "in_progress")
    await service.change_status(OPERATOR, target, "closed")
    assert (await service.list_queue(OPERATOR)).total == 6
    assert (await service.list_queue(OPERATOR, status="closed")).total == 1
    assert (await service.list_mine(USER, page=999)).page == 1
    with pytest.raises(DomainError):
        await service.list_queue(OPERATOR, status="invalid")
    with pytest.raises(DomainError):
        await service.list_queue(OPERATOR, category="invalid")
    with pytest.raises(DomainError):
        await service.list_mine(USER, page=-1)


async def test_history_pagination(service, ticket):
    for index in range(7):
        await service.add_user_message(USER, ticket.id, f"Дополнение {index}")
    first = await service.view(USER, ticket.id)
    second = await service.view(USER, ticket.id, page=1)
    assert first.total == 8
    assert len(first.messages) == 5 and len(second.messages) == 3
    assert first.messages[-1].id < second.messages[0].id


async def test_statistics_separates_creation_cohort_and_closure_period(
    service, database
):
    old = await service.create(USER, "Имя", None, "other", "Старое", "Описание")
    now = utcnow()
    async with database.sessions.begin() as session:
        row = await session.get(Ticket, old.id)
        row.created_at = now - timedelta(days=30)
    await service.change_status(OPERATOR, old.id, "in_progress")
    await service.change_status(OPERATOR, old.id, "closed")
    await service.create(USER, "Имя", None, "payment", "Новое", "Описание")
    stats = await service.statistics(
        OPERATOR, now - timedelta(days=1), now + timedelta(days=1)
    )
    assert stats == {
        "by_status": {"new": 1},
        "by_category": {"payment": 1},
        "closed_in_period": 1,
    }


async def test_sqlite_survives_engine_restart(tmp_path):
    url = f"sqlite+aiosqlite:///{tmp_path}/restart.db"
    first = Database(url)
    await first.create_schema()
    service = TicketService(first.sessions, frozenset({OPERATOR}))
    ticket = await service.create(USER, "Имя", None, "other", "Тема", "Описание")
    await service.change_status(OPERATOR, ticket.id, "in_progress")
    await service.reply(OPERATOR, ticket.id, "Ответ до перезапуска")
    await first.close()
    second = Database(url)
    await second.create_schema()
    try:
        view = await TicketService(second.sessions, frozenset({OPERATOR})).view(
            USER, ticket.id
        )
        assert view.ticket.status == "in_progress"
        assert view.messages[-1].text == "Ответ до перезапуска"
        async with second.sessions() as session:
            assert (
                await session.scalar(select(func.count()).select_from(Notification))
                == 3
            )
    finally:
        await second.close()
