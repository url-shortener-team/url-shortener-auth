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
    └── main.py          # Приложение FastAPI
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

## Сборка пакета

```bash
uv build
```

Результат сборки — wheel и исходный архив в каталоге `dist/`.
