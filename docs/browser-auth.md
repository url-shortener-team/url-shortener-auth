# Cookie, CORS и CSRF

Часть 3 задачи #6 подключает `AuthSettings` к фабрике приложения и настраивает
CORS. Добавлены функции cookie и auth-роутер с CSRF-зависимостью. В части 4
подключена [регистрация](registration.md), в части 5 — [вход по паролю](login.md).
В части 6 подключён [`/me` с JWT](authentication.md), в части 7 —
[refresh с ротацией](refresh.md), в части 8 — [logout](logout.md).
Рабочие `/health` и `/ready` продолжают работать без JWT.

## Конфигурация приложения

`create_app(settings=None)` обязательно получает `AuthSettings` из
`get_auth_settings()` в core/dependencies.py. Провайдер загружает окружение
и `.env`, кеширует один экземпляр в процессе и выдаёт его ручкам через
`AuthSettingsDep`. AuthSettings не является опциональным; некорректная
конфигурация останавливает создание приложения. Настройки в app.state
не сохраняются. CORS получает разрешённые origins при сборке, CSRF — через
DI из того же провайдера. После изменения окружения нужен перезапуск.

Для локального Frontend, например на `http://localhost:5173`:

```dotenv
AUTH_ALLOWED_ORIGINS=["http://localhost:5173"]
AUTH_COOKIE_SECURE=false
AUTH_COOKIE_SAMESITE=lax
```

Это пример адреса; реальные домены пользователь ещё не выбрал.
Список origins по умолчанию пуст. Разрешения для API собственного домена
не добавляются автоматически: если Swagger UI будет вызывать auth-операции,
его origin также нужно явно разрешить. Параметры `AUTH_*` передаются
контейнеру Auth Service в Compose; `AUTH_PORT` остаётся портом API на хосте.
Полная таблица — в [конфигурации](configuration.md).

## CORS

Разрешаются только точные origins из `AUTH_ALLOWED_ORIGINS`, запросы
с credentials, методы `GET`, `POST`, `DELETE` и заголовки
`Authorization`, `Content-Type`, `X-CSRF-Protection` вместе со стандартными
CORS-safelisted headers. Wildcard и регулярные выражения для доменов
не используются.

`OPTIONS` с `Origin` и `Access-Control-Request-Method` обрабатывается как
preflight до роутера; cookie и значение CSRF-заголовка для него не нужны.
При успехе ответ 200, при неподходящем origin, методе или заголовках — 400:

```json
{"code":"cors_rejected","message":"CORS preflight request was rejected."}
```

Для неизвестного origin отсутствует `Access-Control-Allow-Origin`, поэтому
браузер не разрешит Frontend прочитать ответ. Сам API при этом возвращает
безопасный JSON; curl и серверные клиенты могут его увидеть.

`Application` в `main.py` оборачивает стандартный middleware stack FastAPI
в CORS снаружи, включая обработку ошибок. Поэтому разрешённый Frontend
может прочитать и ответ 500. `api/cors.py` сохраняет штатные проверки
Starlette и приводит отказ preflight к общему `ErrorResponse`.

Проверить работающий CORS после настройки origin можно на существующей ручке:

```bash
curl -i -X OPTIONS http://127.0.0.1:8000/health \
  -H 'Origin: http://localhost:5173' \
  -H 'Access-Control-Request-Method: GET'
```

Preflight сам по себе не подтверждает существование бизнес-endpoint.

## CSRF

`require_csrf` из `core/dependencies.py` подключён к роутеру `/api/v1/auth`.
Для изменяющих запросов нужны одновременно:

- Ровно один `Origin`, точно совпадающий с разрешённым origin.
- Ровно один `X-CSRF-Protection` со значением `1`.

Отсутствующие, неизвестные, `null` или дублированные origins и отсутствующий,
неверный или дублированный CSRF-заголовок приводят к `CSRFError` до вызова
бизнес-операции. Отдельный зарегистрированный handler возвращает 403:

```json
{"code":"csrf_failed","message":"CSRF verification failed."}
```

