# Подключение PostgreSQL

Реализована первая часть слоя данных: `DatabaseSettings`, асинхронный engine
SQLAlchemy с драйвером asyncpg и фабрика сессий. ORM-модели, миграции,
репозитории и UoW относятся к следующим частям задачи.

## Настройки

Параметры `POSTGRES_*` описаны в [конфигурации](configuration.md).
Перед проверкой подключения задайте действительные параметры тестовой БД
через окружение или локальный `.env`. Пароль обязателен.

Для локального PostgreSQL по умолчанию используются `localhost:5432`,
база `url_shortener` и пользователь `app`. Адрес `postgres` для внутренней
Docker-сети будет задаваться при настройке Compose.

## Фабрики

В [db/session.py](../src/db/session.py) находятся две функции:

| Функция | Результат |
| --- | --- |
| `create_engine(settings: DatabaseSettings)` | `AsyncEngine` для `postgresql+asyncpg` |
| `create_session_factory(engine: AsyncEngine)` | `async_sessionmaker[AsyncSession]` |

URL собирается через `URL.create`, поэтому спецсимволы в имени пользователя
и пароле не нужно вручную кодировать или подставлять в строку подключения.
Строковое представление URL скрывает пароль. Параметры SQL скрываются
в сообщениях SQLAlchemy через `hide_parameters=True`.

Engine проверяет соединения при получении из пула (`pool_pre_ping=True`).
Таймаут установки соединения asyncpg — 5 секунд; timezone сессии — UTC.
Фабрика создаёт отдельную сессию для каждого вызова с `expire_on_commit=False`.

Создание engine и сессии не устанавливает соединение с сервером.
Оно открывается при запросе соединения или выполнении SQL.
Фабрики не создают таблицы, не запускают миграции и не выполняют commit.

## Проверка соединения

Из корня репозитория, после заполнения параметров тестовой БД:

```bash
PYTHONPATH=src uv run --locked python - <<'PY'
import asyncio

from sqlalchemy import text

from core.config import DatabaseSettings
from db.session import create_engine, create_session_factory


async def check_connection() -> None:
    engine = create_engine(DatabaseSettings())
    try:
        session_factory = create_session_factory(engine)
        async with session_factory() as session:
            print(await session.scalar(text("SELECT 1")))
    finally:
        await engine.dispose()


asyncio.run(check_connection())
PY
```

Успешный результат — `1`. Это техническая проверка подключения;
бизнес-сервисы должны работать с репозиториями через открытый UoW.

## Ресурсы и границы текущей части

Сессии закрываются асинхронным контекстным менеджером.
Владелец engine должен вызвать `await engine.dispose()` при завершении работы.
Подключение пула и UoW к жизненному циклу FastAPI предусмотрено отдельной
частью задачи. Сейчас `create_app` не создаёт engine, поэтому веб-каркас
продолжает запускаться без настроенной или запущенной PostgreSQL.

Настройки БД и фабрики не используют глобальную ORM-сессию.
Схема `auth`, ограничения моделей и миграции появятся в следующих частях;
правила их изоляции описаны в [архитектуре](architecture.md).

## Тесты

```bash
uv run --locked pytest tests/test_database.py
```

Эти тесты не требуют сервера PostgreSQL. Они проверяют валидацию настроек,
приоритет источников, маскирование пароля, обработку спецсимволов в URL
и независимость создаваемых сессий.
