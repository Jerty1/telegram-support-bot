"""Plain-text views and inline keyboards. User content is never parsed as HTML."""

from datetime import datetime, timezone

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from support_bot.domain import CATEGORIES, PAGE_SIZE, PRIORITIES, STATUSES
from support_bot.service import TicketPage, TicketView


def keyboard(rows: list[list[tuple[str, str]]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=text, callback_data=data) for text, data in row]
            for row in rows
        ]
    )


def menu(operator: bool) -> InlineKeyboardMarkup:
    if operator:
        return keyboard([[("🎀 Очередь оператора", "menu:queue")]])
    return keyboard(
        [[("🩷 Создать обращение", "menu:new")], [("🌸 Мои обращения", "menu:my")]]
    )


def choices(values: dict[str, str], prefix: str) -> InlineKeyboardMarkup:
    icon = "🌸" if prefix == "category" else "🎀"
    return keyboard(
        [[(f"{icon} {label}", f"{prefix}:{value}")] for value, label in values.items()]
    )


def timestamp(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).strftime("%d.%m.%Y %H:%M UTC")


def _filter_label(label: str, selected: bool) -> str:
    return f"🩷 {label}" if selected else label


def ticket_list(
    result: TicketPage, scope: str, status: str = "active", category: str = "all"
) -> tuple[str, InlineKeyboardMarkup]:
    title = "Мои обращения" if scope == "my" else "Очередь оператора"
    lines = [f"{title}. Всего: {result.total}."]
    rows = []
    for ticket in result.items:
        lines.append(
            f"\n#{ticket.id} · {ticket.subject}\n"
            f"{CATEGORIES[ticket.category]} · {ticket.status} · {ticket.priority}\n"
            f"Создано: {timestamp(ticket.created_at)}"
        )
        rows.append([(f"🌸 Открыть #{ticket.id}", f"view:{ticket.id}:0")])
    if not result.items:
        lines.append("Обращений пока нет.")
    pages = max(1, (result.total + PAGE_SIZE - 1) // PAGE_SIZE)
    lines.append(f"\nСтраница {result.page + 1}/{pages}")
    prefix = "mine" if scope == "my" else f"queue:{status}:{category}"
    navigation = []
    if result.page:
        navigation.append(("← Назад", f"{prefix}:{result.page - 1}"))
    if result.page + 1 < pages:
        navigation.append(("Далее →", f"{prefix}:{result.page + 1}"))
    if navigation:
        rows.append(navigation)
    if scope == "queue":
        lines.insert(1, f"Фильтры: статус={status}, категория={category}")
        status_filters = [
            [("active", "Активные"), ("new", "Новые")],
            [("in_progress", "В работе"), ("closed", "Закрытые")],
            [("all", "Все статусы")],
        ]
        rows.extend(
            [
                (_filter_label(label, status == code), f"queue:{code}:{category}:0")
                for code, label in row
            ]
            for row in status_filters
        )
        category_filters = {**CATEGORIES, "all": "Все категории"}
        rows.extend(
            [(_filter_label(label, category == code), f"queue:{status}:{code}:0")]
            for code, label in category_filters.items()
        )
    return "\n".join(lines), keyboard(rows)


def ticket_header(view: TicketView, operator: bool) -> str:
    ticket = view.ticket
    lines = [
        f"Обращение #{ticket.id}: {ticket.subject}",
        f"Категория: {CATEGORIES[ticket.category]}",
        f"Приоритет: {ticket.priority} ({PRIORITIES[ticket.priority]})",
        f"Статус: {ticket.status} ({STATUSES[ticket.status]})",
        f"Создано: {timestamp(ticket.created_at)}",
        f"Обновлено: {timestamp(ticket.updated_at)}",
    ]
    if operator:
        lines += [
            f"Пользователь: {ticket.user_name}",
            f"Telegram ID: {ticket.user_telegram_id}",
        ]
        if ticket.user_username:
            lines.append(f"Username: @{ticket.user_username}")
    lines.append("Описание и переписка - ниже.")
    return "\n".join(lines)


def history_message(message) -> str:
    label = {"user": "Пользователь", "operator": "Оператор", "system": "Система"}
    return (
        f"{label[message.author_role]} · {timestamp(message.created_at)}\n"
        f"{message.text}"
    )


def ticket_actions(view: TicketView, actor_id: int, operator: bool):
    ticket = view.ticket
    rows = []
    pages = max(1, (view.total + PAGE_SIZE - 1) // PAGE_SIZE)
    navigation = []
    if view.page:
        navigation.append(("← Ранее", f"view:{ticket.id}:{view.page - 1}"))
    if view.page + 1 < pages:
        navigation.append(("Позже →", f"view:{ticket.id}:{view.page + 1}"))
    if navigation:
        rows.append(navigation)
    rows.append([("↻ Обновить", f"view:{ticket.id}:{view.page}")])
    if (
        not operator
        and actor_id == ticket.user_telegram_id
        and ticket.status != "closed"
    ):
        rows.append([("🌸 Дополнить обращение", f"write:user:{ticket.id}")])
    if operator:
        if ticket.status == "new":
            rows.append([("🎀 Взять в работу", f"status:{ticket.id}:in_progress")])
        elif ticket.status == "in_progress":
            rows.append([("💌 Ответить", f"write:operator:{ticket.id}")])
            rows.append([("🔒 Закрыть обращение", f"status:{ticket.id}:closed")])
    return keyboard(rows)
