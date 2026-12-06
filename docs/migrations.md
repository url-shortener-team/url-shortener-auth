# Миграции Alembic

Alembic использует существующие `DatabaseSettings` и асинхронный engine
с драйвером asyncpg. Подключение адаптируется через `connection.run_sync`;
после выполнения команды engine освобождается.

## Файлы

| Путь | Назначение |
| --- | --- |
| [alembic.ini](../alembic.ini) | Пути к миграциям и исходникам, настройки логирования |
| [migrations/env.py](../migrations/env.py) | Загрузка моделей, подключение, транзакция и фильтры схем |
| [migrations/script.py.mako](../migrations/script.py.mako) | Шаблон новых ревизий без вводных комментариев и docstring |
| [0001_create_auth_tables.py](../migrations/versions/0001_create_auth_tables.py) | Таблицы пользователей, API Keys и Refresh Tokens с ограничениями и индексами |

В `alembic.ini` нет URL подключения или пароля. Используются переменные
`POSTGRES_*` из окружения и необязательного `.env` в текущем каталоге;
правила загрузки описаны в [конфигурации](configuration.md).

## Применение и проверка

Обычная команда запуска приложения автоматически применяет миграции,
затем запускает HTTP-сервер:

```bash
uv run --locked python src/start.py --reload
```

Тот же скрипт используется Docker-образом. При ошибке миграции сервер
не запускается. Порядок и ограничения описаны в [документации запуска](docker.md).
Для ручного применения и диагностики из корня репозитория:

```bash
uv run --locked alembic upgrade head
uv run --locked alembic current
uv run --locked alembic check
```

На пустой БД `upgrade head` создаёт схему `auth`, таблицу
`auth.alembic_version` и три таблицы приложения. Текущая ревизия — `0001`.
Повторное применение уже установленной ревизии не пересоздаёт таблицы.
Схема подготавливается через `CREATE SCHEMA IF NOT EXISTS` перед выполнением
онлайн-команд, чтобы таблица версий могла создаться при первом запуске.
База данных должна уже существовать, пользователь подключения должен иметь
права на создание схемы и изменение её объектов.

Создание схемы, DDL и запись версии выполняются в одной транзакции.
При ошибке изменения этого запуска откатываются. Команда `check` сравнивает
модели с БД и завершается ошибкой, если нужны новые операции миграции.
`start.py` запускает Alembic до Uvicorn. Импорт приложения и lifespan
не выполняют миграции; `create_all` в приложении не используется.

## Изоляция схемы auth

Metadata моделей явно задаёт `auth`. В `env.py` включены `include_schemas=True`
и два фильтра: `include_name` исключает чужие схемы до отражения таблиц,
а `include_object` исключает чужие таблицы из metadata. Это ограничивает
autogenerate и `check`; таблица версий также находится в `auth`.
Различия типов и серверных default участвуют в сравнении.

Другой сервис может хранить свою таблицу версий с тем же именем, например
`links.alembic_version`: это отдельная история миграций. Ему также нужно
задать собственную `version_table_schema` и ограничить autogenerate своей
схемой. Auth Service не читает и не обновляет версии из других схем,
включая `public.alembic_version`.

Соединения задают `search_path=public`, а таблицы и внешние ключи обращаются
к `auth` явно. Это предотвращает ложные изменения внешних ключей при
отражении, если у роли или БД настроен другой `search_path`.
Наличие `public` в пути поиска не делает её управляемой схемой.

Фильтры не переписывают вручную написанный SQL. При проверке файлов ревизий
нужно убедиться, что операции затрагивают только `auth`.

## Новая ревизия

После изменения ORM-моделей примените имеющиеся миграции к тестовой БД
и создайте новую:

```bash
uv run --locked alembic revision --autogenerate -m "Describe schema change"
uv run --locked ruff check --fix migrations
uv run --locked ruff format migrations
uv run --locked mypy
```

Проверьте сгенерированные `upgrade` и `downgrade`, затем выполните
`upgrade head` и `check` на тестовой БД. Добавляя модель, импортируйте её
модуль в `env.py`, чтобы таблица попала в `Base.metadata`.
Autogenerate требует ручной проверки: в частности, не все изменения CHECK
ограничений распознаются автоматически.

## Откат

Команда отката первоначальной миграции:

```bash
uv run --locked alembic downgrade base
```

Она удаляет три таблицы приложения вместе с их данными и индексами.
Схема `auth` и пустая таблица версий остаются; `DROP SCHEMA` и `CASCADE`
не используются. Таблицы других схем не затрагиваются. Последующий
`upgrade head` снова создаст пустые таблицы приложения.

## SQL без подключения к БД

```bash
uv run --locked alembic upgrade head --sql
uv run --locked alembic downgrade 0001:base --sql
```

Эти команды выводят SQL, ничего не применяют и не требуют пароля PostgreSQL.
Создание схемы выводится перед созданием таблицы версий.

## Тесты

Тесты проверяют пустую БД, повторный upgrade, downgrade и повторное создание,
совпадение с metadata, создание ревизии autogenerate, откат при ошибке
и запуск CLI с настройками из окружения. Контрольные таблицы и данные
в `public` и `links` должны сохраняться.
Отдельный тест создаёт чужую `alembic_version` с независимой ревизией
в `public` или `links`, изменяет её и проверяет, что upgrade, check и downgrade
Auth Service используют только `auth.alembic_version` и не меняют чужую историю.
Существующие тесты ограничений ORM используют таблицы, созданные миграциями.
Запуск — в [инструкции разработки](development.md#тесты-postgresql).

Подробности механизмов: [фильтрация autogenerate в Alembic](https://alembic.sqlalchemy.org/en/latest/autogenerate.html#controlling-what-to-be-autogenerated)
и [отражение схем PostgreSQL в SQLAlchemy](https://docs.sqlalchemy.org/en/21/dialects/postgresql.html#remote-schema-table-introspection-and-postgresql-search-path).
