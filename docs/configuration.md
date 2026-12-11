# Конфигурация приложения

Настройки описаны в [core/config.py](../src/core/config.py) через Pydantic
Settings. Локальный шаблон — [.env.example](../.env.example).

## Параметры приложения

| Переменная | Тип | По умолчанию | Назначение |
| --- | --- | --- | --- |
| `APP_NAME` | Непустая строка | `URL Shortener Auth Service` | Название приложения в OpenAPI |
| `APP_DEBUG` | Boolean | `false` | Диагностический режим FastAPI |
| `APP_DOCS_ENABLED` | Boolean | `true` | Доступность Swagger UI, ReDoc и OpenAPI |

## Параметры PostgreSQL

Отдельный класс `DatabaseSettings` загружает переменные с префиксом
`POSTGRES_`. Его получает `get_database_settings` в `core/dependencies.py`;
настройки кешируются в процессе и используются зависимостью `UOWDep`.
PostgreSQL — обязательный компонент; режима работы бизнес-сервисов без БД нет.

| Переменная | Тип | По умолчанию | Назначение |
| --- | --- | --- | --- |
| `POSTGRES_HOST` | Непустая строка | `localhost` | Адрес PostgreSQL |
| `POSTGRES_PORT` | Целое число от 1 до 65535 | `5432` | Порт PostgreSQL |
| `POSTGRES_DB` | Непустая строка | `url_shortener` | Имя базы данных |
| `POSTGRES_USER` | Непустая строка | `app` | Пользователь БД |
| `POSTGRES_PASSWORD` | Непустой `SecretStr` | Обязателен | Пароль пользователя БД |

Пароль маскируется в строковом представлении настроек и JSON-сериализации.
Рабочий пароль задаётся через окружение или локальный `.env`; значение
в `.env.example` — образец для замены.

Alembic использует те же `DatabaseSettings`; отдельный URL или пароль
в `alembic.ini` не задаётся. Соединения фиксируют `timezone=UTC`
и `search_path=public`; таблицы явно привязаны к схеме `auth`.
Эти параметры соединения не являются дополнительными переменными окружения.
Инструкции — в [документации миграций](migrations.md).

## Настройки GitHub OAuth

В части 1 задачи #8 добавлен `GitHubSettings` с префиксом `GITHUB_`.
`get_github_settings` и `GitHubSettingsDep` определены только в
`core/dependencies.py`. Провайдер создаёт обязательный экземпляр при первом
обращении и кеширует его в процессе; отсутствие обязательных полей приводит
к ошибке валидации, без fallback и без хранения в `app.state`.
С части 2 провайдер вызывается из `create_app` при настройке `SessionMiddleware`.
Все обязательные `GITHUB_*` должны быть заданы до импорта `main:app`, в том
числе для запуска без Docker. Некорректная конфигурация останавливает сборку
приложения. Это проверка настроек, без подключения к GitHub или PostgreSQL.
Подключены `/api/v1/auth/github/login` и `/api/v1/auth/github/callback`.

| Переменная | По умолчанию | Валидация и назначение |
| --- | --- | --- |
| `GITHUB_CLIENT_ID` | Обязательна | Непустой идентификатор OAuth App без пробельных символов |
| `GITHUB_CLIENT_SECRET` | Обязательна | Непустой `SecretStr` без пробельных символов, только для Auth Service |
| `GITHUB_REDIRECT_URI` | Обязательна | Полный HTTP(S) URL callback Auth, обычно `/api/v1/auth/github/callback` |
| `GITHUB_FRONTEND_REDIRECT_URI` | Обязательна | Один полный HTTP(S) URL страницы завершения на Frontend |
| `GITHUB_SESSION_SECRET_KEY` | Обязательна | `SecretStr`, минимум 32 символа без пробелов; постоянный случайный ключ подписи OAuth-cookie |
| `GITHUB_STATE_TTL_SECONDS` | `600` | Положительное целое, max_age подписи OAuth-cookie и expires_in Authlib — по умолчанию 10 минут |
| `GITHUB_HTTP_TIMEOUT_SECONDS` | `5.0` | Конечное положительное число; таймаут сетевых операций Authlib |
| `GITHUB_COOKIE_NAME` | `github_oauth` | Непустое имя из латинских букв, цифр, `_`, `-`; отдельная от Refresh cookie |
| `GITHUB_COOKIE_PATH` | `/api/v1/auth/github` | Путь с ведущим `/`, без управляющих символов; должен охватывать login и callback |
| `GITHUB_COOKIE_SECURE` | `true` | Для локального HTTP в `.env.example` задано `false`; для HTTPS требуется `true` |

