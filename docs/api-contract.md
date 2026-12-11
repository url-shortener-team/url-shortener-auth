# API-контракт Auth Service

**Реализованы регистрация, вход по паролю, refresh, logout, /me, GitHub-вход, управление и внутренняя проверка API Keys, /health и /ready.**

`POST /api/v1/auth/register` создаёт пользователя и сессию, возвращает
Access Token и HttpOnly Refresh cookie. `POST /api/v1/auth/login` проверяет
пароль существующего пользователя и выдаёт новую сессию. Схемы, JWT, CORS
и CSRF подключены к обеим операциям. `GET /api/v1/auth/me` проверяет JWT
и возвращает публичные данные пользователя. `POST /api/v1/auth/refresh`
ротирует Refresh Token и выдаёт новую пару токенов.
`POST /api/v1/auth/logout` отзывает текущий Refresh Token и удаляет cookie.
`POST /api/v1/api-keys` создаёт пользовательский ключ по JWT.
`GET /api/v1/api-keys` возвращает метаданные действующих ключей владельца.
`DELETE /api/v1/api-keys/{id}` отзывает собственный ключ по JWT.
`POST /internal/api-keys/verify` проверяет API Key по сервисному Bearer-токену.
`GET /api/v1/auth/github/login` начинает OAuth через редирект на GitHub.
`GET /api/v1/auth/github/callback` завершает вход, устанавливает Refresh cookie
и перенаправляет во Frontend.
Интеграционное согласование DTO, issuer/audience и браузерных параметров
с Frontend/Link Service ещё впереди; GitHub OAuth описан ниже. Подробности — в [регистрации](registration.md)
и [входе по паролю](login.md), проверка JWT и `/me` — в
[авторизации](authentication.md), ротация — в [обновлении сессии](refresh.md),
выход — в [завершении сессии](logout.md).
Для задачи #7 подключены POST создания, GET списка и DELETE отзыва ключей.
Внутренний verify тоже реализован. Контракт — в [API Keys](api-keys.md).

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
- Для задачи #6 пользователь согласовал username длиной 3–64 символа
  из латинских букв, цифр, `_`, `-` и пароль длиной 15–128 символов
  без обязательного набора спецсимволов. Эти ограничения реализованы
  в `CredentialsRequest`; регистр username, пробелы и регистр пароля
  не изменяются. Пробелы в username отклоняются, в пароле сохраняются.
- Для новых GitHub-аккаунтов согласован служебный username `github:<id>`.
  Он не пересекается с парольными именами: CredentialsRequest запрещает
  двоеточие. UserResponse сохраняет прежнюю схему и может возвращать это
  служебное имя в поле username. Сопоставление идёт только по GitHub ID.
- Пользователь определяется по токену или API Key; `user_id` из тела запроса
  не используется для назначения владельца.
- Email и поля Google отсутствуют. Пароли, хеши и токены GitHub не возвращаются.

## DTO

| Имя | Поля |
| --- | --- |
| `CredentialsRequest` | `username: string`, `password: string` |
| `UserResponse` | `id: UUID`, `username: string`, `created_at: datetime` |
| `AuthResponse` | `access_token: string`, `token_type: "bearer"`, `expires_in: положительное целое`, по умолчанию `900` |
| `CreateApiKeyRequest` | `name: string`, 1–100 символов после обрезания пробелов по краям |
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

Первые три схемы реализованы в [schemas/auth.py](../src/schemas/auth.py).
Внутренний SessionTokens содержит Access/Refresh как SecretStr и expires_in;
сервис возвращает его только HTTP-слою, он не является публичным ответом.
`CredentialsRequest` отклоняет дополнительные поля, например `email`.
Пароль имеет тип `SecretStr`: он маскируется в `repr` и JSON-сериализации
схемы; для проверки хеша сервису понадобится явно получить исходное значение.
`AuthResponse` содержит непустой Access Token и скрывает его только в `repr`:
JSON-ответ должен передавать токен клиенту.
`UserResponse` извлекает из ORM только `id`, `username`, `created_at`;
дата обязана содержать часовой пояс. Пять DTO для API Keys реализованы
в [schemas/api_keys.py](../src/schemas/api_keys.py), подключена ручка создания ключа.
`VerifyApiKeyRequest.api_key` — непустой `SecretStr` без нормализации.
`CreatedApiKeyResponse.key` включён в JSON создания и скрыт в `repr`.
Запросы создания/проверки отклоняют дополнительные поля, включая `user_id`.

