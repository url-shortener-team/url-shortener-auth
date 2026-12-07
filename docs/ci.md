# GitHub Actions

В [ci.yaml](../.github/workflows/ci.yaml) подготовлен workflow `CI`.
Он содержит независимые jobs `Code quality`, `Unit and HTTP tests`,
`PostgreSQL and migrations`, `Secrets scan` и `Dependency audit`.
Для PR добавлен job `PR title`; после merge в `main` job
`Bump version and tag` ждёт успешного завершения всех проверок.
После бампа `Publish Docker image` публикует образ в GHCR.
Проверки выполняются параллельно; бамп и публикация — последовательно
после них. Запуск новой автоматизации на GitHub проверяется после публикации
workflow в main и слияния следующего PR.

## Когда запускается

| Событие | Поведение |
| --- | --- |
| `pull_request` | Открытие, обновление, повторное открытие и редактирование PR |
| `push` в `main` | Проверки коммита; для слитого этим коммитом PR — бамп, тег и образ |
| `workflow_dispatch` | Ручной запуск с выбором ветки |
| `schedule` | Проверки по понедельникам в 06:17 UTC (09:17 МСК), без бампа и публикации |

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

Права проверок ограничены `contents: read`; только job бампа получает
`contents: write` для коммита версии и тега в незащищённую `main`,
а также `pull-requests: read` для чтения PR, связанного с коммитом.
Job образа имеет `contents: read` и `packages: write`.
Используется автоматически выданный `GITHUB_TOKEN`, дополнительных секретов нет.
Сторонние Actions закреплены полными SHA;
рядом указаны соответствующие версии для обновления и проверки:

| Action | Версия |
| --- | --- |
| `actions/checkout` | `v7.0.1` |
| `actions/setup-python` | `v7.1.0` |
| `astral-sh/setup-uv` | `v10.4.2` |
| `actions/upload-artifact` | `v7.0.2` |
| `docker/setup-buildx-action` | `v4.4.1` |
| `docker/login-action` | `v4.8.0` |
| `docker/build-push-action` | `v7.4.0` |

## Unit- и HTTP-тесты

Job `unit-tests` с именем `Unit and HTTP tests` использует те же runner,
timeout, Python, uv и lock-файл, что и проверка качества.
Он выполняет `pytest -m "not postgres and not compose"`: тесты PostgreSQL
и локального Compose исключаются из этого прогона. Docker и настройки БД
не нужны. Используются существующие тесты и фикстуры проекта.

`pytest-cov` добавлен только в dev-группу. Покрытие измеряется для `src/`
с учётом строк и ветвлений; минимальный обязательный процент не установлен.
Результат относится к выбранному набору тестов. PostgreSQL проверяется
отдельным job, описанным ниже.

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

## PostgreSQL и миграции