Оба URL отклоняют credentials, query, fragment и wildcard-host. Это фиксированные
адреса из окружения; произвольный `return_to` не предусмотрен. HTTP разрешён
для локальной разработки. В `.env.example` используются localhost и примерные
порты: это не выбранные домены развёртывания.

Client secret и ключ подписи маскируются в `repr` и JSON настроек. Для ключа
подписи можно сгенерировать 32 случайных байта в URL-safe представлении:

```bash
uv run --locked python -c 'import secrets; print(secrets.token_urlsafe(32))'
```

Результат задаётся как `GITHUB_SESSION_SECRET_KEY` через окружение или локальный
`.env`; заглушку из `.env.example` необходимо заменить. Ключ не генерируется
при запуске: одинаковый ключ нужен между перезапусками и репликами.

Middleware подключён с `SameSite=Lax` и HttpOnly, без Domain (host-only).
Он устанавливает cookie при изменении `request.session`; существующие
бизнес-endpoints не записывают туда данные. С части 3 state и PKCE verifier
сохраняет Authlib в собственном формате `_state_github_<state>`.
OAuth-cookie и Refresh cookie должны иметь разные имена: одинаковое имя
останавливает создание приложения. Для OAuth-session не создаются
PostgreSQL-таблица или миграция. При отсутствии OAuth-данных middleware
не создаёт пустую cookie; стандартный `/health` её не устанавливает.
Возраст подписи cookie проверяется с max_age=GITHUB_STATE_TTL_SECONDS;
Authlib framework.expires_in настроен на тот же срок. Чтение exp в Authlib
не заменяет проверку возраста cookie, поэтому существующую OAuth-попытку
не продлевают перезаписью cookie и посторонними данными session.
Ручная проверка expires_at удалена вместе с собственной реализацией PKCE.

GitHubOAuthDep и get_github_oauth находятся в core/dependencies.py.
Они регистрируют стандартный StarletteOAuth2App через OAuth.register:
S256, client_secret_post, authorization_code, без дополнительных scopes.
Redirects выключены, trust_env=false; открытие/закрытие HTTP-клиентов
выполняет Authlib. Её логи ограничены WARNING, чтобы DEBUG не раскрывал verifier.
GitHubProfileDep/get_github_profile там же получают id/login стандартными
authorize_access_token и userinfo; userinfo_endpoint настроен на GitHub /user.
Детали, контракт Frontend и ограничения — в [GitHub OAuth](github-oauth.md).

## Параметры Compose

| Переменная | По умолчанию | Назначение |
| --- | --- | --- |
| `AUTH_PORT` | `8000` | Порт API на хосте, привязанный к `127.0.0.1`; внутренний порт — 8000 |

`AUTH_PORT` используется только [Compose](../compose.yaml), в настройки
FastAPI не входит и не меняет порт локального Uvicorn.
В Compose приложение всегда подключается к `postgres:5432`.
`POSTGRES_HOST` и `POSTGRES_PORT` из `.env` предназначены для запуска
без контейнеров; Compose задаёт эти два значения явно.
Остальные `POSTGRES_*` передаются обоим контейнерам, `APP_*` — приложению.
Отсутствующий или пустой `POSTGRES_PASSWORD` останавливает Compose
до создания контейнеров. Запуск — в [документации Docker](docker.md).

## Настройки JWT

В части 1 задачи #6 добавлен `JWTSettings` с префиксом `JWT_`.
`get_jwt_settings` и `get_jwt_manager` в core/dependencies.py загружают
и кешируют конфигурацию/ключи при первом обращении к JWT-зависимости.
Она используется AuthService и проверкой JWT. Фабрика приложения, /health,
/ready и Alembic по-прежнему не требуют JWT-ключей; настройка обязательна
для auth-сценариев и защищённых JWT endpoints.

| Переменная | По умолчанию | Валидация и назначение |
| --- | --- | --- |
| `JWT_PRIVATE_KEY` | Обязательна | Непустое PEM-содержимое приватного ключа, `SecretStr` |
| `JWT_PUBLIC_KEY` | Обязательна | Непустое PEM-содержимое публичного ключа, строка |
| `JWT_ALGORITHM` | `RS256` | Другие алгоритмы отклоняются |
| `JWT_ISSUER` | `url-shortener-auth` | Непустая строка issuer |
| `JWT_AUDIENCE` | `url-shortener-api` | Непустая строка audience |
| `JWT_ACCESS_TOKEN_TTL_SECONDS` | `900` | Положительное целое; стандартный срок Access Token — 15 минут |