## Endpoints

| Метод и адрес | Доступ | Запрос | Успешный ответ | Статус |
| --- | --- | --- | --- | --- |
| `POST /api/v1/auth/register` | Публичный | `CredentialsRequest` | 201, `AuthResponse` и cookie с Refresh Token | Реализован |
| `POST /api/v1/auth/login` | Публичный | `CredentialsRequest` | 200, `AuthResponse` и cookie с Refresh Token | Реализован |
| `POST /api/v1/auth/refresh` | Refresh Token и CSRF-защита | Cookie, без JSON-тела | 200, `AuthResponse` и новая Refresh cookie | Реализован |
| `POST /api/v1/auth/logout` | Refresh Token и CSRF-защита | Cookie, без JSON-тела | 204, отзыв текущего Refresh Token и удаление cookie | Реализован |
| `GET /api/v1/auth/me` | JWT | Без тела | 200, `UserResponse` | Реализован |
| `POST /api/v1/api-keys` | JWT | `CreateApiKeyRequest` | 201, `CreatedApiKeyResponse` | Реализован |
| `GET /api/v1/api-keys` | JWT | Без тела | 200, массив `ApiKeyResponse` действующих ключей владельца | Реализован |
| `DELETE /api/v1/api-keys/{id}` | JWT | UUID в пути | 204, ключ становится недействительным | Реализован |
| `POST /internal/api-keys/verify` | Межсервисная аутентификация | `VerifyApiKeyRequest` | 200, `VerifyApiKeyResponse` | Реализован |
| `GET /api/v1/auth/github/login` | Публичный | Без тела | 302, переход на GitHub с state и PKCE S256 | Реализован |
| `GET /api/v1/auth/github/callback` | Публичный callback | Query-параметры OAuth | 303, cookie с Refresh Token и переход во Frontend | Реализован |

API Keys не заменяют JWT для управления ключами и вызова `/auth/me`:
для этих endpoints в ТЗ явно задан JWT. Scopes у API Keys отсутствуют.
Создание ключа требует только Bearer JWT, без Refresh cookie и CSRF-заголовка;
возвращает `Cache-Control: no-store` и не устанавливает cookie.
Список также требует Bearer JWT и возвращает `Cache-Control: no-store`.
В нём только `id`, `name`, `created_at` действующих ключей владельца;
сортировка — `created_at`, затем UUID. Пустой результат — 200 с `[]`.
Отзыв собственного ключа возвращает 204 без тела и `Cache-Control: no-store`;
повторный отзыв сохраняет первую дату. Чужой/неизвестный UUID — одинаковый 404,
некорректный UUID — 422. Запись хранится с `revoked_at`, в список не попадает.

## Контракт с Frontend

- Защищённые запросы используют `Authorization: Bearer <access_token>`.
- При регистрации и входе сервер устанавливает HttpOnly cookie
  с именем из AUTH_COOKIE_NAME, по умолчанию `refresh_token`.
- Refresh и logout отправляются с cookie и согласованной CSRF-защитой.
  Реализована зависимость auth-роутера: точная проверка разрешённого `Origin`,
  обязательный `X-CSRF-Protection: 1`. Она применяется к изменяющим запросам,
  в том числе register и login. Неизвестный, отсутствующий, `null`
  или дублированный Origin и неверный/отсутствующий/дублированный CSRF-заголовок
  дают 403 `csrf_failed` до бизнес-операции. CORS использует тот же список
  разрешённых origins; preflight-отказ даёт 400 `cors_rejected`.
