# GitHub Actions

В [ci.yaml](../.github/workflows/ci.yaml) подготовлен workflow `CI`.
Он содержит независимые jobs `Code quality` и `Unit and HTTP tests`.
Они могут выполняться параллельно; результаты нового job на GitHub проверяются
после публикации изменений и открытия или обновления PR.

## Когда запускается

| Событие | Поведение |
| --- | --- |
| `pull_request` | Открытие, обновление и повторное открытие PR |
| `push` в `main` | Проверка изменений основной ветки |
| `workflow_dispatch` | Ручной запуск с выбором ветки |

По [правилам GitHub](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/manually-run-a-workflow)
ручной запуск доступен после появления workflow в основной ветке.
Проверки выполняются и при изменении только документации: фильтров по путям нет.

`concurrency` объединяет запуски по имени workflow, событию и номеру PR
или Git ref. Новый запуск отменяет устаревший в той же группе;
проверки разных PR и разных событий друг друга не отменяют.

## Окружение и проверки

Job `quality` с именем `Code quality` работает на `ubuntu-24.04`
с общим timeout 10 минут. Шаги выполняются последовательно:

1. Checkout исходников без сохранения Git credentials.
2. Установка Python по [.python-version](../.python-version).
3. Установка uv `0.12.15` и восстановление кеша загрузок uv по `uv.lock`.
4. `uv sync --locked`: установка рабочих и dev-зависимостей из lock-файла.
5. `uv run --locked ruff check .`: линтер и импорты.
6. `uv run --locked ruff format --check .`: форматирование без изменения файлов.
7. `uv run --locked mypy`: строгая проверка типов `src/` и `migrations/`.

Кеш ускоряет установку; установка и проверка актуальности lock-файла
выполняются при каждом запуске. Приложение не устанавливается как Python-пакет.
Ошибка шага делает job неуспешным и останавливает последующие обычные шаги.
Причина видна в логе соответствующего шага GitHub Actions.

Права workflow ограничены `contents: read`. Пользовательские секреты
для текущих jobs не требуются. Сторонние Actions закреплены полными SHA;
рядом указаны соответствующие версии для обновления и проверки:

| Action | Версия |
| --- | --- |
| `actions/checkout` | `v7.0.1` |
| `actions/setup-python` | `v7.1.0` |
| `astral-sh/setup-uv` | `v10.4.2` |
| `actions/upload-artifact` | `v7.0.2` |

## Unit- и HTTP-тесты

Job `unit-tests` с именем `Unit and HTTP tests` использует те же runner,
timeout, Python, uv и lock-файл, что и проверка качества.
Он выполняет `pytest -m "not postgres and not compose"`: тесты PostgreSQL
и локального Compose исключаются из этого прогона. Docker и настройки БД
не нужны. Используются существующие тесты и фикстуры проекта.

`pytest-cov` добавлен только в dev-группу. Покрытие измеряется для `src/`
с учётом строк и ветвлений; минимальный обязательный процент не установлен.
Результат относится к выбранному набору тестов. Прогон PostgreSQL будет
подключён следующим этапом.

| Отчёт | Где доступен | Содержание |
| --- | --- | --- |
| JUnit | `reports/unit/junit.xml` | Тесты, длительность, ошибки и пропуски |
| Coverage XML | `reports/unit/coverage.xml` | Покрытие в машиночитаемом формате |
| Coverage HTML | `reports/unit/html/index.html` | Просмотр покрытия исходников в браузере |
| Coverage Markdown | GitHub Actions Summary | Краткая таблица покрытия по файлам |
| Coverage terminal | Лог шага тестов | Покрытие и номера непроверенных строк |

Шаг `Upload test reports` загружает `reports/unit/` как artifact
`unit-test-reports` со сроком хранения 7 дней. Он выполняется при успешных
и упавших тестах, если job не отменён. Ошибка тестов продолжает делать job
неуспешным. Если запуск завершился до создания файлов отчёта, upload выдаёт
предупреждение об их отсутствии.

Отчёты находятся на странице запуска workflow, в разделе **Artifacts**.
Для просмотра HTML скачайте и распакуйте `unit-test-reports`, затем откройте
`html/index.html`. Краткое покрытие находится в **Summary** того же запуска.
`reports/` исключён из Git и Docker-контекста.

## Проверка локально

Из корня проекта:

```bash
uv sync --locked
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy
```

Это те же команды, что используются в workflow. Инструкция по исправлению
замечаний и pre-commit находится в [документации разработки](development.md).

Повторить unit/HTTP-прогон с отчётами:

```bash
uv run --locked pytest -m "not postgres and not compose" \
  --junitxml=reports/unit/junit.xml \
  --cov=src \
  --cov-branch \
  --cov-report=term-missing \
  --cov-report=xml:reports/unit/coverage.xml \
  --cov-report=html:reports/unit/html
```

В CI к команде добавляется `--cov-report=markdown-append:"$GITHUB_STEP_SUMMARY"`
для таблицы покрытия на странице запуска. Локально XML и HTML создаются
в `reports/unit/`, данные измерения — в игнорируемом файле `.coverage`.
`pytest-cov` устанавливается обычной командой `uv sync --locked` вместе
с dev-зависимостями; обычный `pytest` без `--cov` не собирает покрытие.

Синтаксис workflow проверен `actionlint` версии `1.7.12`.
При [установленном actionlint](https://github.com/rhysd/actionlint#install)
проверку можно повторить:

```bash
actionlint .github/workflows/ci.yaml
```

## Следующие этапы

PostgreSQL, проверки секретов и уязвимостей, бот обновлений,
правила PR и выпуск в GHCR будут подключены следующими
частями задачи #4. Сейчас их нет в workflow.
Docker Compose используется только для локальной разработки и в CI
не запускается. Сборка образа относится к этапу выпуска в GHCR.
