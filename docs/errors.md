# Ошибки и исключения

## Формат ответа

Ошибки возвращаются как JSON по схеме
[ErrorResponse](../src/schemas/errors.py):

```json
{
  "code": "not_found",
  "message": "Запрашиваемый ресурс не найден."
}
```

`code` — стабильный код для программной обработки, `message` — понятное
пользователю сообщение на русском языке. Текст исключения и данные запроса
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

Бизнес-код выбрасывает исключение, а HTTP-слой выбирает статус и сообщение.
Например, `raise NotFoundError()` приводит к ответу из примера выше.
Переданный в исключение текст не подменяет публичное сообщение.

`ApplicationError` — базовый класс. У него также есть собственный обработчик.
`AuthenticationError` возвращает заголовок `WWW-Authenticate: Bearer`.

Методы `get...` [репозиториев](repositories.md) для одиночной записи вызывают
`NotFoundError`, если запись отсутствует. Они используют существующий
`not_found_error_handler`; методы `find_...` возвращают `None`.
Методы отзыва также вызывают `NotFoundError` для отсутствующей записи,
а отзыв API Key — и при несовпадении владельца. Получение списка ключей
при отсутствии записей возвращает пустой список.

## Стандартные ошибки

| HTTP | Код | Ситуация |
| --- | --- | --- |
| 400 | `bad_request` | Некорректный запрос |
| 401 | `unauthorized` | Требуется авторизация |
| 403 | `forbidden` | Недостаточно прав |
| 404 | `not_found` | Не найден ресурс или маршрут |
| 405 | `method_not_allowed` | Метод не поддерживается для адреса |
| 409 | `conflict` | Конфликт данных |
| 422 | `validation_error` | Ошибка валидации запроса |
| 429 | `too_many_requests` | Превышен заданный лимит запросов |
| 500 | `internal_error` | Внутренняя ошибка |
| 503 | `service_unavailable` | Сервис временно недоступен |

Эта таблица описывает преобразование ошибок. Наличие обработчика 429
не означает, что в приложении реализован rate limiting.
Для остальных HTTP-статусов используется `http_error`, а для неизвестных
статусов от 500 — `internal_error`; исходный статус сохраняется.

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
   HTTP-статусом, стабильным кодом и понятным сообщением.
3. Явно зарегистрировать handler в `register_exception_handlers`.
4. Добавить HTTP-тест ответа и проверить, что внутренние данные не раскрываются.
5. Обновить таблицу в этом документе и затронутый API-контракт.

Тест [test_exception_handlers.py](../tests/test_exception_handlers.py)
проверяет, что каждый кастомный класс имеет собственный зарегистрированный
handler. Новое исключение без отдельного handler приводит к падению теста.