Ключи передаются непосредственно значениями переменных окружения, без путей
и чтения файлов ключей. В `.env` их можно записать в двойных кавычках:
последовательности `\n` преобразуются в переносы строк. В переменной окружения
процесса передаётся строка с настоящими переносами. Приватный ключ маскируется
в `repr` и JSON-сериализации настроек; публичный ключ не является секретом.
`JWTSettings` проверяет непустое значение; `JWTManager` при создании
разбирает PEM и проверяет RSA-пару с размером не меньше 2048 бит.
JWT выпускается регистрацией, входом и refresh; проверка подключена к `/me`.
Инструкции создания ключей — в [документации криптографии](cryptography.md).
Значения issuer/audience нужно согласовать с Link Service перед интеграцией.

## Настройки сессии и браузера

`AuthSettings` использует префикс `AUTH_`; фабрика обязательно получает его
из кешируемого `get_auth_settings()` в core/dependencies.py. CORS использует
его при сборке, `AuthSettingsDep` выдаёт тот же экземпляр HTTP-зависимостям. Функции cookie уже используются
регистрацией, входом, refresh и logout.

| Переменная | По умолчанию | Валидация и назначение |
| --- | --- | --- |
| `AUTH_REFRESH_TOKEN_TTL_SECONDS` | `604800` | Положительное целое; 7 дней с момента каждого успешного refresh |
| `AUTH_COOKIE_NAME` | `refresh_token` | Непустое имя: латинские буквы, цифры, `_`, `-` |
| `AUTH_COOKIE_PATH` | `/api/v1/auth` | Путь начинается с `/`, содержит буквы, цифры, `/`, `_`, `-` |
| `AUTH_COOKIE_SECURE` | `true` | Cookie только через HTTPS; для локального HTTP в `.env.example` явно `false` |
| `AUTH_COOKIE_SAMESITE` | `lax` | Только `lax`, `strict`, `none`; для `none` обязательно `Secure=true` |
| `AUTH_ALLOWED_ORIGINS` | `[]` | JSON-массив точных HTTP(S) origins; wildcard, credentials, path, query, fragment отклоняются |

Пример для локального Frontend, если он запущен на порту 5173:

```dotenv
AUTH_COOKIE_SECURE=false
AUTH_COOKIE_SAMESITE=lax
AUTH_ALLOWED_ORIGINS=["http://localhost:5173"]
```

Это пример, а не выбранный адрес Frontend. В шаблоне список оставлен пустым.
Origins нормализуются: регистр хоста, стандартный порт и завершающий `/`
приводятся к виду браузерного Origin, например `https://APP.example.com:443/`
становится `https://app.example.com`. Порт нестандартного origin сохраняется.
Пустой список ничего не разрешает; домены можно указать позднее.

HttpOnly для Refresh Token обязателен; общий Domain cookie
и переключатель отключения CSRF не вводятся. Формат заголовка и поведение
сессии описаны в [API-контракте](api-contract.md).

`AUTH_*` и `JWT_*` передаются контейнеру Auth Service в Compose; `AUTH_PORT`
по-прежнему служит только для порта на хосте. Пустые ключи позволяют запустить
технические endpoints, но регистрация вернёт безопасный 500. Заглушки
.env.example нужно заменить настоящими PEM-значениями перед регистрацией. Подробности настройки
браузерных запросов — в [Cookie, CORS и CSRF](browser-auth.md).

## Настройки межсервисной аутентификации

В части 1 задачи #7 добавлен `InternalServiceSettings` с префиксом `INTERNAL_`.

| Переменная | Тип | По умолчанию | Назначение |
| --- | --- | --- | --- |
| `INTERNAL_SERVICE_TOKEN` | Непустой `SecretStr`, без whitespace | Обязателен при создании настроек | Общий секрет Auth Service и Link Service для внутреннего verify |

Значение маскируется в `repr` и JSON-сериализации настроек; исходное значение
не нормализуется. Секрет рекомендуется сгенерировать из 32 случайных байт:

```bash
uv run --locked python -c 'import secrets; print(secrets.token_urlsafe(32))'
```

Задайте одинаковый результат в окружении Auth Service и Link Service.
Заглушку `.env.example` нужно заменить; в репозитории рабочий секрет не хранится.

