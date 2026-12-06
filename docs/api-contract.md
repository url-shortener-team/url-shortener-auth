# API-контракт Auth Service

**Статус: черновик для согласования с Frontend и Link Service.**
Методы, адреса и доступ взяты из ТЗ. DTO, успешные HTTP-статусы, имена cookies
и заголовков ниже предложены для реализации и ещё не согласованы с командами.
Авторизация и endpoints из раздела «Endpoints» пока не реализованы.
Технические `/health` и `/ready`, описанные отдельно ниже, реализованы.

Текущее устройство приложения описано в [архитектуре](architecture.md),
реализованный формат ошибок — в [обработке ошибок](errors.md).

## Реализованные технические endpoints

| Метод и адрес | Назначение | Ответ |
| --- | --- | --- |
| `GET /health` | Проверка самого API без БД | 200, `{"status":"ok"}` |
| `GET /ready` | Проверка API и подключения к PostgreSQL через `SELECT 1` | 200, `{"status":"ok"}`; при недоступности БД — 503 `ErrorResponse` с `code=service_unavailable` |

Авторизация не требуется; пути находятся вне `/api/v1/`. `/ready` не проверяет
таблицы или версии миграций. Подробности — в [проверках состояния](health.md).

## Общие правила бизнес-API

- Публичный префикс — `/api/v1/`, внутренний — `/internal/`.
- Тела запросов и ответов — JSON, кроме перенаправлений GitHub OAuth
  и ответов 204 без тела.
- Идентификаторы — строки UUID, даты — ISO 8601 в UTC.
- Username сравнивается без учёта регистра: `Alice` и `alice` — одно имя.
  Это правило согласовано пользователем и применяется к поиску и уникальности.
- Пользователь определяется по токену или API Key; `user_id` из тела запроса
  не используется для назначения владельца.
- Email и поля Google отсутствуют. Пароли, хеши и токены GitHub не возвращаются.

## DTO

| Имя | Поля |
| --- | --- |
| `CredentialsRequest` | `username: string`, `password: string` |
| `UserResponse` | `id: UUID`, `username: string`, `created_at: datetime` |
| `AuthResponse` | `access_token: string`, `token_type: "bearer"`, `expires_in: 900` |
| `CreateApiKeyRequest` | `name: string` |
| `ApiKeyResponse` | `id: UUID`, `name: string`, `created_at: datetime` |
| `CreatedApiKeyResponse` | Поля `ApiKeyResponse` и однократно возвращаемое `key: string` |
| `VerifyApiKeyRequest` | `api_key: string` |
| `VerifyApiKeyResponse` | `user_id: UUID` |
| `ErrorResponse` | `code: string`, `message: string` |

Пример ответа после входа:

```json
{
  "access_token": "<access-token>",
  "token_type": "bearer",
  "expires_in": 900
}
```

Refresh Token передаётся через HttpOnly cookie, а Access Token хранится
в памяти Frontend. Полный Refresh Token не включается в JSON-ответ.
Хеши API Keys, Refresh Tokens и паролей никогда не входят в DTO.

## Endpoints

| Метод и адрес | Доступ | Запрос | Предлагаемый успешный ответ |
| --- | --- | --- | --- |
| `POST /api/v1/auth/register` | Публичный | `CredentialsRequest` | 201, `AuthResponse` и cookie с Refresh Token |
| `POST /api/v1/auth/login` | Публичный | `CredentialsRequest` | 200, `AuthResponse` и cookie с Refresh Token |
| `POST /api/v1/auth/refresh` | Refresh Token и CSRF-защита | Cookie, без JSON-тела | 200, `AuthResponse` |
| `POST /api/v1/auth/logout` | Refresh Token и CSRF-защита | Cookie, без JSON-тела | 204, отзыв текущего Refresh Token и удаление cookie |
| `GET /api/v1/auth/me` | JWT | Без тела | 200, `UserResponse` |
| `POST /api/v1/api-keys` | JWT | `CreateApiKeyRequest` | 201, `CreatedApiKeyResponse` |
| `GET /api/v1/api-keys` | JWT | Без тела | 200, массив `ApiKeyResponse` действующих ключей владельца |
| `DELETE /api/v1/api-keys/{id}` | JWT | UUID в пути | 204, ключ становится недействительным |
| `POST /internal/api-keys/verify` | Межсервисная аутентификация | `VerifyApiKeyRequest` | 200, `VerifyApiKeyResponse` |
| `GET /api/v1/auth/github/login` | Публичный | Без тела | 302, переход на GitHub с state и PKCE S256 |
| `GET /api/v1/auth/github/callback` | Публичный callback | Query-параметры OAuth | 303, cookie с Refresh Token и переход во Frontend |

API Keys не заменяют JWT для управления ключами и вызова `/auth/me`:
для этих endpoints в ТЗ явно задан JWT. Scopes у API Keys отсутствуют.

