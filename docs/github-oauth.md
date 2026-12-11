# GitHub OAuth

Статус на **11.12.2026**: части 1–6 закоммичены пользователем
(`7b58b5f`, `4ffb488`, `d957684`, `db30a8a`, `2b521e6`, `cb68544`),
часть 7 проверена и подготовлена для коммита. По уточнению
пользователя OAuth реализуется стандартной интеграцией **Authlib** со Starlette.
Подключены `GET /api/v1/auth/github/login` и `/github/callback`:
callback сохраняет локальную сессию и возвращает браузер во Frontend.
Автотесты используют подмену GitHub. Ручную проверку с настоящим OAuth App
пользователь подтвердил 11.12.2026; временный тестовый Frontend удалён.
Он не является частью поставки Auth Service.
После каждого этапа разработка останавливается для проверки пользователя;
коммиты делает пользователь.

## Что реализовано

- `GET /api/v1/auth/github/login` в [api/auth.py](../src/api/auth.py)
  вызывает стандартный `authorize_redirect` с `GITHUB_REDIRECT_URI`.
  Возвращает 302, Location на GitHub и Cache-Control: no-store;
  SessionMiddleware устанавливает временную OAuth-cookie. JWT, Refresh Token
  и заголовок CSRF для начала входа не нужны. БД, выпуск наших токенов
  и GitHub API на этом шаге не вызываются.
  Необъявленные query-параметры игнорируются: return_to, redirect_uri,
  scope, state, client_id не могут подменить конфигурацию запроса.

- `get_github_oauth` и `GitHubOAuthDep` в
  [core/dependencies.py](../src/core/dependencies.py) создают стандартный
  `OAuth`, регистрируют GitHub и возвращают `StarletteOAuth2App`.
  Свои OAuth-клиенты, подклассы session-интеграции и криптографические
  функции не создаются. Authlib самостоятельно открывает и закрывает
  асинхронные HTTP-клиенты для запросов.
- Настроены GitHub authorize/token endpoints и API base URL, PKCE S256,
  `client_secret_post`, grant `authorization_code`, отсутствие дополнительных
  scopes, таймаут по умолчанию 5 секунд, запрет HTTP-редиректов и `trust_env=false`.
  Это таймаут операций транспорта, не общий дедлайн всего входа.
- `authorize_redirect(request, redirect_uri)` создаёт state и PKCE,
  сохраняет временные данные в `request.session`, возвращает 302.
  `authorize_access_token(request)` восстанавливает данные, проверяет state
  и обменивает code вместе с verifier. Этот протокол целиком выполняет Authlib.
- [get_github_profile](../src/core/dependencies.py) и `GitHubProfileDep` вызывают
  `authorize_access_token`, затем Authlib `userinfo(token=token)` с
  `userinfo_endpoint=https://api.github.com/user`.
  Ответ проверяется через `GitHubProfile`: строгий положительный BIGINT ID
  и login; лишние поля отбрасываются. Наружу возвращается только DTO профиля.
  Перед обменом зависимость проверяет ровно один непустой state через
  библиотечный `get_state_data`, затем ровно один непустой code либо error.
  Это нужно и для отмены: Authlib обрабатывает error раньше проверки state.
  В `finally` библиотечный `clear_state_data` удаляет запись указанной попытки,
  включая отмену и ошибки параметров/провайдера. Неверный state не удаляет
  другую действующую попытку. Обмен и PKCE остаются ответственностью Authlib.
  Ручки получают готовый GitHubProfile с id/login через зависимость;
  отдельного api/github_oauth.py или собственного клиента нет.
  Токен GitHub остаётся локальной переменной, не записывается в БД, cookie,
  app.state или объект провайдера и не передаётся Frontend.
- Ошибки Authlib/сети/ответа преобразуются в один `GitHubError` с безопасным
  enum-кодом. Для него зарегистрирован отдельный handler с английскими
  сообщениями и no-store. Подробности — в [ошибках](errors.md).
  На `/api/v1/auth/github/callback` handler возвращает 303 на фиксированный
  Frontend URL с `oauth_error`; на других маршрутах сохраняется JSON-ответ.