`GET`, `HEAD`, `OPTIONS` не требуют CSRF-заголовка. Проверка JWT у `/me`
выполняется через `CurrentUserDep` независимо от CSRF. Для register/login проверка
нужна так же, как для refresh/logout: эти операции меняют cookie сессии.
Заголовок описан в OpenAPI; на изменяющих запросах он обязателен по контракту.

Значение `1` не является секретом. Для cross-origin запроса такой заголовок
требует browser preflight; чужой сайт не получает разрешение CORS. Дополнительно
сервер проверяет Origin и заголовок на самом запросе. Обычная HTML-форма
не может добавить этот заголовок. Подход описан в
[OWASP](https://cheatsheetseries.owasp.org/cheatsheets/Cross-Site_Request_Forgery_Prevention_Cheat_Sheet.html#employing-custom-request-headers-for-ajaxapi).
Отдельных CSRF-токенов, таблиц и endpoint выдачи токена нет.

Серверные клиенты и curl для auth-операций должны явно передать
разрешённый Origin и `X-CSRF-Protection: 1`; исключения для отсутствующего
Origin не предусмотрены. Тестовые POST-запросы ниже не являются публичными
endpoints: они создаются только внутри HTTP-тестов.

## Refresh cookie

`api/cookies.py` содержит HTTP-функции; установка cookie используется регистрацией, входом и refresh:

- `set_refresh_cookie(response, token, settings)` — устанавливает cookie
  со сроком `Max-Age=AUTH_REFRESH_TOKEN_TTL_SECONDS`.
- `delete_refresh_cookie(response, settings)` — удаляет cookie с теми же
  именем и Path, выставляя нулевой Max-Age и истёкший Expires;
  используется logout после успешного commit.

HttpOnly всегда включён, Domain не задаётся: cookie относится только к хосту
Auth Service. Имя, Path, Secure и SameSite берутся из `AuthSettings`.
Обе функции выставляют `Cache-Control: no-store`.
По умолчанию cookie `refresh_token`, Path `/api/v1/auth`, Secure, SameSite=Lax,
срок 604800 секунд. В local HTTP нужно явно отключить Secure; SameSite=None
допустим только вместе с Secure. Сами функции не сохраняют и не отзывают
токены в БД — этим занимается AuthService через UoW.

Для разных origins Frontend отправляет `credentials: "include"`.
Cookie с SameSite=Lax подходит для HTTPS-поддоменов одного сайта; разные
сайты потребуют SameSite=None и могут столкнуться с браузерными ограничениями
сторонних cookies. Конкретная схема размещения ещё не определена.

## Проверки

```bash
uv run --locked pytest tests/test_browser_auth.py tests/test_exception_handlers.py -q
```

Тесты проверяют реальный auth-роутер через временные тестовые endpoints:
запрет бизнес-операций при отказе CSRF, preflight, заголовки ошибок,
установку/замену/удаление cookie, единый провайдер настроек и отказ создания
приложения при неверной auth-конфигурации.
PostgreSQL и ключи JWT им не нужны.

## Вход через GitHub

Браузер переходит на `GET /api/v1/auth/github/login`, затем GitHub возвращает
его на `/github/callback`. Эти переходы защищаются session/state и PKCE;
заголовок X-CSRF-Protection на GET-переходах не требуется.
Callback получает профиль через зависимость, сохраняет локального пользователя
и Refresh Token одной транзакцией, ставит HttpOnly Refresh cookie и отвечает
303 на фиксированный Frontend URL. В URL нет наших токенов.
Frontend вызывает обычный `POST /api/v1/auth/refresh` с credentials: include,
разрешённым Origin и X-CSRF-Protection: 1. Этот вызов ротирует Refresh Token
с новым сроком семь дней и возвращает JWT для хранения в памяти.

Контролируемая ошибка возвращает 303 с безопасным oauth_error без новой сессии;
ошибки БД/приложения сохраняют общий JSON 500. Успешный и контролируемый
ошибочный редиректы содержат no-store/no-referrer прямо из ручки/handler.
По решению пользователя новых middleware и фильтров логов нет, стандартный
access log Uvicorn содержит query callback. Подробности и ограничения cookie —
в [GitHub OAuth](github-oauth.md).
