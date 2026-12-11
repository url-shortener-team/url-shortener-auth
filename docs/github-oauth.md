# GitHub OAuth

Статус на **11.12.2026**: части 1–4 закоммичены пользователем
(`7b58b5f`, `4ffb488`, `d957684`, `db30a8a`), часть 5 подготовлена для проверки. По уточнению
пользователя OAuth реализуется стандартной интеграцией **Authlib** со Starlette.
Подключён `GET /api/v1/auth/github/login`. Callback пока не реализован;
вход в локальный аккаунт через GitHub ещё недоступен.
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
  Ручки получают готовый GitHubProfile с id/login через зависимость;
  отдельного api/github_oauth.py или собственного клиента нет.
  Токен GitHub остаётся локальной переменной, не записывается в БД, cookie,
  app.state или объект провайдера и не передаётся Frontend.
- Ошибки Authlib/сети/ответа преобразуются в один `GitHubError` с безопасным
  enum-кодом. Для него зарегистрирован отдельный handler с английскими
  сообщениями и no-store. Подробности — в [ошибках](errors.md).
  В будущем callback использует этот код для 303 на Frontend;
  такой маршрут пока не добавлен.
- Диагностические логи Authlib ограничены WARNING, поскольку её DEBUG
  содержит PKCE verifier. Коды, токены и ответы провайдера не логируются
  нашим адаптером; контекст внешних исключений не передаётся наружу.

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

JWT в этом методе не выпускается: будущий callback установит Refresh cookie,
а Frontend получит Access Token через обычный refresh с ротацией. Возвращаемый
SecretStr скрывает токен в repr; HTTP-слой явно извлечёт значение для cookie.
Публичный callback пока не подключён, этот сервисный сценарий проверяется
напрямую с настоящим UoW и изолированной PostgreSQL.

## Временная session и срок

Стандартный Starlette SessionMiddleware хранит подписанную HttpOnly cookie.
Подпись защищает целостность, но не шифрует содержимое. Authlib хранит данные
под ключом `_state_github_<state>`; отдельный формат `github_oauth` и свой
`expires_at` больше не используются. Новый вход заменяет предыдущий state
провайдера в session. При обмене Authlib удаляет использованную запись;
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
5. **Локальный пользователь и сессия — готово для проверки.** Сопоставление
   по числовому GitHub ID, новый username `github:<id>`, аккаунт без пароля,
   конкурентный UPSERT и атомарное сохранение пользователя/Refresh Token
   через UoW. GitHub login не используется для генерации имени.
6. **GET /api/v1/auth/github/callback.** Подключить получение профиля,
   локального пользователя и сессию, обработку параметров/отмены,
   Refresh cookie и 303 на фиксированный Frontend URL. Успех — без токенов
   в URL; ошибки — безопасный oauth_error. Проверить завершение попытки
   при отмене и пограничных ошибках. Закрыть утечку code/state в access logs,
   добавить no-store/no-referrer. Frontend получает JWT через обычный refresh.
7. **Итоговая проверка.** Первый/повторный вход, конфликты, ошибки и отмена,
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
Начать вход уже можно переходом браузера на `/api/v1/auth/github/login`;
завершить его пока нельзя — callback будет подключён в части 6.

Источники: [Authlib Starlette](https://docs.authlib.org/en/stable/oauth2/client/web/starlette.html),
[Authlib Web Clients](https://docs.authlib.org/en/stable/oauth2/client/web/index.html),
[GitHub OAuth](https://docs.github.com/en/apps/oauth-apps/building-oauth-apps/authorizing-oauth-apps/).