- Callback получает профиль через `GitHubProfileDep`, вызывает
  `AuthService.login_with_github`, устанавливает HttpOnly Refresh cookie
  после commit и возвращает 303 на `GITHUB_FRONTEND_REDIRECT_URI` без query.
  При успехе и контролируемых OAuth-ошибках ответ содержит
  `Cache-Control: no-store` и `Referrer-Policy: no-referrer`.
  Заголовки задаются прямо в ручке/handler, без отдельного middleware.
  Ошибки БД используют прежний общий JSON 500 и не устанавливают новый токен.
- Диагностические логи Authlib ограничены WARNING, поскольку её DEBUG
  содержит PKCE verifier. Коды, токены и ответы провайдера не логируются
  нашим адаптером; контекст внешних исключений не передаётся наружу.
  По прямому решению пользователя новые фильтры и маскирование логов
  не добавляются. Стандартный access log Uvicorn содержит query callback,
  включая code и state; приложение их не скрывает.

Добавлены Authlib 1.9.11 и её зависимость joserfc 1.8.0. HTTPX2 2.18.0
перенесён из dev в рабочие зависимости: это транспорт Authlib и инструмент
HTTP-тестов, а не отдельная ручная реализация OAuth. Для строгого mypy
добавлены types-authlib; строгая проверка сохранена без type-ignore.

Ранее написанные `utils/oauth.py`, `api/oauth_session.py`, `OAuthSessionData`
и тесты собственной реализации удалены. Применение SessionMiddleware из
части 2 сохраняется, его поведение проверяется с настоящими вызовами Authlib.

## Локальный пользователь и Refresh Token

В [AuthService](../src/services/auth.py) добавлен
`login_with_github(profile: GitHubProfile) -> SecretStr`. Он принимает профиль
из HTTP-зависимости, использует только открытый UoW и не обращается к GitHub.

1. Сервис передаёт `github_user_id=profile.id` и `username=github:<id>` в
   `uow.users.get_or_create_by_github_user_id`. Числовой GitHub ID — единственное
   основание сопоставления. GitHub login и email для этого не используются.
2. Репозиторий выполняет атомарный UPSERT по уникальному github_user_id.
   Новый аккаунт получает UUID и password_hash=NULL. Для существующего
   возвращаются прежние UUID, username, дата создания и пароль.
3. Общий `_create_refresh_token` генерирует наш Refresh Token, сохраняет
   SHA-256, владельца и срок семь дней через `uow.refresh_tokens` и возвращает
   SecretStr. Сам helper не вызывает commit. Его же использует `_create_session`
   для регистрации, парольного входа и refresh.
4. GitHub-метод явно вызывает `await uow.commit()` и возвращает Refresh Token.
   Пользователь и токен записываются одной транзакцией, при ошибке до commit
   UoW откатывает несохранённое. Одновременный первый вход даёт одного
   пользователя и разные Refresh Tokens; существующие сессии не отзываются.

Формат `github:<id>` согласован пользователем. Он не пересекается с именами
парольной регистрации, где двоеточие запрещено. Например, парольный `12345`
не объединяется с GitHub ID 12345. Переименование или повторное использование
GitHub login не меняет локальную идентичность. Существующие GitHub-аккаунты
не переименовываются. Подбор суффиксов и миграции не нужны.

JWT в этом методе не выпускается: callback устанавливает Refresh cookie,
а Frontend получает Access Token через обычный refresh с ротацией. Возвращаемый
SecretStr скрывает токен в repr; HTTP-слой явно извлекает значение для cookie.
Сценарий проверяется напрямую и через публичный callback с настоящим UoW
и изолированной PostgreSQL, включая refresh, JWT, /me и logout.

## Временная session и срок

