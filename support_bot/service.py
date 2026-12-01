"""Transactional use cases. Authorization is enforced here, not just in buttons."""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import case, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from support_bot.domain import (
    CATEGORIES,
    MAX_SUBJECT,
    MAX_TEXT,
    PAGE_SIZE,
    PRIORITIES,
    STATUSES,
    TRANSITIONS,
    AccessDenied,
    DomainError,
    InvalidTransition,
    NotFound,
    utcnow,
    valid_text,
)
from support_bot.models import Notification, Ticket, TicketMessage


@dataclass
class TicketPage:
    items: list[Ticket]
    total: int
    page: int


@dataclass
class TicketView:
    ticket: Ticket
    messages: list[TicketMessage]
    total: int
    page: int


class TicketService:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        operator_ids: frozenset[int],
    ):
        self.sessions = sessions
        self.operator_ids = operator_ids

    def is_operator(self, actor_id: int) -> bool:
        return actor_id in self.operator_ids

    def require_operator(self, actor_id: int) -> None:
        if not self.is_operator(actor_id):
            raise AccessDenied("Это действие доступно только оператору.")

    @staticmethod
    def _page(page: int, total: int) -> int:
        if page < 0:
            raise DomainError("Некорректный номер страницы.")
        return min(page, max(0, (total - 1) // PAGE_SIZE))

    @staticmethod
    def _enqueue(session: AsyncSession, recipient_id: int, text: str) -> None:
        for index in range(0, len(text), 1900):
            session.add(
                Notification(recipient_id=recipient_id, text=text[index : index + 1900])
            )

    async def create(
        self,
        user_id: int,
        name: str,
        username: str | None,
        category: str,
        subject: str,
        description: str,
        priority: str = "normal",
    ) -> Ticket:
        if user_id <= 0:
            raise DomainError("Некорректный Telegram ID.")
        if category not in CATEGORIES or priority not in PRIORITIES:
            raise DomainError("Выберите категорию и приоритет кнопками.")
        subject = valid_text(subject, MAX_SUBJECT, "Тема")
        description = valid_text(description, MAX_TEXT, "Описание")
        async with self.sessions.begin() as session:
            ticket = Ticket(
                user_telegram_id=user_id,
                user_name=name[:256],
                user_username=username,
                category=category,
                subject=subject,
                description=description,
                priority=priority,
                status="new",
            )
            session.add(ticket)
            await session.flush()
            session.add(
                TicketMessage(
                    ticket_id=ticket.id,
                    author_telegram_id=user_id,
                    author_role="user",
                    text=description,
                )
            )
            for operator_id in sorted(self.operator_ids):
                self._enqueue(
                    session,
                    operator_id,
                    f"Новое обращение #{ticket.id}: {subject}\n"
                    f"Категория: {CATEGORIES[category]}\n"
                    f"Приоритет: {priority}\nОткрыть: /ticket {ticket.id}",
                )
        return ticket

    async def _ticket(
        self,
        session: AsyncSession,
        actor_id: int,
        ticket_id: int,
        *,
        write: bool = False,
        owner_only: bool = False,
    ) -> Ticket:
        conditions = [Ticket.id == ticket_id]
        if owner_only or not self.is_operator(actor_id):
            conditions.append(Ticket.user_telegram_id == actor_id)
        if write:
            # A write lock works both in SQLite and PostgreSQL and lasts until
            # commit. Every mutation locks the ticket first, so replies and
            # status changes cannot pass each other with stale status checks.
            await session.execute(
                update(Ticket).where(*conditions).values(updated_at=Ticket.updated_at)
            )
        ticket = await session.scalar(select(Ticket).where(*conditions))
        if ticket is None:
            # Do not reveal whether someone else's ticket exists.
            raise NotFound("Обращение не найдено или недоступно.")
        return ticket

    async def view(self, actor_id: int, ticket_id: int, page: int = 0) -> TicketView:
        async with self.sessions() as session:
            ticket = await self._ticket(session, actor_id, ticket_id)
            condition = TicketMessage.ticket_id == ticket_id
            total = await session.scalar(
                select(func.count()).select_from(TicketMessage).where(condition)
            )
            page = self._page(page, total)
            messages = list(
                await session.scalars(
                    select(TicketMessage)
                    .where(condition)
                    .order_by(TicketMessage.id)
                    .offset(page * PAGE_SIZE)
                    .limit(PAGE_SIZE)
                )
            )
            return TicketView(ticket, messages, total, page)

    async def list_mine(self, actor_id: int, page: int = 0) -> TicketPage:
        return await self._list([Ticket.user_telegram_id == actor_id], page)

    async def list_queue(
        self,
        actor_id: int,
        status: str = "active",
        category: str = "all",
        page: int = 0,
    ) -> TicketPage:
        self.require_operator(actor_id)
        if status not in {"active", "all", *STATUSES}:
            raise DomainError("Неизвестный статус фильтра.")
        if category not in {"all", *CATEGORIES}:
            raise DomainError("Неизвестная категория фильтра.")
        conditions = []
        if status == "active":
            conditions.append(Ticket.status.in_(["new", "in_progress"]))
        elif status != "all":
            conditions.append(Ticket.status == status)
        if category != "all":
            conditions.append(Ticket.category == category)
        return await self._list(conditions, page)

    async def _list(self, conditions: list, page: int) -> TicketPage:
        async with self.sessions() as session:
            total = await session.scalar(
                select(func.count()).select_from(Ticket).where(*conditions)
            )
            page = self._page(page, total)
            priority_order = case(
                (Ticket.priority == "high", 0),
                (Ticket.priority == "normal", 1),
                else_=2,
            )
            rows = await session.scalars(
                select(Ticket)
                .where(*conditions)
                .order_by(priority_order, Ticket.created_at.desc(), Ticket.id.desc())
                .offset(page * PAGE_SIZE)
                .limit(PAGE_SIZE)
            )
            return TicketPage(list(rows), total, page)

    async def change_status(self, actor_id: int, ticket_id: int, target: str) -> Ticket:
        self.require_operator(actor_id)
        async with self.sessions.begin() as session:
            ticket = await self._ticket(session, actor_id, ticket_id, write=True)
            if TRANSITIONS.get(ticket.status) != target:
                raise InvalidTransition(
                    f"Переход {ticket.status} → {target} запрещён. "
                    "Допустимо: new → in_progress → closed."
                )
            previous = ticket.status
            ticket.status = target
            ticket.updated_at = utcnow()
            if target == "closed":
                ticket.closed_at = ticket.updated_at
            text = f"Статус изменён: {previous} → {target}."
            session.add(
                TicketMessage(
                    ticket_id=ticket.id,
                    author_telegram_id=actor_id,
                    author_role="system",
                    text=text,
                )
            )
            self._enqueue(
                session,
                ticket.user_telegram_id,
                f"Обращение #{ticket.id}: {ticket.subject}\n{text}\n"
                f"История: /ticket {ticket.id}",
            )
        return ticket

    async def add_user_message(self, actor_id: int, ticket_id: int, text: str) -> None:
        text = valid_text(text, MAX_TEXT, "Сообщение")
        async with self.sessions.begin() as session:
            ticket = await self._ticket(
                session, actor_id, ticket_id, write=True, owner_only=True
            )
            if ticket.status == "closed":
                raise DomainError("Обращение закрыто. Создайте новое через /new.")
            ticket.updated_at = utcnow()
            session.add(
                TicketMessage(
                    ticket_id=ticket_id,
                    author_telegram_id=actor_id,
                    author_role="user",
                    text=text,
                )
            )
            for operator_id in sorted(self.operator_ids):
                self._enqueue(
                    session,
                    operator_id,
                    f"Пользователь дополнил обращение #{ticket.id}\n\n{text}\n\n"
                    f"Открыть: /ticket {ticket.id}",
                )

    async def reply(self, actor_id: int, ticket_id: int, text: str) -> None:
        self.require_operator(actor_id)
        text = valid_text(text, MAX_TEXT, "Ответ")
        async with self.sessions.begin() as session:
            ticket = await self._ticket(session, actor_id, ticket_id, write=True)
            if ticket.status != "in_progress":
                raise DomainError("Для ответа обращение должно быть в работе.")
            ticket.updated_at = utcnow()
            session.add(
                TicketMessage(
                    ticket_id=ticket_id,
                    author_telegram_id=actor_id,
                    author_role="operator",
                    text=text,
                )
            )
            self._enqueue(
                session,
                ticket.user_telegram_id,
                f"Ответ оператора по обращению #{ticket.id}\n\n{text}\n\n"
                f"История и дополнение: /ticket {ticket.id}",
            )

    async def statistics(self, actor_id: int, start: datetime, end: datetime) -> dict:
        self.require_operator(actor_id)
        if start >= end:
            raise DomainError("Начало периода должно быть раньше конца.")
        async with self.sessions() as session:
            cohort = (Ticket.created_at >= start, Ticket.created_at < end)
            by_status = dict(
                (
                    await session.execute(
                        select(Ticket.status, func.count())
                        .where(*cohort)
                        .group_by(Ticket.status)
                    )
                ).all()
            )
            by_category = dict(
                (
                    await session.execute(
                        select(Ticket.category, func.count())
                        .where(*cohort)
                        .group_by(Ticket.category)
                    )
                ).all()
            )
            closed = await session.scalar(
                select(func.count())
                .select_from(Ticket)
                .where(Ticket.closed_at >= start, Ticket.closed_at < end)
            )
            return {
                "by_status": by_status,
                "by_category": by_category,
                "closed_in_period": closed,
            }
