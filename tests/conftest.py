import os

import pytest_asyncio
from sqlalchemy.engine import make_url

from support_bot.database import Database
from support_bot.service import TicketService

USER = 1_000_000_001
OTHER = 1_000_000_002
OPERATOR = 5_000_000_001
SECOND_OPERATOR = 5_000_000_002


@pytest_asyncio.fixture
async def database(tmp_path):
    # The optional PostgreSQL URL must point to a dedicated EMPTY test database.
    # Unique tables are created/dropped by CI between isolated test cases.
    url = os.getenv("TEST_DATABASE_URL")
    if url:
        if not (make_url(url).database or "").endswith("_test"):
            raise ValueError("TEST_DATABASE_URL must name a database ending in _test")
        from support_bot.models import Base

        db = Database(url)
        async with db.engine.begin() as connection:
            await connection.run_sync(Base.metadata.drop_all)
    else:
        db = Database(f"sqlite+aiosqlite:///{tmp_path}/test.db")
    await db.create_schema()
    yield db
    await db.close()


@pytest_asyncio.fixture
async def service(database):
    return TicketService(database.sessions, frozenset({OPERATOR, SECOND_OPERATOR}))


@pytest_asyncio.fixture
async def ticket(service):
    return await service.create(
        USER,
        "Тестовый пользователь",
        "test_user",
        "technical",
        "Не открывается приложение",
        "Появляется ошибка 500",
        "high",
    )