Стандартный Starlette SessionMiddleware хранит подписанную HttpOnly cookie.
Подпись защищает целостность, но не шифрует содержимое. Authlib хранит данные
под ключом `_state_github_<state>`; отдельный формат `github_oauth` и свой
`expires_at` больше не используются. Новый вход заменяет предыдущий state
провайдера в session. При обработке callback зависимость удаляет запись
указанного state через Authlib и при обмене, и при отмене/ошибке;
пустая session приводит к удалению cookie в HTTP-ответе.

Cookie по умолчанию называется `github_oauth`, Path — `/api/v1/auth/github`,
SameSite=Lax, HttpOnly, host-only, Secure включён для HTTPS. Для локального
HTTP используется GITHUB_COOKIE_SECURE=false. OAuth-cookie и Refresh cookie
должны иметь разные имена. Стабильный GITHUB_SESSION_SECRET_KEY задаётся через
окружение и сохраняется между перезапусками и репликами.

Срок ограничивается серверной проверкой возраста подписи cookie:
SessionMiddleware max_age = GITHUB_STATE_TTL_SECONDS (по умолчанию 600).
Authlib framework.expires_in настроен на тот же срок. Чтение state в Authlib
само по себе не проверяет сохранённый exp, поэтому отдельную OAuth-cookie
не следует перезаписывать ради продления существующей попытки или хранения
посторонних данных. Предусмотрены только создание новой попытки и её
завершение; собственная реализация проверки срока удалена по решению
использовать стандартную библиотечную интеграцию.

Никакие OAuth-таблицы, миграции, репозитории, Redis или хранилище в памяти
процесса не добавлены. Доступ к request.session остаётся в HTTP-слое;
бизнес-сервисы получат GitHubProfile и открытый UoW, а не FastAPI Request.
Пользователи и наши Refresh Tokens сохраняются в существующем PostgreSQL.

## Ограничение одноразовости

После обычного завершения запись отсутствует в обновлённой cookie и повтор
callback с текущей cookie отклоняется. Сохранённую старую копию подписанной
cookie можно отправить повторно до истечения срока: сервер не хранит факт
использования state. Authlib не меняет это свойство выбранной cookie-схемы.
GitHub должен отклонять повторный обмен одного authorization code;
в HTTP-тесте ограничения replay провайдер подменён и не проверяет одноразовость.
Строгая атомарная одноразовость state не заявляется.

## Этапы

1. **Контракт и настройки — закоммичено.** GitHubSettings, адреса Auth/Frontend,
   client secret и постоянный ключ подписи cookie, `.env.example`, Compose и docs.
2. **SessionMiddleware — закоммичено; ручная OAuth-часть заменена Authlib.**
   Cookie и обязательная конфигурация сохраняются; ручные state/PKCE helpers удалены.
3. **Authlib — закоммичено.** Стандартный провайдер и GitHubOAuthDep,
   получение/валидация профиля, таймауты, безопасные ошибки и тесты с MockTransport.
4. **GET /api/v1/auth/github/login — закоммичено.** Ручка подключена
   к `authorize_redirect` с фиксированным redirect_uri и no-store.
5. **Локальный пользователь и сессия — закоммичено.** Сопоставление
   по числовому GitHub ID, новый username `github:<id>`, аккаунт без пароля,
   конкурентный UPSERT и атомарное сохранение пользователя/Refresh Token
   через UoW. GitHub login не используется для генерации имени.
6. **GET /api/v1/auth/github/callback — закоммичено.** Подключены
   получение профиля, локальный пользователь и сессия, проверка параметров,
   отмена, Refresh cookie и 303 на фиксированный Frontend URL. Успех — без
   токенов в URL; контролируемые ошибки — безопасный oauth_error.
   Попытка завершается при отмене и ошибках. No-store/no-referrer задаются
   прямо на редиректах; дополнительный middleware и фильтры логов исключены
   пользователем. Frontend получает JWT через обычный refresh.
