# Локальная разработка

## Установка зависимостей

Нужны Python 3.14 и uv версии 0.12.15 или новее. Версия Python для проекта
закреплена в [.python-version](../.python-version).
Команды ниже выполняются из корня репозитория.

```bash
uv sync --locked
```

Зависимости устанавливаются из `uv.lock` в `.venv`, включая группу `dev`.
Само приложение запускается из исходников и как Python-пакет не устанавливается.
Локальная `.venv` исключена из Git; `uv.lock` хранится в репозитории.

Для установки только рабочих зависимостей:

```bash
uv sync --locked --no-dev
```

Чтобы снова установить инструменты разработки, выполните `uv sync --locked`.

## Запуск

```bash
uv run --locked python src/start.py --reload
```

`start.py` сначала применяет миграции и затем запускает Uvicorn,
добавляя `src` в путь импорта. `--reload` перезапускает worker
при изменении файлов. По умолчанию сервер доступен на
http://127.0.0.1:8000.

При включённой документации доступны `/docs`, `/redoc` и `/openapi.json`.
Настройки и работа с `.env` описаны в [конфигурации](configuration.md).
Настройте и запустите обязательный PostgreSQL. При ошибке миграций HTTP-сервер
не стартует. При добавлении новой ревизии полностью перезапустите `start.py`.
`UOWDep` выдаёт сервисам уже открытый UoW;
`AuthSettings` загружается фабрикой приложения для CORS и CSRF.
Для регистрации нужны JWT_PRIVATE_KEY и JWT_PUBLIC_KEY; технические
/health и /ready по-прежнему доступны без ключей.
Криптографические утилиты подключены к регистрации;
GitHub-секреты добавятся с соответствующим сценарием.
Образ и общий порядок запуска описаны в [документации Docker](docker.md).
Для проверки используйте `GET /health` (API) и `GET /ready`
(API и подключение PostgreSQL); [ответы и параметры](health.md).

## Запуск в Compose

Подготовьте `.env` по [.env.example](../.env.example), задав пароль PostgreSQL:

```bash
docker compose up --build -d --wait
```

