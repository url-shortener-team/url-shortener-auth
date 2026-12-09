# Пароли и токены

Часть 2 задачи #6 добавляет криптографические функции. В части 4
к ним подключены [регистрация](registration.md), [вход](login.md) и
[JWT-авторизация](authentication.md), в части 7 — [refresh](refresh.md).
В части 8 хеширование Refresh Token подключено к [logout](logout.md).
В части 2 задачи #7 добавлены генерация API Key из 32 случайных байт
и SHA-256 полного значения в `utils/api_keys.py`;
они используются [созданием ключа](api-keys.md#создание-ключа).
Эти функции не обращаются к БД; хранение хешей и транзакции остаются
ответственностью сервисов через открытый UoW.

## Пароли

В [utils/passwords.py](../src/utils/passwords.py) доступны:

- `await hash_password(password: str) -> str` — создаёт Argon2id-хеш
  со случайной солью.
- `await verify_password(password: str, password_hash: str) -> bool` —
  проверяет пароль. Неверный пароль и непригодный сохранённый хеш дают `False`.

Используется `argon2-cffi` и профиль `RFC_9106_LOW_MEMORY`: 64 MiB памяти,
3 прохода, 4 линии параллелизма, соль 16 байт и хеш 32 байта.
Профиль закреплён явно; он описан в
[документации Argon2](https://argon2-cffi.readthedocs.io/en/stable/parameters.html).
Пароль кодируется UTF-8; пробелы, регистр и Unicode сохраняются.
Соль и параметры входят в закодированный хеш, отдельного поля БД для соли нет.

Валидация длины выполняется в `CredentialsRequest`. Пароль извлекается
из `SecretStr` через `get_secret_value()` непосредственно для вызова функции.
Обе операции используют `asyncio.to_thread`, чтобы не блокировать event loop.

## Access Token

Класс `JWTManager` находится в [utils/tokens.py](../src/utils/tokens.py).
При создании он получает `JWTSettings` и разбирает PEM из переменных
`JWT_PRIVATE_KEY` и `JWT_PUBLIC_KEY`. Проверяет тип RSA, размер не меньше
2048 бит и соответствие публичного ключа приватному. Неверная конфигурация
даёт безопасный `ValueError` на английском без содержимого ключей.
Зашифрованный PEM с отдельным паролем не поддерживается.

Конструктор синхронный: он разбирает и проверяет ключи один раз для экземпляра.
При будущем подключении к API его нужно создавать через синхронную
FastAPI-зависимость или рабочий поток. Подпись и проверка токенов уже
выполняются через `asyncio.to_thread`:

- `await manager.create_access_token(user_id: UUID) -> str`.
- `await manager.decode_access_token(token: str) -> AccessTokenClaims`.

Подпись — только RS256, через `PyJWT[crypto]`. Алгоритм проверки закреплён
в коде и не выбирается из заголовка входящего токена.
Срок берётся из `JWT_ACCESS_TOKEN_TTL_SECONDS`, по умолчанию 900 секунд.
Код создаёт `sub`, `iss`, `aud`, `iat`, `exp` и использует UTC Unix seconds.

Проверка требует все пять claims, действительную подпись, настроенные
issuer/audience, неистёкший `exp` и допустимый `iat`. Audience должен быть
одной строкой. Дополнительный `nbf`, если присутствует, также проверяется.
`AccessTokenClaims` из `schemas/auth.py` требует UUID в `sub`, целые числовые
`iat`/`exp` и `exp > iat`. Это внутренняя схема, а не HTTP-ответ.

Неверный JWT приводит к существующему `AuthenticationError`. Его HTTP-handler
уже возвращает 401 с `WWW-Authenticate: Bearer`; новые классы исключений
и handlers не добавлялись. Детали ошибки криптографии и полный токен
не передаются в исключение. Проверка существования пользователя относится
к сервису текущего пользователя в части 6, а не к криптографической проверке.

## Refresh Token

В `utils/tokens.py` доступны синхронные операции:

- `generate_refresh_token() -> str` — `secrets.token_urlsafe(32)`,
  то есть 32 случайных байта, представленных строкой для передачи в cookie.
- `hash_refresh_token(token: str) -> str` — SHA-256 в виде 64 hex-символов
  для хранения и поиска в `auth.refresh_tokens`.

Для паролей нужен медленный Argon2id; Refresh Token уже имеет 256 бит
случайности. Генератор использует
[криптографическую случайность Python](https://docs.python.org/3/library/secrets.html#generating-tokens).
Открытый Refresh Token должен передаваться только в HttpOnly cookie,
а сервис сохраняет только хеш. Срок и атомарная ротация будут реализованы
в части 7: каждый успешный refresh выдаёт новый токен на 7 дней от обновления.

## Создание ключей для окружения

На локальной машине с OpenSSL можно создать пару прямо в переменных текущего
shell-сеанса, без отдельных файлов ключей:

```bash
JWT_PRIVATE_KEY="$(openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048)"
JWT_PUBLIC_KEY="$(printf '%s\n' "$JWT_PRIVATE_KEY" | openssl pkey -pubout)"
export JWT_PRIVATE_KEY JWT_PUBLIC_KEY
```

Сохраните эти значения в конфигурации окружения для последующих запусков.
Для локальной `.env` подойдут значения в двойных кавычках с `\n` между
строками PEM. Порядок загрузки и маскирование — в
[документации конфигурации](configuration.md#настройки-jwt).
Settings и `JWTManager` не читают файлы ключей. В `.env.example` остаются
заглушки: их нельзя использовать для настоящего выпуска JWT.

Link Service получает только `JWT_PUBLIC_KEY` и одинаковые значения
issuer/audience. Для Python-потребителя проверка через PyJWT выглядит так:

```python
import jwt

claims = jwt.decode(
    access_token,
    public_key,
    algorithms=["RS256"],
    issuer="url-shortener-auth",
    audience="url-shortener-api",
    options={"require": ["sub", "iss", "aud", "iat", "exp"], "strict_aud": True},
)
```

Здесь `access_token` и `public_key` передаются из запроса и конфигурации
потребителя. Значения issuer/audience — текущие defaults; интеграционное
согласование с Link Service ещё впереди.

## Проверка

```bash
uv run --locked pytest tests/test_passwords.py tests/test_tokens.py -q
```

Тесты генерируют временные ключи в памяти, не читают рабочие секреты,
не требуют PostgreSQL и не создают пользовательские сессии.