- В `AuthSettings` подготовлены defaults: имя cookie `refresh_token`,
  Path `/api/v1/auth`, `Secure=true`, `SameSite=lax`, host-only cookie
  без общего Domain. В функциях установки и удаления cookie HttpOnly обязателен,
  а ответы получают Cache-Control: no-store.
  Origins по умолчанию пусты: домены Frontend пользователь пока не выбрал.
  CORS и cookie подключены к регистрации, входу, refresh и logout.
  Подробности — в [браузерной схеме](browser-auth.md).
- При истечении Access Token Frontend вызывает refresh и сохраняет новый
  Access Token в памяти. Срок Refresh Token по ТЗ — 7 дней.
- Пользователь согласовал ротацию: при успешном refresh старый Refresh Token
  отзывается, новый устанавливается в HttpOnly cookie со сроком действия
  **7 дней с момента обновления**. Ротация реализована одной транзакцией
  под блокировкой строки: два запроса с одним токеном дают один 200 и один 401.
  Неуспешный refresh не устанавливает и не удаляет cookie.
- После logout Refresh Token недействителен, Frontend удаляет Access Token
  из памяти. Немедленный отзыв уже выданного JWT в текущий контракт не включён;
  срок Access Token — 15 минут.
- Logout известного токена, включая истёкший или уже отозванный, возвращает
  204 без тела и удаляет cookie. Отсутствующая/пустая cookie или неизвестный
  токен дают 401 без удаления cookie. Остальные сессии не отзываются.
- Контракт GitHub OAuth: callback устанавливает cookie, перенаправляет
  во Frontend, затем Frontend получает Access Token через refresh.
  Локальные токены не передаются в URL.
- По решению пользователя от 11.12.2026 временные OAuth-данные будут храниться
  через `request.session` в отдельной подписанной HttpOnly cookie, без новой
  таблицы PostgreSQL. Authlib проверяет ожидаемый `state`, middleware — возраст подписи cookie,
  удаляет OAuth-данные из session и использует PKCE S256. Удаление cookie
  не гарантирует отклонение ранее скопированной cookie; серверного учёта
  использования `state` не будет. SessionMiddleware и Authlib подключены,
  маршруты пока не реализованы; с части 3 state/PKCE и обмен кода выполняет Authlib;
  этапы и ограничения — в [плане](github-oauth.md).
- Первый GitHub-вход создаёт локального пользователя, повторный находит его
  по числовому GitHub ID. Отмена или ошибка не создаёт сессию.

## Контракт GitHub OAuth

Статус: конфигурация и внутренние DTO добавлены в части 1 задачи #8;
SessionMiddleware — в части 2, стандартный OAuth-клиент Authlib и получение
профиля — в части 3. В части 4 подключён `/github/login`,
в части 6 — `/github/callback`. Оба маршрута реализованы;
Ручную проверку с реальным GitHub OAuth App пользователь подтвердил 11.12.2026;
автотесты используют подмену провайдера.

В части 5 реализован сервис `AuthService.login_with_github`: он получает
профиль, атомарно создаёт/получает пользователя по числовому GitHub ID
и сохраняет наш Refresh Token. Метод возвращает SecretStr, JWT не выпускает.
Callback вызывает этот сервис и устанавливает cookie только после успешного commit.

- `GET /api/v1/auth/github/login` — переход браузера, без JSON-тела и JWT;
  создаёт временную OAuth-секцию session и возвращает 302 на GitHub с
  Cache-Control: no-store. Callback-адрес берётся только из GITHUB_REDIRECT_URI.
  Необъявленные query-параметры игнорируются и не могут подменить return_to,
  redirect_uri, client_id, state, scopes или PKCE. Существующая Refresh cookie
  сохраняется. Для начала входа не нужны JWT, CSRF-заголовок или БД;
  внешний HTTP-запрос к GitHub на этом шаге не выполняется.
