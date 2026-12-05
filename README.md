# URL Shortener Auth Service

Сервис аутентификации проекта URL Shortener на Python и FastAPI.

## Установка

Требуются Python 3.14 и uv версии 0.12.15 или новее. Версия Python для проекта
закреплена в `.python-version`.

```bash
uv sync --locked
```

Команда устанавливает проект и зависимости из `uv.lock` в локальную `.venv`.
Файл `uv.lock` хранится в репозитории и обновляется вместе с изменениями
зависимостей в `pyproject.toml`.

Проверить установку пакета:

```bash
uv run --locked python -c "import url_shortener_auth"
```

## Структура

```text
src/
└── url_shortener_auth/
    ├── __init__.py
    ├── config.py
    └── main.py
```

Требования и согласованные архитектурные решения сохранены в [agents.md](agents.md).

## Запуск для разработки

```bash
uv run --locked uvicorn url_shortener_auth.main:app --reload
```

Swagger UI доступен по адресу http://127.0.0.1:8000/docs,
OpenAPI — http://127.0.0.1:8000/openapi.json.
Пока создано только базовое приложение; endpoints авторизации будут добавлены
следующими задачами.

## Конфигурация

Настройки читаются из переменных окружения и необязательного `.env` в текущем
рабочем каталоге. Переменные окружения имеют приоритет над `.env`.
Шаблон настроек находится в `.env.example`; реальные `.env` не хранятся в Git.

| Переменная | По умолчанию | Назначение |
| --- | --- | --- |
| `APP_NAME` | `URL Shortener Auth Service` | Непустое название приложения в OpenAPI |
| `APP_DEBUG` | `false` | Режим отладки FastAPI |
| `APP_DOCS_ENABLED` | `true` | Доступность Swagger UI, ReDoc и OpenAPI |

Некорректные значения настроек останавливают создание приложения.
Посторонние переменные из общего `.env` игнорируются.
Настройки БД, JWT и GitHub OAuth будут добавлены вместе с соответствующей
функциональностью.

Фабрика `create_app(settings: Settings | None = None)` создаёт отдельный экземпляр
приложения. В неё можно передать готовые настройки; без аргумента настройки
загружаются из окружения и `.env`. Созданный экземпляр сохраняет настройки
в `app.state.settings`. Привычная точка запуска `url_shortener_auth.main:app`
продолжает работать.

## Проверки кода

`uv sync --locked` также устанавливает инструменты разработки из группы `dev`.
Ruff проверяет код и импорты, форматирует Python-файлы; mypy проверяет типы
в строгом режиме. Общие настройки редактора находятся в `.editorconfig`.

Запустить проверки:

```bash
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy
```

Исправить нарушения, которые поддерживают автоматическое исправление:

```bash
uv run --locked ruff check --fix .
uv run --locked ruff format .
```

Подключить проверки перед коммитом после клонирования репозитория:

```bash
uv run --locked pre-commit install
```

Запустить все hooks вручную:

```bash
uv run --locked pre-commit run --all-files
```

Hooks используют инструменты из `uv.lock`. Ruff может изменить файлы: проверьте
результат и добавьте исправления в индекс перед повторным коммитом.

Для установки только рабочих зависимостей:

```bash
uv sync --locked --no-dev
```

## Сборка пакета

```bash
uv build
```

Результат сборки — wheel и исходный архив в каталоге `dist/`.
