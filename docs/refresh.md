# Обновление сессии

`POST /api/v1/auth/refresh` атомарно заменяет Refresh Token и выдаёт
Access Token. Регистрация и вход описаны в [регистрации](registration.md)
и [входе по паролю](login.md). Отзыв текущего токена описан в [logout](logout.md).

## Запрос и ответ

Токен принимается только из HttpOnly cookie с именем `AUTH_COOKIE_NAME`
(по умолчанию `refresh_token`). JSON-тело не требуется и не используется
для передачи токена. Access Token для refresh не нужен: его отсутствие
или истечение не мешает обновить действующую сессию.
Обязательны разрешённый `Origin` и `X-CSRF-Protection: 1`.
Браузер отправляет cookie через `credentials: "include"`.

Успех — HTTP 200:

```json
{"access_token":"<access-token>","token_type":"bearer","expires_in":900}
```

Новый Refresh Token устанавливается в HttpOnly cookie; в JSON его нет.
Сохраняются настроенные имя, Path, Secure и SameSite, обновляется Max-Age.
Ответ содержит `Cache-Control: no-store`.
Настройки cookie и CORS — в [браузерной схеме](browser-auth.md).

Срок нового Refresh Token — `AUTH_REFRESH_TOKEN_TTL_SECONDS` от обновления,
по умолчанию **7 дней с момента каждого успешного refresh**.
Срок не наследуется от старого токена. Access Token выпускается тем же
JWTManager, что используется регистрацией и входом; по умолчанию 15 минут.

## Транзакция и конкурентные запросы

`RefreshTokenDep` в `core/dependencies.py` извлекает cookie; отсутствующее
или пустое значение вызывает существующий `AuthenticationError` до создания
AuthService и UoW. Сервис принимает уже открытый UoW.

1. `AuthService.refresh` вычисляет SHA-256 полученного токена.
2. `uow.refresh_tokens.find_by_hash_for_update` ищет запись по хешу
   через `SELECT … FOR UPDATE`. Блокировка строки удерживается до конца
   транзакции. Репозиторий возвращает запись или `None`, без проверки срока.
3. После получения блокировки сервис проверяет наличие записи,
   `revoked_at is None` и `expires_at > now` в UTC. Токен с `expires_at == now`
   уже недействителен; время проверяется после ожидания блокировки.
4. Сервис отзывает старый токен и через общий `_create_session` создаёт
   новый Refresh Token и JWT. В БД сохраняются только хеш, владелец и срок.
5. Явный `await uow.commit()` фиксирует обе записи. После успеха HTTP-слой
   устанавливает новую cookie и возвращает Access Token.

Если запись новой сессии, отзыв, подпись JWT или commit завершаются ошибкой,
выход из UoW откатывает транзакцию: старый токен остаётся действующим,
нового в БД нет. Схема БД и миграции не менялись.

Два запроса с одним токеном выполняются последовательно под блокировкой.
После успешного commit первого второй видит отзыв и получает 401.
При повторном использовании старого токена действующий новый токен
не отзывается. Остальные сессии пользователя тоже не затрагиваются.
Frontend должен объединять одновременные попытки refresh для одной сессии.
Для конкуренции с выходом действует тот же порядок блокировки;
детали — в [logout](logout.md#взаимодействие-с-refresh-и-jwt).

Неуспешный ответ не меняет cookie: запоздавший 401 не должен затереть
новое значение от успешного конкурентного запроса.
Уже выданные Access Tokens продолжают действовать до истечения срока;
Refresh Token проверяется отдельно от JWT. Проверка профиля —
в [JWT-авторизации](authentication.md).
Истёкшие и отозванные записи не удаляются автоматически.

## Ошибки

Отсутствующий, пустой, неизвестный, истёкший, отозванный или уже заменённый
токен возвращает одинаковый 401 с `WWW-Authenticate: Bearer`:

```json
{"code":"unauthorized","message":"Authentication is required."}
```

Отказ CSRF возвращает 403 `csrf_failed`, внутренняя ошибка — безопасный
500 `internal_error` при выключенном debug. Все сообщения на английском,
новых исключений и handlers нет. Токены в ошибках не раскрываются.

## Локальная проверка

После настройки PostgreSQL, JWT-ключей и origin можно сохранить cookie
регистрации или входа и передать её в refresh. Для локального HTTP
нужен `AUTH_COOKIE_SECURE=false`:

```bash
curl -i -c /tmp/auth-session.cookies http://127.0.0.1:8000/api/v1/auth/login \
  -H 'Origin: http://localhost:5173' \
  -H 'X-CSRF-Protection: 1' \
  -H 'Content-Type: application/json' \
  --data '{"username":"Alice","password":"example-password-for-registration"}'

curl -i -b /tmp/auth-session.cookies -c /tmp/auth-session.cookies \
  http://127.0.0.1:8000/api/v1/auth/refresh \
  -X POST \
  -H 'Origin: http://localhost:5173' \
  -H 'X-CSRF-Protection: 1'
```

Cookie-файл содержит действующий токен; используйте только локальный
тестовый аккаунт и удалите файл после проверки.

## Проверки

```bash
uv run --locked pytest tests/test_refresh.py -q
RUN_POSTGRES_TESTS=1 uv run --locked pytest tests/test_refresh_postgres.py -q
```

Проверяются настроенное имя cookie, CSRF, отсутствие Access Token в запросе,
граница срока после ожидания блокировки, хеши/TTL/JWT, повторная ротация,
отказ при replay, один победитель при конкуренции и rollback с успешным
повтором старого токена после сбоя. Используются временные ключи и БД.
