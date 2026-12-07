# Вход по паролю

`POST /api/v1/auth/login` проверяет username и пароль, выдаёт Access Token
и устанавливает HttpOnly Refresh cookie. Access Token можно использовать
для [получения текущего пользователя](authentication.md).
Обновление сессии реализовано через [refresh](refresh.md);
[logout](logout.md) отзывает текущий Refresh Token и удаляет cookie.

## Запрос и ответ

Запрос использует тот же `CredentialsRequest`, что и
[регистрация](registration.md): username 3–64 символа (`A–Z`, `a–z`, цифры,
`_`, `-`), пароль 15–128 символов, дополнительные поля запрещены.
Имя ищется без учёта регистра: `Alice`, `alice` и `ALICE` относятся
к одному аккаунту. Пароль проверяется точно, включая регистр, Unicode
и пробелы; обрезания или нормализации нет.

Access Token для входа не нужен. Обязательны разрешённый `Origin` и
`X-CSRF-Protection: 1`, как и для регистрации. Refresh cookie в запросе
не требуется. Успех — HTTP 200:

```json
{"access_token":"<access-token>","token_type":"bearer","expires_in":900}
```

Access Token — JWT RS256 с UUID существующего пользователя в `sub`.
Срок и `expires_in` берутся из одного `JWTManager`; по умолчанию 900 секунд.
Refresh Token передаётся только в cookie с флагом HttpOnly; её параметры
описаны в [браузерной схеме](browser-auth.md).
Ответ содержит `Cache-Control: no-store`. Пароль, его хеш, Refresh Token
и хеш Refresh Token в JSON не возвращаются.

## Сервис и хранение сессии

Ручка вызывает `AuthService.login`, который принимает уже открытый UoW,
JWTManager и AuthSettings. Все провайдеры и алиасы находятся в
`core/dependencies.py`.

1. `uow.users.find_by_username` находит пользователя без учёта регистра.
2. `verify_password` проверяет Argon2id в рабочем потоке. Если пользователя
   или парольного хеша нет, выполняется Argon2id-хеширование с отбрасыванием
   результата, затем возвращается тот же отказ. Это убирает быстрый отказ
   на этих ветках, но не гарантирует постоянное время ответа.
3. При верном пароле общий с регистрацией `_create_session` генерирует
   Refresh Token и сохраняет только SHA-256 и срок через `uow.refresh_tokens`.
   Срок равен `AUTH_REFRESH_TOKEN_TTL_SECONDS` от создания; по умолчанию 7 дней.
4. Выпускается JWT, формируется внутренний `SessionTokens`, явно вызывается
   `await uow.commit()`. Затем HTTP-слой формирует cookie и JSON.

Каждый успешный вход создаёт отдельную сессию. Существующие Refresh Tokens
не отзываются; в текущем браузере cookie заменяется новым значением.
Имя, парольный хеш и GitHub ID пользователя не меняются. Аккаунт без
парольного хеша, например созданный через GitHub, не допускает парольный вход.
При наличии парольного хеша наличие GitHub ID само по себе входу не мешает.

При ошибке записи токена, выпуска JWT или commit открытая транзакция
откатывается при выходе UoW. Новая cookie не устанавливается. Схема БД,
миграции и настройки для этого этапа не менялись.

## Ошибки

Неизвестное имя, неверный пароль, отсутствующий или повреждённый парольный
хеш возвращают одинаковый 401 через существующий `AuthenticationError`:

```json
{"code":"unauthorized","message":"Authentication is required."}
```

Заголовок ответа — `WWW-Authenticate: Bearer`. Сессия не создаётся,
существующая cookie не удаляется и не заменяется.
Отказ CSRF возвращает 403 `csrf_failed`, неверное тело — 422 `validation_error`,
внутренняя ошибка — безопасный 500 `internal_error`.

## Локальная проверка

После настройки PostgreSQL, PEM-ключей и разрешённого origin по
[инструкции регистрации](registration.md#зависимости-и-настройка)
выполните запрос для уже созданного пользователя:

```bash
curl -i http://127.0.0.1:8000/api/v1/auth/login \
  -H 'Origin: http://localhost:5173' \
  -H 'X-CSRF-Protection: 1' \
  -H 'Content-Type: application/json' \
  --data '{"username":"alice","password":"example-password-for-registration"}'
```

## Проверки

```bash
uv run --locked pytest tests/test_login.py -q
RUN_POSTGRES_TESTS=1 uv run --locked pytest tests/test_login_postgres.py -q
```

Проверяются HTTP-контракт, CSRF, валидация, case-insensitive поиск,
реальные Argon2id/JWT, отдельные сессии и их хеши/сроки,
одинаковые отказы и rollback при сбоях. Используются временные ключи
и изолированная PostgreSQL; рабочие секреты и БД не меняются.