Команда собирает приложение и запускает его с PostgreSQL 16; миграции
применяются автоматически. API доступен на `127.0.0.1:${AUTH_PORT:-8000}`.
PostgreSQL доступна внутри Docker-сети, порт на хост не публикуется.
Исходники входят в образ; после изменения кода повторите команду со сборкой.
Остановка, логи и правила сохранения данных — в [инструкции Docker](docker.md#запуск-через-compose).

## Проверки качества

```bash
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy
```

Ruff проверяет Python-код, импорты и выбранные правила для async-кода.
Форматирование использует длину строки 88 и LF. Mypy работает в строгом
режиме и проверяет `src/` и `migrations/`. Плагин `pydantic.mypy` учитывает
загрузку обязательных настроек `BaseSettings` из окружения. Настройки находятся в
[pyproject.toml](../pyproject.toml).

Для автоматического исправления поддерживаемых нарушений:

```bash
uv run --locked ruff check --fix .
uv run --locked ruff format .
```

Настройки редакторов задаёт [.editorconfig](../.editorconfig): UTF-8, LF,
пробелы, отступ 4 для Python и 2 для YAML. В конце файлов добавляется перевод
строки, удаляются завершающие пробелы; для Markdown такие пробелы сохраняются.

## Проверки секретов и зависимостей

В CI настроены Gitleaks CLI `8.30.1` для Git-истории и pip-audit для всех
групп зависимостей из `uv.lock`. pip-audit устанавливается вместе с dev-группой,
Gitleaks устанавливается отдельно. Команды локального запуска и разбор
результатов — в [проверках безопасности](security-checks.md).
Сканеры не исправляют файлы автоматически; отчёты находятся в `reports/security/`.

## Pre-commit

Проверки Ruff, форматирования и mypy также описаны в workflow
[GitHub Actions](ci.md). Он использует команды из раздела выше,
устанавливает зависимости из `uv.lock` и выполняется на PR и push в `main`.
Текущий состав и порядок первого запуска приведены в инструкции CI.

После клонирования включите локальный hook:

```bash
uv run --locked pre-commit install
```

Вручную запустить проверки всех отслеживаемых Git файлов:

```bash
uv run --locked pre-commit run --all-files
```

Hooks запускают Ruff lint с автоисправлениями, Ruff format и mypy через uv,
используя версии из `uv.lock`. Mypy проверяет весь `src/` и `migrations/`.
Если Ruff изменил файлы, проверьте изменения и добавьте их в индекс
перед повторным коммитом. Конфигурация —
[.pre-commit-config.yaml](../.pre-commit-config.yaml).

## Тесты

```bash
uv run --locked pytest
```

Тесты находятся в `tests/`, а путь `src/` для импортов задаётся в настройках
pytest. HTTP-тесты используют TestClient с HTTPX2. Тестовые endpoints создаются
внутри тестов и не входят в рабочее приложение.

Сейчас тесты проверяют регистрацию отдельного handler для каждого кастомного
исключения, HTTP-ответы, сохранение заголовков, отсутствие внутренних данных
в ответах и схему ошибок в OpenAPI. Также проверяются настройки PostgreSQL,
маскирование пароля, сборка URL и фабрика сессий.
Отдельно проверяются схемы будущего auth API, ограничения username/password,
маскирование секретов, JWT-ключи из окружения, cookie и точные разрешённые origins:

```bash
uv run --locked pytest tests/test_auth_schemas.py tests/test_auth_settings.py -q
```

Эти тесты не требуют PostgreSQL, настоящих ключей или локальной `.env`.
Argon2id, выпуск и проверка JWT, PEM-конфигурация и Refresh Token проверяются
отдельным набором:

```bash
uv run --locked pytest tests/test_passwords.py tests/test_tokens.py -q
```

Тесты генерируют RSA-ключи в памяти; проверяются также выполнение операций
в рабочем потоке и отсутствие секретов в ошибках.
Без БД проверяются также ограничения жизненного цикла UoW и обработка
ошибок закрытия сессии, запрет доступа к репозиторию вне открытого UoW.
Обычный запуск выполняется без PostgreSQL и Docker; интеграционные тесты
с маркером `postgres` пропускаются без `RUN_POSTGRES_TESTS=1`.
Ручная проверка соединения описана в [документации БД](database.md).

Для набора без PostgreSQL и Compose с отчётами JUnit и покрытия:

```bash
uv run --locked pytest -m "not postgres and not compose" \
  --junitxml=reports/unit/junit.xml \
  --cov=src \
  --cov-branch \
  --cov-report=term-missing \
  --cov-report=xml:reports/unit/coverage.xml \
  --cov-report=html:reports/unit/html
```

`pytest-cov` установлен в dev-группе. Отчёты появятся в `reports/unit/`,
HTML открывается через `reports/unit/html/index.html`. Эта директория
игнорируется Git и Docker. В [CI](ci.md#unit--и-http-тесты) тот же набор
выполняется отдельным job; отчёты хранятся в artifacts 7 дней,
а краткое покрытие выводится в Summary. Обязательный порог покрытия не задан.

## Тесты PostgreSQL

Нужны Docker CLI, доступный Docker Engine и локальный образ `postgres:16-alpine`.
Если образа ещё нет, загрузите его:

```bash
docker pull postgres:16-alpine
```

Запуск интеграционных тестов моделей, миграций, UoW и репозиториев:

```bash
RUN_POSTGRES_TESTS=1 uv run --locked pytest -m postgres
```

Для воспроизведения PostgreSQL job CI с отчётами:

```bash
RUN_POSTGRES_TESTS=1 uv run --locked pytest -m "postgres and not compose" \
  --junitxml=reports/postgres/junit.xml \
  --cov=src \
  --cov-branch \
  --cov-report=term-missing \
  --cov-report=xml:reports/postgres/coverage.xml \
  --cov-report=html:reports/postgres/html
```

JUnit, XML и HTML находятся в `reports/postgres/`. В GitHub они сохраняются
в artifact `postgres-test-reports` на 7 дней, покрытие выводится в Summary.
Это отдельное измерение покрытия PostgreSQL-тестами; с unit-покрытием
оно не объединяется. Порядок job — в [инструкции CI](ci.md#postgresql-и-миграции).

Для проверки всего набора, включая PostgreSQL:

```bash
RUN_POSTGRES_TESTS=1 uv run --locked pytest
```

Fixture запускает отдельный контейнер PostgreSQL со случайным портом
на `127.0.0.1`, временными данными в tmpfs и сгенерированным паролем.
Для каждого теста создаётся отдельная БД внутри контейнера; fixture моделей
применяет к ней Alembic вместо `create_all`. Тесты миграций начинают с пустой БД.
Проверки транзакций UoW используют ту же изолированную БД с миграциями.
Репозиторий проверяется через `uow.users`: get/find, регистр имени, создание,
rollback и конкурентное создание пользователей.
Для API Keys и Refresh Tokens проверяются создание, поиск, отзыв,
откат изменений, фильтрация по владельцу и конкурентный отзыв.
HTTP-тесты вызывают сервис, принявший открытый `UOWDep` в конструкторе:
проверяют общий commit/rollback трёх репозиториев и существующий безопасный
ответ 500 для необработанных ошибок БД при выключенном debug.
Проверки `/ready` подтверждают 200 при подключении к PostgreSQL, 503
при её недоступности и восстановление ответа после восстановления БД;
`/health` при этом остаётся независимой от подключения.
После завершения тестов fixture удаляет свой контейнер. Действующие БД
и параметры подключения из `.env` не используются.
Docker Compose приложения для этих тестов не требуется.

## Сквозной тест Compose

Это необязательная локальная проверка. В CI Compose не запускается;
интеграционные тесты PostgreSQL используют отдельные Docker-fixtures.

```bash
RUN_COMPOSE_TESTS=1 uv run --locked pytest tests/test_compose.py -v -s
```

Требуются Docker Engine и Docker Compose. Тест собирает образ и запускает
два сервиса в отдельном проекте со своим volume и временными параметрами.
Он проверяет миграции, `/health` и `/ready`, сохранение записи при пересоздании,
потерю и восстановление БД, рестарт и корректную остановку.
Рабочие `.env` и БД не используются; тестовые ресурсы удаляются в `finally`.
Без `RUN_COMPOSE_TESTS=1` тест пропускается. Флаг `RUN_POSTGRES_TESTS=1`
его не включает. Подробности — в [проверках Docker](docker.md#проверки).

Проверка SQL без PostgreSQL включена в обычный набор тестов.
Команды применения и создания ревизий — в [документации миграций](migrations.md).

## Изменение зависимостей

```bash
uv add package-name
uv add --group dev package-name
```

Первая команда добавляет рабочую зависимость, вторая — инструмент разработки.
`package-name` нужно заменить именем нужного пакета. Изменения `pyproject.toml`
и `uv.lock` включаются в один коммит.

## Заголовки PR и версии

Используйте заголовок `type(scope)!: description`. Тип определяет бамп
после squash merge в `main`; `chore` также повышает PATCH.
Версию перед merge вручную менять не требуется.
Правила, примеры и повтор запуска описаны в [версионировании](versioning.md).

Проверить связку PR → uv → коммит → тег локально:

```bash
uv run --locked pytest tests/test_versioning.py -q
```

Тесты проверяют бамп и соответствие SHA/Git-тега версии образа.
Они используют временные локальные Git-репозитории и проект с локальной
зависимостью. Сеть, рабочий remote, версия приложения и PostgreSQL не нужны.

## Если запуск не удался

| Симптом | Что проверить |
| --- | --- |
| Не найден `main`, `core` или `api` | Запуск из корня репозитория через `python src/start.py` |
| Не найден рабочий пакет или инструмент проверки | Выполнить `uv sync --locked` |
| Ошибка валидации `Settings` | Проверить имена и значения из [конфигурации](configuration.md) |
| `/docs` возвращает 404 | Проверить `APP_DOCS_ENABLED` |

Добавляя функциональность, обновляйте её документацию в `docs/`.
При появлении нового документа добавьте ссылку в [оглавление](README.md).

## Проверки браузерной схемы

```bash
uv run --locked pytest tests/test_browser_auth.py tests/test_exception_handlers.py -q
```

Проверяются отказ CSRF до endpoint, preflight, CORS на ошибках,
установка/замена/удаление HttpOnly cookie и получение обязательных настроек через DI без app.state.
Тестовые auth-endpoints определены только в тестах; в рабочем приложении
они не появляются. PostgreSQL и JWT-ключи не нужны. Контракт —
в [браузерной схеме](browser-auth.md).

## Проверки регистрации

```bash
uv run --locked pytest tests/test_registration.py -q
RUN_POSTGRES_TESTS=1 uv run --locked pytest tests/test_registration_postgres.py -q
```

Проверяются HTTP-контракт, CSRF до сервиса, реальные Argon2id/JWT,
сохранение пользователя и сессии, конкурентная регистрация Alice/alice
и rollback при ошибках. Тесты используют собственные RSA-ключи и БД,
рабочая .env не читается. Запросы для ручной проверки —
в [регистрации](registration.md).

## Проверки входа

```bash
uv run --locked pytest tests/test_login.py -q
RUN_POSTGRES_TESTS=1 uv run --locked pytest tests/test_login_postgres.py -q
```

Проверяются поиск без учёта регистра, точная проверка пароля, реальные
JWT и Refresh Tokens, независимость сессий, одинаковые 401 для неверных
учётных данных и rollback при сбоях. Пример запроса и контракт —
во [входе по паролю](login.md).

## Проверки JWT-авторизации и профиля

```bash
uv run --locked pytest tests/test_current_user.py -q
RUN_POSTGRES_TESTS=1 uv run --locked pytest tests/test_current_user_postgres.py -q
```

Проверяются заголовки Bearer, реальная проверка JWT до БД, публичный ответ
`/me`, отсутствующий пользователь, безопасные ошибки и отсутствие записи
в БД при чтении. Контракт и схема зависимостей — в
[JWT-авторизации](authentication.md).

## Проверки обновления сессии

```bash
uv run --locked pytest tests/test_refresh.py -q
RUN_POSTGRES_TESTS=1 uv run --locked pytest tests/test_refresh_postgres.py -q
```

Проверяются ротация и replay, новый срок от обновления, хеши и JWT,
один успешный конкурентный запрос и rollback с повтором старого токена.
Контракт, транзакция и пример curl — в [обновлении сессии](refresh.md).

## Проверки завершения сессии

```bash
uv run --locked pytest tests/test_logout.py -q
RUN_POSTGRES_TESTS=1 uv run --locked pytest tests/test_logout_postgres.py -q
```

Проверяются пустой 204, удаление cookie, CSRF, повторный выход, rollback,
независимость сессий, оба порядка конкуренции с refresh и сквозной
парольный сценарий с реальными JWT и PostgreSQL.
Контракт и ограничения — в [завершении сессии](logout.md).

## Проверка готовности задачи #6

Состав работ и критерии — в [issue #6](https://github.com/url-shortener-team/url-shortener-auth/issues/6).
Реализованы все пять endpoints: register, login, me, refresh и logout.
Проверены Argon2id, JWT RS256, уникальность имени, ошибочные данные,
CSRF/CORS/cookie, одноразовая ротация, конкуренция и rollback.
Конфигурация и передача публичного ключа потребителю описаны
в [криптографии](cryptography.md#создание-ключей-для-окружения).

Отдельная проверка ошибки PostgreSQL подтверждает, что хеш из `DETAIL`
не попадает в traceback серверного логгера при `APP_DEBUG=false`:

```bash
RUN_POSTGRES_TESTS=1 uv run --locked pytest tests/test_auth_logging_postgres.py -q
RUN_POSTGRES_TESTS=1 uv run --locked pytest -m 'not compose' -q
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy
```

Окончательные домены Frontend, браузерные параметры развёртывания
и обмен публичным ключом с командой Link Service относятся к внешнему
интеграционному согласованию. Реальные секреты в репозиторий не добавляются.

## Проверки схем API Keys и межсервисных настроек

```bash
uv run --locked pytest tests/test_api_key_schemas.py tests/test_internal_service_settings.py -q
```

Часть 1 задачи #7 проверяет имена ключей, состав DTO, запрет подмены
владельца, скрытие секретов, обязательность `INTERNAL_SERVICE_TOKEN`,
приоритеты настроек и кеширование зависимости.
Подключены POST создания, GET списка, DELETE отзыва и внутренний verify.
Контракт — в [API Keys](api-keys.md).

## Проверки создания API Key

```bash
uv run --locked pytest tests/test_api_key_generation.py tests/test_api_key_creation.py -q
RUN_POSTGRES_TESTS=1 uv run --locked pytest tests/test_api_key_creation_postgres.py -q
```

Проверяются формат и генерация ключей, SHA-256, привязка к JWT-владельцу,
отсутствие хеша в ответе, запрет подмены user_id, повторные имена,
rollback при сбоях записи/commit и отсутствие ключа/хеша в ошибках и логах
при нарушении уникальности хеша.

## Проверки списка API Keys

```bash
uv run --locked pytest tests/test_api_key_listing.py -q
RUN_POSTGRES_TESTS=1 uv run --locked pytest tests/test_api_key_listing_postgres.py -q
```

Проверяются доступ по JWT, пустая выборка, изоляция владельцев, отозванные
ключи, сортировка по дате/UUID, отсутствие секретов и commit при чтении,
невозможность повторно получить полный ключ после создания.
Контракт и пример запроса — в [списке ключей](api-keys.md#список-ключей).

## Проверки отзыва API Key

```bash
uv run --locked pytest tests/test_api_key_revocation.py -q
RUN_POSTGRES_TESTS=1 uv run --locked pytest tests/test_api_key_revocation_postgres.py -q
```

Проверяются пустой 204, JWT/UUID, чужой и неизвестный ключ, владелец из JWT,
повторный отзыв без смены даты, исчезновение из списка и rollback при сбоях.
Контракт и пример запроса — в [отзыве ключа](api-keys.md#отзыв-ключа).

## Проверки внутреннего verify

```bash
uv run --locked pytest tests/test_api_key_verification.py -q
RUN_POSTGRES_TESTS=1 uv run --locked pytest tests/test_api_key_verification_postgres.py -q
```

Проверяются сервисный Bearer и compare_digest, отказ до БД, конфигурация,
неподходящие/дублированные заголовки, отсутствие пользовательской JWT-проверки,
валидация тела и формата ключа, владельцы, неизвестный/отозванный ключ,
повторная проверка после отзыва, отсутствие commit и секретов в ошибках/логах.

## Итоговая проверка API Keys

```bash
RUN_POSTGRES_TESTS=1 uv run --locked pytest tests/test_api_key_lifecycle_postgres.py -q
RUN_POSTGRES_TESTS=1 uv run --locked pytest -m 'not compose' -q
```

Первый тест проходит полный HTTP-цикл двух зарегистрированных пользователей:
создание, список, verify, чужой ключ, разделение credentials, отзыв и повторная
проверка. Второй вызывает реальный конфликт хеша и проверяет rollback,
действие прежнего ключа и отсутствие секретов в серверных логах.
Оба включают SQL-логирование INFO и используют только временную PostgreSQL
и тестовые секреты. Матрица готовности и граница интеграции —
в [API Keys](api-keys.md#итоговая-проверка-задачи-7).

## Проверки конфигурации и DTO GitHub OAuth

```bash
uv run --locked pytest tests/test_github_settings.py tests/test_github_schemas.py -q
```

Проверяются обязательные настройки, безопасные фиксированные redirect URL,
маскирование секретов, приоритет окружения, кеширование провайдера,
локальный HTTP, таймаут транспорта и строгий числовой
GitHub ID. Тесты используют собственные значения и временный dotenv;
рабочая `.env`, PostgreSQL и настоящий GitHub не используются.
Это проверки части 1. Middleware и обработка истечения добавлены в части 2;
клиент Authlib подготовлен в части 3; login/callback подключены в частях 4 и 6.

## Проверки Authlib и GitHub OAuth

```bash
uv run --locked pytest tests/test_github_oauth.py tests/test_github_oauth_http.py -q
```

Тесты используют настоящий StarletteOAuth2App и HTTPX2 MockTransport:
проверяются S256 и передача verifier при обмене, client_secret_post,
фиксированные адреса, профиль и отказ до внешнего HTTP при неверном state.
Проверяются таймауты/сеть, rate limit, 4xx/5xx, редиректы, невалидный JSON,
отсутствующий токен, неправильный профиль и отсутствие секретов даже при
DEBUG остальных логгеров. Ошибки получают безопасные английские ответы.

HTTP-проверки используют SessionMiddleware и библиотечные методы Authlib:
cookie flags/возраст подписи, новый экземпляр приложения с прежним ключом,
другой браузер, подмена cookie, замена попытки и обычный повтор callback.
Replay сохранённой старой cookie остаётся задокументированным ограничением;
это не гарантия одноразовости state, мок GitHub повторный code не отклоняет.

`pytest_configure` задаёт отдельные GITHUB_* до импорта main:app.
Тестовые HTTP-маршруты добавляются только в тестах, реальные GitHub и
PostgreSQL этому набору не нужны. Прежние test_oauth.py/test_oauth_session.py
удалены вместе с собственной реализацией. HTTPX2 остаётся транспортом Authlib
и TestClient, переходит в рабочие зависимости. Для mypy используются
соответствующие types-authlib без общего отключения строгих проверок.

## Проверки начала GitHub-входа

```bash
uv run --locked pytest tests/test_github_login.py -q
```

Проверяется реальная GET /api/v1/auth/github/login: 302 на GitHub, фиксированный
callback, согласованность PKCE и cookie, no-store, отсутствие дополнительных
scopes, игнорирование параметров подмены и сохранение Refresh cookie.
OpenAPI описывает публичный 302 без JSON-тела и обязательной авторизации.
Провайдеры БД/JWT/профиля и внешний HTTP заменены отказом при обращении:
начало входа их не использует. Завершение входа проверяется отдельным набором callback.

## Проверки GitHub-пользователя и локальной сессии

```bash
uv run --locked pytest tests/test_github_auth.py tests/test_user_repository.py -q
RUN_POSTGRES_TESTS=1 uv run --locked pytest tests/test_github_auth_postgres.py -q
```

Проверяется username `github:<id>`, отдельность парольного числового имени,
первый/повторный вход, смена или повторное использование GitHub login,
сохранность существующего пользователя, один владелец при конкурентном первом
входе и независимые Refresh Tokens. При сбое записи токена или commit
проверяется rollback, при реальной коллизии хеша — сохранность старой сессии
и отсутствие нового пользователя. JWT в GitHub-методе не выпускается.
GitHub HTTP не нужен: сервис получает уже проверенный DTO профиля.

## Проверки GitHub callback

```bash
uv run --locked pytest tests/test_github_callback.py -q
RUN_POSTGRES_TESTS=1 uv run --locked pytest tests/test_github_callback_postgres.py -q
```

Проверяется реальная ручка с Authlib и MockTransport: успех, Refresh cookie,
303 на фиксированный Frontend, no-store/no-referrer, отмена, отсутствующие,
пустые и дублирующиеся параметры, неверный state, другой браузер, подмена
cookie, обычный повтор callback и ошибки GitHub. Отказы до получения профиля
не создают сервис/UoW. При ошибке БД сохраняется обычный JSON 500.
Дополнительного middleware и маскирования access logs нет по решению
пользователя: стандартные логи Uvicorn содержат query callback.

PostgreSQL-набор проходит callback → refresh с ротацией → JWT → /me → logout,
проверяет повторный вход с тем же GitHub ID и реальный конфликт хеша токена:
новый аккаунт откатывается, прежняя сессия сохраняется. GitHub заменён HTTP-моком;
реальный OAuth App этими тестами не проверяется.

## Итоговая проверка GitHub OAuth

```bash
uv run --locked pytest tests/test_github_*.py -m 'not postgres' -q
RUN_POSTGRES_TESTS=1 uv run --locked pytest tests/test_github_*.py -q
RUN_POSTGRES_TESTS=1 uv run --locked pytest -m 'not compose' -q
```

Дополнительно публичный callback проверяется с истёкшей подписанной cookie
и после создания нового приложения с прежним/другим ключом подписи.
На PostgreSQL проверяются отмена, неверный state и недоступность провайдера
при уже действующей сессии: нет нового пользователя/токена, старая cookie
сохраняется и её refresh остаётся успешным.
Матрица всех сценариев и инструкция ручной проверки с настоящим OAuth App —
в [GitHub OAuth](github-oauth.md#итоговая-сверка-задачи-8).
Ручную проверку пользователь подтвердил 11.12.2026; временный тестовый Frontend
удалён пользователем. Для повторной проверки он не требуется: инструкция
использует возврат на /docs и браузерную консоль. Автотесты не обращаются
к настоящему GitHub и не используют рабочие секреты.
