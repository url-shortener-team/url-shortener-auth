# PostgreSQL и ORM-модели

Реализованы `DatabaseSettings`, асинхронный engine SQLAlchemy с драйвером
asyncpg, фабрика сессий, три ORM-модели и миграция Alembic в схеме `auth`.
Реализован [асинхронный UoW](unit-of-work.md) с явным commit и rollback.
Репозитории доступны как `uow.users`, `uow.api_keys` и `uow.refresh_tokens`;
[их методы](repositories.md) используют общую сессию UoW.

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
`search_path` фиксирован как `public`; таблицы моделей используют явную
схему `auth`. Это также обеспечивает корректное отражение внешних ключей
в Alembic независимо от настроек пути поиска у роли и БД.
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

## Общая база моделей

[Base](../src/db/models/base.py) задаёт общую metadata со схемой `auth`
и имена ограничений и индексов. Модели наследуют два обязательных поля:

| Поле | PostgreSQL | Заполнение |
| --- | --- | --- |
| `id` | `UUID`, первичный ключ | `uuid4()` при INSERT через SQLAlchemy, если ID не передан явно |
| `created_at` | `TIMESTAMPTZ` | `now()` на стороне PostgreSQL |

Все временные поля используют `DateTime(timezone=True)`. Соединение
настроено на UTC; передаваемые приложением даты должны содержать timezone.
У UUID нет серверного default: при INSERT в обход SQLAlchemy ID задаётся явно.

`__init__.py` пакета моделей остаётся пустым. При сборке metadata для
миграций [env.py](../migrations/env.py) импортирует модули всех трёх моделей,
чтобы зарегистрировать их таблицы в `Base.metadata`.

## Пользователи

[User](../src/db/models/user.py) описывает таблицу `auth.users`.
Кроме общих `id` и `created_at`, она содержит:

| Поле | PostgreSQL | Ограничения |
| --- | --- | --- |
| `username` | `VARCHAR(64)` | Обязательно; уникально без учёта регистра |
| `password_hash` | `TEXT` | Может быть `NULL` для GitHub-аккаунта |
| `github_user_id` | `BIGINT` | Уникально; может быть `NULL` для парольного аккаунта |

Уникальный индекс `uq_users_username_ci` построен по `lower(username)`.
Исходное написание сохраняется: после создания `Alice` PostgreSQL отклонит
`alice`, в том числе при конкурентных INSERT. Репозиторий поиска по имени
использует такое же сравнение на стороне PostgreSQL.

Проверка `ck_users_credentials_required` требует хотя бы один способ входа:
`password_hash IS NOT NULL OR github_user_id IS NOT NULL`. Оба поля могут
быть заполнены; аккаунт с обоими `NULL` сохранить нельзя.
Уникальность `github_user_id` допускает несколько пользователей с `NULL`.

По согласованному решению новые GitHub-аккаунты получают служебный username
`github:<числовой GitHub ID>` и password_hash=NULL. Двоеточие запрещено
CredentialsRequest парольной регистрации: например, `12345` и `github:12345`
относятся к разным пространствам имён. Поля модели и ограничения БД менять
не требуется. Конкурентный первый вход разрешает атомарный UPSERT репозитория
по уникальному github_user_id; пользователь и Refresh Token сохраняются
одной транзакцией. Операция не объединяет аккаунты по username или email.

## API Keys и Refresh Tokens

| Модель | Таблица | Поля сверх `id` и `created_at` |
| --- | --- | --- |
| [ApiKey](../src/db/models/api_key.py) | `auth.api_keys` | `user_id UUID`, `name TEXT`, `key_hash TEXT`, `revoked_at TIMESTAMPTZ NULL` |
| [RefreshToken](../src/db/models/refresh_token.py) | `auth.refresh_tokens` | `user_id UUID`, `token_hash TEXT`, `expires_at TIMESTAMPTZ`, `revoked_at TIMESTAMPTZ NULL` |

Все поля обязательны, кроме `revoked_at`. Ссылки `user_id` направлены
на `auth.users.id` и имеют отдельные индексы. Несуществующий владелец
не допускается; каскадное удаление не задано, PostgreSQL использует
`NO ACTION`. Хеши уникальны в пределах соответствующей таблицы.

Колонок для исходных паролей, API Keys и Refresh Tokens нет. Вычисление хешей,
выпуск и проверка токенов реализуются позднее в бизнес-сервисах;
репозитории уже принимают хеши и фиксируют `revoked_at` без удаления записей.
`expires_at` задаётся явно: бизнес-правило о семи днях
не закреплено в default колонки. Само истечение срока не удаляет запись.

Выбор `TEXT` для хешей и имени ключа, индексы владельцев, уникальность хешей,
способ генерации UUID и отсутствие каскадного удаления — решения реализации,
а не дополнительные требования исходного ТЗ.

## Ресурсы и границы текущей части

UoW закрывает сессию при выходе из асинхронного контекста, предварительно
откатывая незавершённую транзакцию. Доступ к сессии не является публичным API
сервисов; для операций используются три репозитория открытого UoW.
Владелец engine должен вызвать `await engine.dispose()` при завершении работы.
В HTTP-запросах этим владеет обычная зависимость `UOWDep`:
создаёт engine, выдаёт уже открытый UoW и освобождает engine в `finally`.
Пул принадлежит одному запросу. БД не подключается через `lifespan`.
PostgreSQL и его настройки — обязательные компоненты Auth Service.

Настройки БД и фабрики не используют глобальную ORM-сессию.
Объявление моделей не создаёт схему и таблицы в рабочей БД. Приложение
не вызывает `create_all`; таблицы создаются командой `alembic upgrade head`.
Применение, откат и создание новых ревизий описаны в
[документации миграций](migrations.md).

## Тесты

```bash
uv run --locked pytest tests/test_database.py
```

Эти тесты не требуют сервера PostgreSQL. Они проверяют валидацию настроек,
приоритет источников, маскирование пароля, обработку спецсимволов в URL
и независимость создаваемых сессий.

Модели проверяются на настоящей PostgreSQL 16: UUID и UTC, уникальность
username и GitHub ID, конкурентные INSERT, допустимые способы входа,
внешние ключи, уникальность хешей и сохранение временных полей.
Запуск этих тестов описан в [инструкции разработки](development.md#тесты-postgresql).
Тестовая fixture создаёт отдельную БД для каждого теста и применяет Alembic.
Таким образом ограничения проверяются на результате настоящей миграции.
