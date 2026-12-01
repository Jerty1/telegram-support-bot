# Архитектура и принятые решения

## Поток обработки

Telegram update → aiogram Router → FSM / handler → TicketService → SQLAlchemy → БД.
Ответы и изменения статусов в одной транзакции создают записи Notification.
Отдельная задача NotificationWorker читает очередь и вызывает Telegram Bot API.

Разделение сохраняет бизнес-правила независимыми от кнопок: даже поддельный
callback или прямой вызов сервиса не обходит проверку прав.

## Модель данных

```mermaid
erDiagram
    TICKET ||--|{ TICKET_MESSAGE : contains
    TICKET {
        integer id PK
        bigint user_telegram_id
        string user_name
        string user_username
        string category
        string priority
        string subject
        text description
        string status
        datetime created_at
        datetime updated_at
        datetime closed_at
    }
    TICKET_MESSAGE {
        integer id PK
        integer ticket_id FK
        bigint author_telegram_id
        string author_role
        text text
        datetime created_at
    }
    NOTIFICATION {
        integer id PK
        bigint recipient_id
        text text
        integer attempts
        datetime created_at
        datetime next_attempt
        datetime delivered_at
        datetime failed_at
    }
```

Telegram ID хранятся как BIGINT: 32-битного integer для них недостаточно.
Номер обращения — отдельный integer primary key. Создание сохраняет исходное
описание в Ticket и первое сообщение в TicketMessage. Системные записи
фиксируют переходы статусов и ID оператора, выполнившего переход.
Notification содержит готовый текст и адресата: доставка не зависит от
дальнейших изменений обращения. Отдельная связь с обращением для worker не нужна.

CHECK-ограничения защищают допустимые значения статуса, категории и приоритета,
а также длины текста. Внешний ключ защищает сообщения от отсутствующего Ticket.
Индексы поддерживают выборки по владельцу, очереди, истории и времени повтора.
В SQLite явно включён `foreign_keys`.

## Права и состояния

| Действие | Пользователь | Оператор |
| --- | --- | --- |
| Создать обращение | Да | Да, от своего имени |
| Список `/my` | Только свои | Только свои |
| Читать карточку | Только свою | Любую |
| Дополнить от имени пользователя | Только свою открытую | Только свою открытую |
| Просматривать очередь, фильтры, статистику | Нет | Да |
| Ответить как оператор | Нет | Только `in_progress` |
| Изменить статус | Нет | Только следующий шаг |

Несуществующее и чужое обращение дают пользователю одинаковый ответ.
Статус `new` нельзя закрыть, `closed` нельзя открыть заново. Изменение
`new → in_progress` не закрепляет обращение за конкретным оператором:
любой настроенный оператор может продолжить работу, как допускает задание.

## Транзакции и конкуренция

Каждая операция получает отдельную AsyncSession. Все изменения Ticket сначала
выполняют условный `UPDATE updated_at = updated_at` в той же транзакции.
Он блокирует строку в PostgreSQL и получает блокировку записи SQLite.
Проверка текущего статуса выполняется после получения блокировки.

Таким образом, два оператора не могут успешно выполнить один и тот же переход,
а ответ и закрытие упорядочиваются: ответ либо сохраняется до закрытия, либо
отклоняется после него. Запись TicketMessage и Notification коммитятся вместе
с изменением Ticket; ошибка откатывает всё.

SQLite использует `busy_timeout=30000`. PostgreSQL подходит для большей нагрузки;
глобальная блокировка записи SQLite — допустимый компромисс для небольшого бота.

SimpleEventIsolation последовательно обрабатывает обновления одного пользователя
в FSM. Повторный клик подтверждения после очистки состояния не создаёт второе
обращение. Глобальной защиты от повторной доставки любых Telegram updates при
аварии нет; для неё нужны сохранённые update_id и идемпотентные команды.

## Доставка уведомлений

Outbox хранится в той же БД. Worker запускается один раз в процессе, после
перезапуска продолжает недоставленные записи. Для каждого получателя отправляет
более ранние события раньше поздних, сохраняя порядок при сетевых ошибках.

- Успех: `delivered_at`.
- Сетевая ошибка / 5xx: экспоненциальная задержка до 300 секунд.
- Flood control: задержка `retry_after + 1`.
- Forbidden / BadRequest: `failed_at`; ошибка не останавливает остальных адресатов.

Сбой после успешного sendMessage, но до коммита delivered_at, может привести к
повтору. Telegram не предоставляет idempotency key для sendMessage, поэтому
обещать exactly once нельзя. Удалять записи очереди автоматически бот не будет.
Длинный текст делится на записи не более 1900 Unicode code points; это
помещается в лимит 4096 UTF-16 единиц даже при emoji.

## Технический стек

Python 3.10+, aiogram 3, SQLAlchemy 2 async, aiosqlite / asyncpg, python-dotenv.
PostgreSQL 17 для Compose. pytest / pytest-asyncio для тестов, Ruff для стиля.
Зависимости приложения зафиксированы в pyproject.toml; тестовые инструменты
ограничены совместимыми диапазонами. Полный набор зависимостей для проверок зафиксирован в requirements.lock
с разрешением совместимости для Python 3.10; он также проверяется на Python 3.12.

Официальная документация:

- https://docs.aiogram.dev/en/latest/dispatcher/finite_state_machine/index.html
- https://docs.aiogram.dev/en/latest/dispatcher/long_polling.html
- https://docs.sqlalchemy.org/en/20/orm/extensions/asyncio.html
- https://core.telegram.org/bots/api#sendmessage