Кешируемый `get_internal_service_settings` и `InternalServiceSettingsDep`
находятся в `core/dependencies.py`, состояние приложения не используется.
Настройка обязательна при разрешении зависимости внутреннего verify.
Другие endpoints её не запрашивают. Отсутствие настройки при валидном
Bearer-заголовке даёт безопасный 500 до БД, без fallback-токена.
Неверный сервисный токен — 401 до БД. Compose передаёт переменную только
`auth-service`, без нового контейнера или порта.
Отсутствующая переменная передаётся пустой и будет
отклонена при создании `InternalServiceSettings`, без fallback-токена.
Сетевое ограничение на proxy — отдельная часть интеграции;
описание — в [API Keys](api-keys.md#межсервисная-аутентификация-и-сеть).

## Пример локальной конфигурации

Пример `.env`:

```dotenv
APP_NAME="URL Shortener Auth Service"
APP_DEBUG=false
APP_DOCS_ENABLED=true

POSTGRES_HOST=localhost
POSTGRES_PORT=5432
POSTGRES_DB=url_shortener
POSTGRES_USER=app
POSTGRES_PASSWORD=replace-with-local-password

AUTH_PORT=8000
```

Для запуска задайте обязательные настройки PostgreSQL, включая пароль,
через окружение или `.env`. Сам файл не требуется, если переменные
уже заданы в окружении. Отсутствие пароля останавливает разрешение зависимости
до создания сервиса. Реальные `.env` не хранятся в Git.

В тестах настройки подменяются через
`application.dependency_overrides[get_database_settings]`, возвращая
`DatabaseSettings(_env_file=None, ...)` для отдельной тестовой БД.

## Откуда берутся значения

Приоритет от большего к меньшему:

1. Аргументы, явно переданные в `Settings(...)`.
2. Переменные окружения процесса.
3. `.env` в текущем рабочем каталоге.
4. Значения по умолчанию в классе настроек.

Файл читается в UTF-8. Посторонние параметры `.env` игнорируются, поэтому
общий локальный файл может содержать настройки других компонентов.
Неизвестные параметры не становятся настройками приложения.

Например, отключить документацию для запуска:

```bash
APP_DOCS_ENABLED=false uv run --locked python src/start.py
```

Значение из окружения переопределит `APP_DOCS_ENABLED` из `.env`.
При выключенной документации `/docs`, `/redoc` и `/openapi.json` недоступны.

## Валидация и debug

Пустой `APP_NAME` или некорректное Boolean-значение останавливают создание
приложения. Настройки валидируются до обработки HTTP-запросов.
Параметр `hide_input_in_errors` скрывает входные значения в строковом
представлении ошибки валидации настроек.

При `APP_DEBUG=false` необработанная ошибка возвращает безопасный JSON-ответ
500. При `APP_DEBUG=true` FastAPI использует диагностический режим.
Обработка кастомных исключений остаётся явной в обоих режимах.

## Фабрика приложения

`create_app(settings=None)` в [main.py](../src/main.py) принимает готовый
`Settings` или создаёт его из окружения. `AuthSettings` и `GitHubSettings`
обязательны и получаются через кешируемые `get_auth_settings()` и
`get_github_settings()`. Второй задаёт параметры SessionMiddleware.
Настройки в app.state не хранятся. CORS получает origins при сборке приложения,
HTTP-зависимости получают AuthSettings через DI. После изменения окружения
нужен перезапуск.

Для APP-настроек тесты передают `Settings(_env_file=None, ...)`.
Для CORS конфигурацию провайдера нужно задать до создания приложения;
в тестах он подменяется и очищается через get_auth_settings.cache_clear().
Зависимости ручек также поддерживают стандартный FastAPI dependency_overrides.
Рабочая .env в браузерных тестах не используется.

## Добавление настроек

Новый параметр добавляется вместе с использующей его функциональностью:
опишите тип и валидацию в `Settings`, обновите `.env.example` и этот документ.
`JWTSettings` подключён к регистрации через JWTManagerDep. `AuthSettings`
подключён к фабрике и браузерному HTTP-слою.
`GitHubSettings` и кешируемый провайдер подключены к SessionMiddleware;
начало входа использует GITHUB_REDIRECT_URI, callback перенаправляет на
GITHUB_FRONTEND_REDIRECT_URI. Эти URL берутся только из настроек.
Использование фабрик PostgreSQL описано
в [слое подключения](database.md).
