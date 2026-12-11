# Ошибки и исключения

## Формат ответа

Ошибки возвращаются как JSON по схеме
[ErrorResponse](../src/schemas/errors.py):

```json
{
  "code": "not_found",
  "message": "The requested resource was not found."
}
```

`code` — стабильный код для программной обработки, `message` — понятное
пользователю сообщение на английском языке. Это правило распространяется
на все новые ошибки приложения, включая кастомные исключения, HTTP-ошибки
и валидацию. Текст исключения и данные запроса
в ответ не копируются.

## Кастомные исключения

Исключения объявлены в [core/exceptions.py](../src/core/exceptions.py)
и не зависят от FastAPI. Для каждого класса есть отдельная функция
в [api/handlers.py](../src/api/handlers.py).

| Исключение | Handler | HTTP | Код |
| --- | --- | --- | --- |
| `ApplicationError` | `application_error_handler` | 500 | `internal_error` |
| `NotFoundError` | `not_found_error_handler` | 404 | `not_found` |
| `ConflictError` | `conflict_error_handler` | 409 | `conflict` |
| `AuthenticationError` | `authentication_error_handler` | 401 | `unauthorized` |
| `PermissionDeniedError` | `permission_denied_error_handler` | 403 | `forbidden` |
| `CSRFError` | `csrf_error_handler` | 403 | `csrf_failed` |

Бизнес-код выбрасывает исключение, а HTTP-слой выбирает статус и сообщение.
Например, `raise NotFoundError()` приводит к ответу из примера выше.
Переданный в исключение текст не подменяет публичное сообщение.

`ApplicationError` — базовый класс. У него также есть собственный обработчик.
`AuthenticationError` возвращает заголовок `WWW-Authenticate: Bearer`.
JWT-зависимости и `/api/v1/auth/me` используют его для отсутствующего или
неверного Bearer-токена и пользователя, которого уже нет в БД. Во всех этих
случаях ответ 401 `unauthorized`, без раскрытия причины; 404 не возвращается.
Подробности — в [JWT-авторизации](authentication.md).
Refresh использует тот же 401 для отсутствующего, неизвестного, истёкшего,
отозванного или заменённого токена. Отказы не меняют cookie; подробности —
в [обновлении сессии](refresh.md).
Logout возвращает 401 для отсутствующей/пустой cookie или неизвестного токена;
известный истёкший или уже отозванный токен даёт 204 без тела.
Ошибка отзыва или commit не удаляет cookie; подробности —
в [завершении сессии](logout.md).
`CSRFError` возвращает `CSRF verification failed.` без входных значений.

Отказ CORS preflight формирует middleware: HTTP 400, код `cors_rejected`,
сообщение `CORS preflight request was rejected.` в том же `ErrorResponse`.
Обработка — в `api/cors.py`; отдельного класса исключения для этого нет.
CORS оборачивает весь стек, поэтому разрешённый Frontend видит заголовки
доступа и на ошибках, включая 500. Подробности — в
[браузерной схеме](browser-auth.md).

