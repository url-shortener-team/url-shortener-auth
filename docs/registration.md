# Регистрация

Реализован `POST /api/v1/auth/register`. Он создаёт пользователя и сессию,
выдаёт Access Token и устанавливает Refresh cookie. Также реализован
[вход по паролю](login.md) и [получение текущего пользователя](authentication.md);
[refresh](refresh.md) обновляет сессию, [logout](logout.md) завершает её.

## Запрос и ответ

Тело — JSON по `CredentialsRequest`. Username: 3–64 символа, латинские
буквы, цифры, `_`, `-`; пароль: 15–128 символов. Значения не обрезаются
и не меняют регистр. Email и другие дополнительные поля отклоняются.

Для браузерной регистрации обязательны разрешённый `Origin` и
`X-CSRF-Protection: 1`. Регистрация доступна без Access Token.
Успешный ответ — HTTP 201:

```json
{"access_token":"<access-token>","token_type":"bearer","expires_in":900}
```

Refresh Token передаётся только в HttpOnly cookie по настройкам `AUTH_COOKIE_*`;
по умолчанию имя `refresh_token`, Path `/api/v1/auth`, срок 604800 секунд.
Ответ имеет `Cache-Control: no-store`. В JSON нет пароля, его хеша,
Refresh Token или хеша токена. Access Token содержит UUID нового пользователя
в `sub` и стандартные claims из [API-контракта](api-contract.md).

Время Access Token и `expires_in` берутся из одного `JWTManager`;
по умолчанию это 900 секунд. Серверный срок Refresh Token равен
`AUTH_REFRESH_TOKEN_TTL_SECONDS` от момента создания сессии.

## Сервис и транзакция

Поток вызовов: HTTP-ручка → `AuthService.register` → открытый UoW → репозитории.
Сервис получает уже открытый UoW через `UOWDep` и не открывает его повторно.

1. Argon2id вычисляет хеш пароля в рабочем потоке.
2. `uow.users.create_with_unique_username` выполняет INSERT с
   `ON CONFLICT (lower(username)) DO NOTHING RETURNING ...`.
3. Если запись не создана из-за занятого username, репозиторий вызывает
   существующий `ConflictError`. Имена сравниваются без учёта регистра;
   существующие пароль и GitHub ID не изменяются.
4. Общий `AuthService._create_refresh_token` генерирует Refresh Token,
   сохраняет его SHA-256 и срок через `uow.refresh_tokens`, возвращает SecretStr
   без commit. Затем `_create_session` выпускает JWT RS256.
5. Формируется внутренний `SessionTokens`, затем выполняется явный
   `await uow.commit()`. HTTP-слой получает токены и формирует cookie/JSON.

Пользователь и Refresh Token сохраняются одной транзакцией. Ошибки до commit
оставляют транзакцию незавершённой, и зависимость UoW откатывает её при выходе.
Тестами проверены сбои сохранения токена, выпуска JWT и commit.

Параллельные регистрации одного имени дают один 201 и один 409. Разрешение
конфликта выполняет PostgreSQL; проверки существования имени перед INSERT
и классификации SQLSTATE нет. Остальные ошибки БД распространяются как есть.
Модели и миграции не менялись; записи находятся только в схеме `auth`.

## Ошибки

| HTTP | Код | Причина |
| --- | --- | --- |
| 403 | `csrf_failed` | Нет разрешённого Origin или правильного CSRF-заголовка |
| 409 | `conflict` | Username уже занят, в том числе GitHub-аккаунтом |
| 422 | `validation_error` | Данные не соответствуют CredentialsRequest |
| 500 | `internal_error` | Внутренняя ошибка или неверная конфигурация зависимости |

Используются существующие handlers и английские сообщения. Ошибки не
устанавливают новую Refresh cookie и не возвращают введённый пароль.

## Зависимости и настройка

`get_auth_service` и алиас `AuthServiceDep` расположены в `core/dependencies.py`.
Провайдер собирает `AuthService`
из `UOWDep`, `JWTManagerDep` и `AuthSettingsDep`.
`get_jwt_settings` и `get_jwt_manager` находятся в `core/dependencies.py`:
они кешируют конфигурацию и RSA-ключи в процессе, не используют `app.state`.
Синхронный провайдер JWTManager вызывается FastAPI в рабочем потоке.

Для регистрации нужны рабочие PostgreSQL и пара PEM-ключей из
`JWT_PRIVATE_KEY`/`JWT_PUBLIC_KEY`. Все `JWT_*` передаются Auth Service
через окружение Compose; отдельные файлы ключей не используются.
Ключи загружаются при первом обращении к JWT-зависимости. `/health` и `/ready`
по-прежнему не требуют ключей, `/ready` проверяет только API и PostgreSQL.

Пустые или некорректные ключи не позволяют выполнить регистрацию;
безопасный HTTP-ответ — 500. Заглушки из `.env.example` нужно заменить.
Команды генерации — в [криптографии](cryptography.md#создание-ключей-для-окружения).
После изменения конфигурации процесс нужно перезапустить.

Для локального Frontend, например на порту 5173:

```dotenv
AUTH_ALLOWED_ORIGINS=["http://localhost:5173"]
AUTH_COOKIE_SECURE=false
```

После настройки ключей и PostgreSQL можно проверить регистрацию:

```bash
curl -i http://127.0.0.1:8000/api/v1/auth/register \
  -H 'Origin: http://localhost:5173' \
  -H 'X-CSRF-Protection: 1' \
  -H 'Content-Type: application/json' \
  --data '{"username":"Alice","password":"example-password-for-registration"}'
```

Этот запрос создаёт аккаунт; повторное использование имени даст 409.
Параметры cookie/CORS — в [браузерной схеме](browser-auth.md), все переменные —
в [конфигурации](configuration.md).

## Проверки

```bash
uv run --locked pytest tests/test_registration.py -q
RUN_POSTGRES_TESTS=1 uv run --locked pytest tests/test_registration_postgres.py -q
```

Интеграционные тесты используют отдельную БД и временные RSA-ключи в памяти.
Они проверяют подпись JWT, хеш пароля, запись сессии, case-insensitive
конфликт, конкурентную регистрацию и атомарный rollback. Рабочие секреты
и пользовательские БД не используются.