- `GET /api/v1/auth/github/callback` — возвращаемые GitHub query-параметры
  `state` и `code` либо `state` и `error`: каждый параметр непустой и указан
  ровно один раз, code и error взаимоисключающие. Сначала проверяется state,
  в том числе при отмене. Неверные параметры отклоняются до GitHub HTTP
  и создания сервиса/UoW. При корректной попытке код обменивается с PKCE;
  создаётся наша Refresh cookie и возвращается 303
  на `GITHUB_FRONTEND_REDIRECT_URI` без токенов в URL.
- Frontend после успешного перехода вызывает `POST /api/v1/auth/refresh`
  с `credentials: include`, разрешённым Origin и `X-CSRF-Protection: 1`.
  Он получает Access Token в JSON и сохраняет его в памяти. Этот вызов
  использует существующую ротацию Refresh Token и срок семь дней от обновления.
- При контролируемой ошибке OAuth callback возвращает 303 на тот же
  фиксированный Frontend URL с одним безопасным `oauth_error`. Новая сессия
  не создаётся. Сырые ошибки GitHub, код авторизации, state и секреты в этот
  адрес не копируются. Необработанные ошибки БД/приложения используют
  существующий безопасный 500 в формате `ErrorResponse`.
- OAuth GET-запросы защищаются session/state и PKCE; требовать от перехода
  с GitHub браузерный заголовок `X-CSRF-Protection` не предполагается.
- Успешный и контролируемый ошибочный 303 содержат `Cache-Control: no-store`
  и `Referrer-Policy: no-referrer`. Запись указанного state удаляется через
  Authlib при обработке попытки, в том числе при отмене и ошибках.
  Неверный state не удаляет другую действующую попытку.
- По решению пользователя нет дополнительного callback middleware или
  маскирования логов. Стандартный access log Uvicorn сохраняет query code/state.
  Дополнительные заголовки callback не гарантируются на необработанном 500.

Значения `oauth_error` определены в `GitHubOAuthError`:

| Код | Ситуация |
| --- | --- |
| `access_denied` | GitHub сообщил об отмене при корректной session/state |
| `invalid_state` | Отсутствующая, повреждённая или истёкшая OAuth-session, отсутствующий либо несовпадающий state |
| `authentication_failed` | При корректной session отсутствует допустимый code, параметры противоречат друг другу либо GitHub отклонил обмен кода |
| `provider_unavailable` | Таймаут, недоступность, rate limit или некорректный ответ GitHub |

Frontend отображает собственный текст по коду. С части 3 адаптер использует
GitHubError с enum-причиной и отдельным handler. На callback он преобразует
контролируемые ошибки в описанные выше 303; на других маршрутах возвращает JSON. Подробности — в [ошибках](errors.md).

Внутренние DTO в [schemas/github.py](../src/schemas/github.py):

| DTO | Данные и назначение |
| --- | --- |
| `GitHubProfile` | `id`: положительный строгий integer до `2^63−1`, `login`: строка 1–64; остальные поля ответа GitHub игнорируются и не сохраняются в DTO |