Job `postgres-tests` с именем `PostgreSQL and migrations` работает
на `ubuntu-24.04` с timeout 10 минут, Python из `.python-version`
и uv `0.12.15`. Установка зависимостей — `uv sync --locked`.
Runner использует Docker Engine, входящий в
[образ GitHub Ubuntu 24.04](https://github.com/actions/runner-images/blob/main/images/ubuntu/Ubuntu2404-Readme.md).

Перед тестами выполняется `docker pull postgres:16-alpine`:
существующая fixture запускает контейнер с `--pull=never`, поэтому образ
должен быть загружен заранее. Переменная `RUN_POSTGRES_TESTS=1` задана
только для этого job. Отбор `-m "postgres and not compose"` включает
интеграционные тесты PostgreSQL и исключает Compose.

[Фикстуры](../tests/conftest.py) сами создают отдельный контейнер
со случайным портом на `127.0.0.1`, тестовым паролем и данными в tmpfs.
Для каждого теста создаётся своя БД. После прогона fixture удаляет
контейнер; рабочие `.env`, БД и GitHub-секреты не используются.
Отдельного сервиса БД в workflow нет, Compose не запускается.

В job входят существующие проверки:

- Ограничения ORM, внешние ключи и уникальность username без учёта регистра.
- Репозитории, явный commit, rollback, конкурентные изменения и атомарность UoW.
- HTTP-сценарии с открытым UoW и доступность подключения через `/ready`.
- Первоначальные миграции, повторный upgrade, downgrade и autogenerate.
- Изоляция `auth`, включая `auth.alembic_version`, от таблиц, данных
  и истории миграций других схем.
- Локальный скрипт запуска с автоматическими миграциями и отказом
  запуска при неверных реквизитах БД.

JUnit и XML/HTML-покрытие сохраняются в `reports/postgres/` и загружаются
как artifact `postgres-test-reports` на 7 дней. HTML открывается через
`html/index.html` после распаковки artifact. Покрытие строк и ветвлений
`src/` также выводится в лог и Summary. Оно относится к PostgreSQL-прогону
и не объединяется с покрытием unit-тестов; обязательный порог не задан.

Шаг загрузки работает и после падения тестов, если job не отменён;
при отсутствии отчётов выводится предупреждение. Ошибки запуска Docker,
тестов или миграций делают job неуспешным.

## Секреты и зависимости

Job `secrets-scan` проверяет Git-историю с Gitleaks CLI `8.30.1`:
полная история checkout, закреплённый SHA-256 бинаря, замаскированные находки.
Job `dependency-audit` использует pip-audit из dev-группы и экспорт всех групп
зависимостей из `uv.lock` с хешами. Оба job завершаются ошибкой при находке
и сохраняют JSON-отчёты в artifacts на 7 дней.

Расписание запускает весь workflow раз в неделю, чтобы аудит обнаруживал
новые известные уязвимости уже используемых версий.
Установка инструментов, локальные команды и разбор срабатываний —
в [документации проверок безопасности](security-checks.md).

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

Повторить PostgreSQL-прогон с отчётами при доступном Docker Engine:

```bash
docker pull postgres:16-alpine
RUN_POSTGRES_TESTS=1 uv run --locked pytest -m "postgres and not compose" \
  --junitxml=reports/postgres/junit.xml \
  --cov=src \
  --cov-branch \
  --cov-report=term-missing \
  --cov-report=xml:reports/postgres/coverage.xml \
  --cov-report=html:reports/postgres/html
```

В CI также добавляется Markdown-отчёт в `$GITHUB_STEP_SUMMARY`.
Локальный прогон перезаписывает `.coverage`; XML и HTML в `reports/unit/`
и `reports/postgres/` хранятся раздельно.

Синтаксис workflow проверен `actionlint` версии `1.7.12`.
При [установленном actionlint](https://github.com/rhysd/actionlint#install)
проверку можно повторить:

```bash
actionlint .github/workflows/ci.yaml
```

## PR и автоматическое версионирование

Job `PR title` проверяет Conventional Commits в заголовке PR; редактирование
заголовка или описания запускает CI повторно. После слияния запускается
`push` в `main`: workflow проверяет `github.sha`, затем job версии
находит слитый PR с этим же `merge_commit_sha` через GitHub API.
PR должен принадлежать этому репозиторию и быть слит в main.
Прямой push без такого PR пропускает бамп. При ошибке API job падает.
`pull_request_target` не используется, настройки Actions policy не меняются.

`feat` повышает MINOR; `fix/perf/refactor/chore` — PATCH;
`!` или строка `BREAKING CHANGE: описание` — MAJOR.
`docs/test/ci/build/style` без несовместимости не меняют версию.
После успешных проверок `uv version` обновляет `pyproject.toml` и `uv.lock`,
CI создаёт служебный коммит и тег `vX.Y.Z` одним атомарным push.
Повторный запуск не создаёт второй бамп уже опубликованного PR.

`main` остаётся незащищённой; GitHub не блокирует merge при падении CI.
Бамп ждёт успешных проверок после merge. Дополнительных токенов нет.
Правила PR, squash, сообщения коммита, ошибки и ограничения —
в [документации версионирования](versioning.md).

## Публикация GHCR

Job `Publish Docker image` получает outputs `bumped`, `version`, `tag`, `sha`
через `needs: version` и выполняется только при успешном бампе.
После checkout точного SHA проверяет совпадение версий pyproject/lock,
Git-тега и HEAD. Buildx собирает `linux/amd64` из этого checkout и публикует
образы `X.Y.Z` и `sha-<полный SHA>` с OCI labels source/version/revision.
Теги и registry digest выводятся в Summary; build record хранится 7 дней.
Используется GitHub Actions cache слоёв со scope `auth-image`.
Связь прямая через jobs этого workflow: новый push-event от `GITHUB_TOKEN`
для этого не требуется. Подробности доступа, скачивания и повторного запуска —
в [документации GHCR](ghcr.md).
Первый реальный push образа проверяется после публикации workflow в main.
GitHub Release пользователь создаёт вручную позже на уже готовом теге.

Release PR, автоматический GitHub Release, генератор CHANGELOG и бот
обновлений зависимостей исключены. Compose используется только локально.
