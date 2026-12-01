"""Shared domain rules, independent of Telegram handlers."""

from datetime import datetime, timezone

CATEGORIES = {
    "technical": "Техническая проблема",
    "payment": "Оплата",
    "other": "Другое",
}
PRIORITIES = {"low": "Низкий", "normal": "Обычный", "high": "Высокий"}
STATUSES = {"new": "Новое", "in_progress": "В работе", "closed": "Закрыто"}
TRANSITIONS = {"new": "in_progress", "in_progress": "closed"}
PAGE_SIZE = 5
MAX_SUBJECT = 150
MAX_TEXT = 3000


class DomainError(Exception):
    """An expected error safe to show to the user."""


class AccessDenied(DomainError):
    pass


class NotFound(DomainError):
    pass


class InvalidTransition(DomainError):
    pass


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def valid_text(value: str, maximum: int, label: str) -> str:
    value = value.strip()
    if not value or len(value) > maximum:
        raise DomainError(f"{label}: от 1 до {maximum} символов.")
    return value
