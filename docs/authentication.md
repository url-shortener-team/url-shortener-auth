# JWT-авторизация и текущий пользователь

Реализован `GET /api/v1/auth/me`. Он проверяет Access Token и возвращает
данные существующего пользователя. Выпуск токенов описан в
[регистрации](registration.md) и [входе по паролю](login.md).
Обновление сессии реализовано через [refresh](refresh.md);
[logout](logout.md) отзывает текущий Refresh Token и удаляет cookie.

## Запрос и ответ

Нужен ровно один заголовок `Authorization: Bearer <access_token>`.
Название схемы Bearer допускает любой регистр. Access Token из query,
cookie или тела не используется. Refresh Token не заменяет Access Token.
Для GET не нужны `Origin`, CSRF-заголовок и Refresh cookie.

Успех — HTTP 200 с `UserResponse`:

```json
{
  "id": "3e0cdf89-a4e8-4f61-a96b-9358cecb3500",
  "username": "Alice",
  "created_at": "2026-12-07T10:00:00Z"
}
```

Ответ содержит только `id`, `username` и `created_at` с часовым поясом.
Хеш пароля, GitHub ID и данные токенов не возвращаются.
Добавляется `Cache-Control: no-store`; новая cookie не устанавливается.
Для браузерного cross-origin запроса продолжают действовать
[правила CORS](browser-auth.md).

```bash
curl -i http://127.0.0.1:8000/api/v1/auth/me \
  -H 'Authorization: Bearer <access-token-from-register-or-login>'
```

В Swagger UI схема HTTP Bearer отображается через кнопку Authorize.
В неё передаётся Access Token, полученный при регистрации или входе.
OpenAPI помечает `/me` защищённым; регистрация и вход остаются публичными.

## Зависимости и слои

Все определения находятся в `core/dependencies.py`:

| Зависимость | Назначение |
| --- | --- |
| `BearerTokenDep` | Извлекает Bearer-токен, отклоняет отсутствующий, неверный или дублированный Authorization |
| `AccessTokenClaimsDep` | Через JWTManager проверяет токен и выдаёт `AccessTokenClaims` |
| `CurrentUserDep` | Вызывает AuthService с проверенным `sub` и выдаёт `UserResponse` |

Порядок: Bearer → проверка JWT → открытый UoW → сервис → репозиторий.
При отказе извлечения заголовка не загружаются JWT-ключи и настройки БД;
при неверном JWT настройки БД и UoW не запрашиваются.
Проверка токена выполняется через существующий JWTManager в рабочем потоке:
подпись, только RS256, точные issuer/audience, сроки, обязательные
`sub`, `iss`, `aud`, `iat`, `exp` и UUID в `sub`.
Подробности — в [криптографии](cryptography.md).

`get_current_user` передаёт UUID из проверенного `sub` в
`AuthService.get_current_user`. Сервис получает открытый UoW, использует
`uow.users.find_by_id` и преобразует ORM-модель в `UserResponse`.
Отсутствующая запись вызывает `AuthenticationError`, включая случай
удаления пользователя после выпуска токена.

Ручка `/me` принимает готовый `CurrentUserDep`. Эту зависимость можно
использовать в следующих защищённых endpoints, включая управление API Keys.
Сервис не открывает UoW повторно и не выполняет commit при чтении.
Refresh Tokens не проверяются и не изменяются: Access Token действует
самостоятельно до истечения своего срока, пока пользователь существует.

## Ошибки

Отсутствующий, неподходящий или дублированный Authorization, неверный JWT
и отсутствующий пользователь возвращают существующий 401:

```json
{"code":"unauthorized","message":"Authentication is required."}
```

Сохраняется `WWW-Authenticate: Bearer`; токены и внутренние причины отказа
не попадают в ответ. Ошибки ключей или репозитория дают безопасный 500
через общий handler при выключенном debug. Новых исключений и handlers нет.

## Проверки

```bash
uv run --locked pytest tests/test_current_user.py -q
RUN_POSTGRES_TESTS=1 uv run --locked pytest tests/test_current_user_postgres.py -q
```

Проверяются Bearer-заголовки, отказ до БД при неверном JWT, сроки, подпись,
issuer/audience, алгоритм и UUID, OpenAPI, оба источника Access Token
(регистрация/вход), существующий GitHub-аккаунт, удалённый пользователь,
отсутствие приватных полей, commit и изменения сессий при чтении.
Используются временные ключи и изолированная PostgreSQL.