## Контракт с Frontend

- Защищённые запросы используют `Authorization: Bearer <access_token>`.
- При регистрации и входе сервер устанавливает HttpOnly cookie
  с предлагаемым именем `refresh_token`.
- Refresh и logout отправляются с cookie и согласованной CSRF-защитой.
  Точный способ выдачи и проверки CSRF-токена ещё нужно определить.
- При истечении Access Token Frontend вызывает refresh и сохраняет новый
  Access Token в памяти. Срок Refresh Token по ТЗ — 7 дней.
- После logout Refresh Token недействителен, Frontend удаляет Access Token
  из памяти. Немедленный отзыв уже выданного JWT в текущий контракт не включён;
  срок Access Token — 15 минут.
- Для GitHub OAuth предлагается: callback устанавливает cookie, перенаправляет
  во Frontend, затем Frontend получает Access Token через refresh.
  Локальные токены не передаются в URL.
- Первый GitHub-вход создаёт локального пользователя, повторный находит его
  по числовому GitHub ID. Отмена или ошибка не создаёт сессию.

## Контракт с Link Service

### JWT

JWT проверяется локально по публичному ключу Auth Service. Допускается RS256;
приватный ключ остаётся только у Auth Service.

Предлагаемые обязательные claims:

| Claim | Значение |
| --- | --- |
| `sub` | UUID локального пользователя строкой |
| `iss` | `url-shortener-auth` |
| `aud` | `url-shortener-api` |
| `iat` | Время выпуска в Unix seconds |
| `exp` | Время истечения в Unix seconds, через 15 минут после выпуска |

Auth Service и Link Service должны использовать одинаковые issuer/audience.
Предлагаемый способ передачи публичного ключа — PEM-файл, доступный только
для чтения по `JWT_PUBLIC_KEY_PATH`. Отдельный endpoint ключей не добавляется.

### API Key

Предлагается принимать ключ в Link Service через `X-API-Key: <key>`.
Если одновременно переданы пользовательский JWT и API Key, предлагается
отклонять запрос с 400, чтобы источник идентичности был однозначным.

Для внутренней проверки предлагается:

```http
POST /internal/api-keys/verify
Authorization: Bearer <internal-service-token>
Content-Type: application/json

{"api_key": "<api-key>"}
```

В ответ возвращается только `user_id` владельца. Сервисный токен соответствует
конфигурации `INTERNAL_SERVICE_TOKEN`. Endpoint доступен только во внутренней
сети и не публикуется наружу. Отозванный ключ не проходит проверку.

Link Service не читает таблицы Auth Service. Недоступность проверки API Key
не должна приводить к разрешению запроса без подтверждения владельца.

## Ошибки

Уже реализован общий формат:

```json
{
  "code": "conflict",
  "message": "A resource with these details already exists."
}
```

Все сообщения ошибок (`message`) возвращаются на английском языке.
Коды и заголовки ошибок не зависят от текста сообщения.

| HTTP | Текущий код | Применение |
| --- | --- | --- |
| 400 | `bad_request` | Некорректный запрос |
| 401 | `unauthorized` | Требуется действительная авторизация |
| 403 | `forbidden` | Недостаточно прав |
| 404 | `not_found` | Ресурс не найден |
| 405 | `method_not_allowed` | Метод не поддерживается |
| 409 | `conflict` | Конфликт данных, например занятый username |
| 422 | `validation_error` | Ошибка валидации запроса |
| 429 | `too_many_requests` | Превышение лимита запросов, если такой лимит задан |
| 500 | `internal_error` | Внутренняя ошибка |
| 503 | `service_unavailable` | Зависимость временно недоступна |

Таблица описывает существующие обработчики, а не наличие всех перечисленных
ошибок у каждого будущего endpoint. Отдельный rate limiting в текущем плане
не реализуется. Для новых кастомных исключений нужны собственные handlers.
Секреты, тело запроса и внутренний текст исключений в ответ не копируются.

## Что согласовать до реализации соответствующих задач

- Для username: допустимые символы и минимальную длину;
  максимальная длина по ТЗ — 64. Для пароля — ограничения длины.
- Предлагаемые DTO, успешные статусы, claims JWT и способ передачи
  публичного ключа — с Frontend и Link Service.
- Имена, Path, Secure и SameSite cookies, разрешённые CORS origins
  и механизм CSRF-защиты — с Frontend.
- Нужна ли ротация Refresh Token при обновлении и как обрабатывать повторные
  или конкурентные refresh-запросы.
- Адрес возврата из GitHub OAuth и способ передачи ошибок/отмены во Frontend.
- Предлагаемые заголовки JWT/API Key и внутренней аутентификации — с Link Service.

Эти пункты не являются реализованными возможностями или утверждёнными
требованиями. Уточнения вносятся в контракт перед задачами, которые от них зависят.