GitHubProfile используется внутри Auth Service, не является публичным ответом.
Ручка получает id/login через GitHubProfileDep (get_github_profile) из
core/dependencies.py; провайдер вызывает стандартный Authlib userinfo.
OAuthSessionData и ручные helpers удалены в части 3: формат session, state,
PKCE и обмен кода принадлежат Authlib; срок ограничивается подписью cookie.
Ограничения cookie-replay описаны в
[плане GitHub OAuth](github-oauth.md#ограничение-одноразовости).

## Контракт с Link Service

### JWT

JWT проверяется локально по публичному ключу Auth Service. Используется RS256;
приватный ключ остаётся только у Auth Service.

Для реализации JWT выбраны следующие обязательные claims;
согласование значений issuer/audience с Link Service ещё впереди:

| Claim | Значение |
| --- | --- |
| `sub` | UUID локального пользователя строкой |
| `iss` | `url-shortener-auth` |
| `aud` | `url-shortener-api` |
| `iat` | Время выпуска в Unix seconds |
| `exp` | Время истечения в Unix seconds, через 15 минут после выпуска |

Auth Service и Link Service должны использовать одинаковые issuer/audience.
Defaults `JWTSettings`: алгоритм строго RS256, issuer `url-shortener-auth`,
audience `url-shortener-api`, срок Access Token 900 секунд.
PEM-содержимое передаётся через `JWT_PRIVATE_KEY` и `JWT_PUBLIC_KEY`.
Приватный ключ хранится в `SecretStr` и остаётся у Auth Service; Link Service
получает только публичный ключ через свою конфигурацию. Отдельный endpoint
ключей не добавляется. `JWTSettings` проверяет непустое значение,
а реализованный `JWTManager` проверяет PEM, RSA-пару и размер от 2048 бит.
Выпуск JWT подключён к регистрации и входу; проверка JWT и `/me`
подключены через `CurrentUserDep` в части 6. Отсутствующий или неверный токен
и удалённый пользователь дают 401. Подробности — в
[документации криптографии](cryptography.md).

Регистрация возвращает 409 при занятом username, вход — 401 при неверных
учётных данных; обе операции возвращают 403 при отказе CSRF и 422 при
неверном запросе. Неизвестный username и неверный пароль при login
возвращают одинаковый 401; парольный вход в аккаунт без пароля тоже даёт
этот ответ. Ошибки используют существующий `ErrorResponse`.
Refresh отклоняет отсутствующий, неизвестный, истёкший, отозванный и заменённый
Refresh Token с одинаковым 401. Новые бизнес-обработчики на этом этапе не добавлялись.

### API Key

Согласовано принимать ключ в Link Service через `X-API-Key: <key>`.
Формат — `usk_` + 32 случайных байта в base64url без padding;
в БД сохраняется SHA-256 полного ключа. Срока истечения и scopes нет.
Если одновременно переданы пользовательский JWT и API Key, предлагается
отклонять запрос с 400, чтобы источник идентичности был однозначным.

Реализованный запрос внутренней проверки:

```http
POST /internal/api-keys/verify
Authorization: Bearer <internal-service-token>
Content-Type: application/json

{"api_key": "<api-key>"}
```

В ответ возвращается только `user_id` владельца. Сервисный токен соответствует
конфигурации `INTERNAL_SERVICE_TOKEN`. Сервисный токен проверяется до БД
через `secrets.compare_digest`; неверный/отсутствующий
сервисный токен и недействительный API Key дают 401.
Непустой API Key неверного формата, неизвестный или отозванный — одинаковый 401;
пустой ключ, неверный тип или дополнительные поля — 422.
Verify не использует пользовательский JWT, не вызывает commit и возвращает
только `user_id` с `Cache-Control: no-store`. В OpenAPI — `InternalServiceBearer`.
Чужой/неизвестный UUID при отзыве — 404, повторный отзыв собственного ключа — 204.

Сетевую изоляцию согласовано обеспечить на reverse proxy при интеграции:
закрыть внешний доступ к `/internal/*` и доступ извне к прямому порту
Auth Service. Link Service использует внутренний адрес. Сейчас эти сетевые
правила не настроены, дополнительные сервисы в Compose не добавляются.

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

- Предлагаемые DTO, успешные статусы, claims JWT и способ передачи
  публичного ключа — с Frontend и Link Service.
- Имена, Path, Secure и SameSite cookies, разрешённые CORS origins
  и механизм CSRF-защиты — с Frontend.
- Координация конкурентных refresh-запросов во Frontend с учётом одноразовой ротации.
- Фактические адреса GitHub callback/Frontend, регистрация OAuth App и реализация
  страницы Frontend по контракту `oauth_error`; домены пока не выбраны.
- Подтверждение согласованного контракта `X-API-Key` и межсервисного Bearer
  с командой Link Service; сетевые правила для `/internal/*` при развёртывании.

Эти пункты не являются реализованными возможностями или утверждёнными
требованиями. Уточнения вносятся в контракт перед задачами, которые от них зависят.