7. **Итоговая проверка — выполнена.** Первый/повторный вход, конфликты, ошибки и отмена,
   конкуренция, rollback, отсутствие секретов, сквозной HTTP/PostgreSQL-набор
   и инструкция проверки с настоящим OAuth App.

Каждый этап включает тесты и документацию. Очистка старых записей,
backup/restore, Google OAuth и объединение аккаунтов в задачу не входят.

## Подготовка окружения

Все обязательные GITHUB_* из [.env.example](../.env.example) должны быть
заданы до импорта main:app; инструкция — в [конфигурации](configuration.md#настройки-github-oauth).
Срок попытки по умолчанию 10 минут, timeout HTTP — 5 секунд. Frontend URL
фиксирован, без исходных query/fragment; фактический домен ещё не выбран.

В GitHub откройте Settings → Developer settings → OAuth Apps → New OAuth App.
Укажите Homepage URL Frontend и Authorization callback URL Auth из
GITHUB_REDIRECT_URI, например http://localhost:8000/api/v1/auth/github/callback.
Перенесите Client ID и client secret в окружение Auth Service. Сгенерируйте
постоянный ключ подписи по инструкции конфигурации. Для HTTP-примеров
не смешивайте localhost и 127.0.0.1: это разные cookie-hosts. Для последующего
refresh адрес Frontend должен быть в AUTH_ALLOWED_ORIGINS.
Вход начинается переходом браузера на `/api/v1/auth/github/login`.
После callback браузер получает Refresh cookie и переходит на настроенный
Frontend URL. Frontend вызывает refresh с credentials, разрешённым Origin
и `X-CSRF-Protection: 1`; при oauth_error показывает ошибку по безопасному коду.
Для воспроизводимой проверки без отдельного Frontend можно временно указать:

```dotenv
AUTH_ALLOWED_ORIGINS=["http://127.0.0.1:8000"]
AUTH_COOKIE_SECURE=false
GITHUB_COOKIE_SECURE=false
GITHUB_REDIRECT_URI=http://127.0.0.1:8000/api/v1/auth/github/callback
GITHUB_FRONTEND_REDIRECT_URI=http://127.0.0.1:8000/docs
```

В OAuth App укажи тот же callback URL. Используй действительную RSA-пару
JWT_PRIVATE_KEY/JWT_PUBLIC_KEY, а не заглушки: команды генерации — в
[создании JWT-ключей](cryptography.md#создание-ключей-для-окружения).
Для этого варианта APP_DOCS_ENABLED должен быть true.
При локальном запуске перезапусти команду start.py; при изменении environment
в Compose пересоздай Auth:

```bash
docker compose up -d --no-deps --force-recreate auth-service
```

## Ручная проверка настоящего OAuth App

1. Убедись, что `/health` и `/ready` возвращают 200. Они не проверяют
   корректность JWT-ключей: 500 с `JWT keys must contain valid, unencrypted PEM data`
   на входе означает неверные JWT-переменные, а не отказ GitHub.
2. Открой `http://127.0.0.1:8000/api/v1/auth/github/login` в браузере
   и подтверди вход на GitHub. Браузер вернётся на `/docs` без наших токенов
   в URL. В DevTools → Application → Cookies появится HttpOnly Refresh cookie;
   использованная OAuth-cookie удалится.
3. На странице `/docs` выполни в консоли браузера следующий код. Origin
   выставляется браузером; refresh выполняется один раз и ротирует cookie.

```javascript
const response = await fetch("/api/v1/auth/refresh", {
  method: "POST",
  credentials: "include",
  headers: { "X-CSRF-Protection": "1" }
});
const tokens = await response.json();
console.log("refresh:", response.status);
const me = await fetch("/api/v1/auth/me", {
  headers: { Authorization: `Bearer ${tokens.access_token}` }
});
console.log("me:", me.status, await me.json());
```

4. Ожидаются два ответа 200 и пользователь с UUID и username `github:<id>`.
   Повтори вход через `/github/login` и получение `/me`: UUID должен сохраниться.
5. Если GitHub показывает экран согласия, нажми отмену: Frontend-адрес должен
   получить `oauth_error=access_denied`. Для запроса callback без session/state
   ожидается `oauth_error=invalid_state`. Новая сессия при этих отказах не создаётся;
   ранее действующая Refresh cookie сохраняется.
6. Для завершения сессии вызови logout из той же консоли:

```javascript
await fetch("/api/v1/auth/logout", {
  method: "POST",
  credentials: "include",
  headers: { "X-CSRF-Protection": "1" }
}).then(response => console.log("logout:", response.status));
```

Ожидается 204 и удаление Refresh cookie. Следующий refresh должен вернуть 401.
Ранее выданный JWT остаётся действительным до exp — это текущая модель
[завершения сессии](logout.md). При `oauth_error` Frontend отображает свой текст
по коду и не считает вход успешным.

## Итоговая сверка задачи #8

| Сценарий | Проверка |
| --- | --- |
| Первый/повторный вход и неизменяемый GitHub ID | [Сервис и PostgreSQL](../tests/test_github_auth_postgres.py), [публичный callback](../tests/test_github_callback_postgres.py) |
| Числовой парольный username, смена/reuse GitHub login, сохранность существующего аккаунта | [Сервис и PostgreSQL](../tests/test_github_auth_postgres.py) |
| Конкурентный первый вход: один пользователь, два независимых токена | [Конкурентный UPSERT](../tests/test_github_auth_postgres.py) |
| PKCE S256, обмен кода, отсутствие дополнительных scopes, безопасный профиль | [Настоящий Authlib с MockTransport](../tests/test_github_oauth.py) |
| Отмена, неверные параметры, таймаут/ошибка GitHub, отсутствие новой сессии | [Публичный callback](../tests/test_github_callback.py) |
| Истёкшая cookie и перезапуск с прежним/другим ключом подписи | [Публичный callback](../tests/test_github_callback.py) |
| Подмена cookie, другой браузер, обычный повтор и replay старой копии | [HTTP session](../tests/test_github_oauth_http.py), [callback](../tests/test_github_callback.py) |
| Отмена/ошибка нового входа сохраняет ранее действующую сессию | [Публичный callback и PostgreSQL](../tests/test_github_callback_postgres.py) |
| Rollback пользователя и токена при сбое/коллизии хеша | [Сервис](../tests/test_github_auth_postgres.py), [публичный callback](../tests/test_github_callback_postgres.py) |
| Callback → refresh → JWT → /me → logout | [Сквозная проверка с PostgreSQL](../tests/test_github_callback_postgres.py) |
| Настоящий GitHub OAuth App | Ручная проверка подтверждена пользователем 11.12.2026 |

Описание [issue #8](https://github.com/url-shortener-team/url-shortener-auth/issues/8)
содержит исходные формулировки. При итоговой оценке действуют последующие
прямые уточнения пользователя: username `github:<id>` вместо подбора суффиксов;
подписанная cookie вместо серверного хранилища и строгой одноразовости state;
стандартные access logs с query code/state без добавления маскирующих фильтров.
Ограничение replay описано выше. Изменять эти решения в рамках проверки не требуется.

Итоговый прогон 11.12.2026: **717 тестов прошли**, один Compose-тест исключён
согласно локальному назначению Compose. Ruff, форматирование, строгий mypy
и локальные ссылки документации проверены. Согласованный объём задачи #8
реализован и проверен; коммит заключительного этапа делает пользователь.
Команды прогона — в [документации разработки](development.md#итоговая-проверка-github-oauth).

Источники: [Authlib Starlette](https://docs.authlib.org/en/stable/oauth2/client/web/starlette.html),
[Authlib Web Clients](https://docs.authlib.org/en/stable/oauth2/client/web/index.html),
[GitHub OAuth](https://docs.github.com/en/apps/oauth-apps/building-oauth-apps/authorizing-oauth-apps/).