Методы `get...` [репозиториев](repositories.md) для одиночной записи вызывают
`NotFoundError`, если запись отсутствует. Они используют существующий
`not_found_error_handler`; методы `find_...` возвращают `None`.
Методы отзыва также вызывают `NotFoundError` для отсутствующей записи,
а отзыв API Key — и при несовпадении владельца. Получение списка ключей
при отсутствии записей возвращает пустой список.
`DELETE /api/v1/api-keys/{id}` использует этот 404 для чужого/неизвестного
ключа; неверный UUID даёт 422. Известный собственный ключ, включая уже
отозванный, даёт 204 без тела. Сбой записи/commit откатывает отзыв и даёт 500.
Внутренний verify использует `AuthenticationError` и одинаковый 401
для отсутствующего/неверного сервисного Bearer и недействительного API Key.
Неверный формат непустого ключа — 401, неверное тело/пустой ключ — 422.
Отсутствующая настройка сервиса при валидном Bearer — безопасный 500 до БД;
пользовательский JWT не авторизует эту ручку. Подробности — в
[проверке ключей](api-keys.md#межсервисная-аутентификация-и-сеть).

## Ошибки базы данных

UoW откатывает незавершённую транзакцию и закрывает сессию через `finally`.
Ошибки драйвера и SQLAlchemy распространяются без преобразования;
обработчиков событий engine и классификации по кодам PostgreSQL нет.

Необработанная ошибка БД использует существующий общий handler:
при `APP_DEBUG=false` возвращается безопасный ответ 500 `internal_error`.
`SQLAlchemyError` явно зарегистрирован на этом же handler. Поэтому ошибка
не пробрасывается повторно серверу для печати traceback: PostgreSQL `DETAIL`
может содержать хеш даже при `hide_parameters=True`. В лог записывается
только тип ошибки, например `Unhandled application error (IntegrityError).`,
без текста исключения, SQL-параметров и цепочки причин.
При `APP_DEBUG=true` сохраняется диагностический режим FastAPI.
Бизнес-исключения вроде `ConflictError` вызываются явно соответствующим
сценарием; автоматического преобразования ошибок БД в 409 или 503 нет.

В техническом сценарии `/ready` [проверка подключения](health.md) возвращает
булево состояние. При `False` маршрут явно вызывает HTTPException 503;
используется существующий `http_exception_handler` и код `service_unavailable`.
Эта локальная проверка не меняет обработку ошибок других запросов.

Проверка [логов аутентификации](../tests/test_auth_logging_postgres.py)
вызывает реальную ошибку уникальности хеша Refresh Token в PostgreSQL.
Она проверяет безопасный 500, rollback и отсутствие пароля, хешей,
Access/Refresh Tokens и приватного ключа в ответе и серверных логах.
При создании API Key ошибка записи/commit даёт безопасный 500 без ключа.
Тест [конфликта хеша](../tests/test_api_key_creation_postgres.py) проверяет
сохранность предыдущей записи и отсутствие полного ключа/хеша в ответе и логах.
Завершающий [сквозной тест](../tests/test_api_key_lifecycle_postgres.py)
дополнительно проверяет реальную ошибку PostgreSQL на границе ASGI-сервера:
она не выходит к серверному логгеру с traceback/DETAIL даже при SQL INFO.
Проверяются также JWT, Refresh Token, пароль и его хеш, приватный ключ
и сервисный секрет; конфликты не раскрывают их в ответах и логах.

## Стандартные ошибки

Для GitHub OAuth добавлен `GitHubError` с причиной из `GitHubOAuthError` и
отдельным `github_error_handler`. Текст внешних ошибок Authlib/HTTP не копируется
в исключение, ответ или лог. Ответ имеет Cache-Control: no-store.

| Причина | HTTP | Сообщение |
| --- | --- | --- |
| `access_denied` | 403 | `GitHub sign-in was cancelled.` |
| `invalid_state` | 400 | `Invalid or expired GitHub sign-in session. Please start again.` |
| `authentication_failed` | 400 | `GitHub sign-in failed.` |
| `provider_unavailable` | 503 | `GitHub is temporarily unavailable. Please try again later.` |

MismatchingStateError преобразуется в invalid_state; отказ обмена кода — в
authentication_failed; ошибка клиента/провайдера, rate limit, таймаут,
невалидный JSON/профиль — в provider_unavailable. GitHub API 401 также даёт
authentication_failed. Логи Authlib ограничены WARNING: DEBUG содержит verifier.
На публичном `/api/v1/auth/github/callback` этот же handler передаёт
контролируемые ошибки Frontend через oauth_error и 303 по API-контракту,
с no-store/no-referrer. URL берётся из кешируемого get_github_settings
в core/dependencies.py; настройки в app.state не сохраняются.
Таблица выше описывает JSON-ответы на остальных маршрутах.
State проверяется и при отмене; запись попытки удаляется через Authlib.
Необработанные ошибки БД/приложения возвращают прежний JSON 500.
По решению пользователя дополнительный middleware и фильтры логов
не добавляются: стандартный access log Uvicorn содержит query callback.

| HTTP | Код | Сообщение |
| --- | --- | --- |
| 400 | `bad_request` | Invalid request. |
| 401 | `unauthorized` | Authentication is required. |
| 403 | `forbidden` | You do not have permission to perform this operation. |
| 404 | `not_found` | The requested resource was not found. |
| 405 | `method_not_allowed` | This HTTP method is not supported for this endpoint. |
| 409 | `conflict` | A resource with these details already exists. |
| 422 | `validation_error` | Invalid request data. Check the submitted fields. |
| 429 | `too_many_requests` | Too many requests. Please try again later. |
| 500 | `internal_error` | Internal server error. Please try again later. |
| 503 | `service_unavailable` | Service temporarily unavailable. Please try again later. |

Эта таблица описывает преобразование ошибок. Наличие обработчика 429
не означает, что в приложении реализован rate limiting.
Для остальных HTTP-статусов используется `http_error`, а для неизвестных
статусов от 500 — `internal_error`; исходный статус сохраняется.
Сообщение `http_error` — `The request could not be completed.`;
для неизвестных статусов от 500 используется сообщение `internal_error` из таблицы.

`http_exception_handler` сохраняет заголовки исходного HTTPException,
включая `WWW-Authenticate`, `Allow` и `Retry-After`. Поле `detail` в публичный
ответ не переносится.

`request_validation_error_handler` возвращает 422 без тела исходного запроса,
входных значений и внутреннего описания ошибок Pydantic.

`unexpected_error_handler` возвращает безопасный ответ 500 для необработанных
исключений при `APP_DEBUG=false`. При включённом debug действует
диагностическое поведение FastAPI.

## Подключение и OpenAPI

`register_exception_handlers(application)` вызывается из фабрики `create_app`.
Функция регистрирует каждый handler и задаёт общую схему ответов 422 и 500
для добавляемых endpoints.

При реализации конкретного endpoint его бизнес-ошибки нужно отразить
в API-контракте и описании OpenAPI. Глобальная регистрация handler сама
по себе не описывает все возможные статусы конкретного endpoint.

## Как добавить исключение

1. Добавить класс в `core/exceptions.py`.
2. Реализовать для него отдельный handler в `api/handlers.py` с подходящим
   HTTP-статусом, стабильным кодом и понятным сообщением на английском языке.
3. Явно зарегистрировать handler в `register_exception_handlers`.
4. Добавить HTTP-тест ответа и проверить, что внутренние данные не раскрываются.
5. Обновить таблицу в этом документе и затронутый API-контракт.

Тест [test_exception_handlers.py](../tests/test_exception_handlers.py)
проверяет, что каждый кастомный класс имеет собственный зарегистрированный
handler. Новое исключение без отдельного handler приводит к падению теста.
