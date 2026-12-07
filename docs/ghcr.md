# Публикация Docker-образов в GHCR

В [CI](../.github/workflows/ci.yaml) подготовлен job `Publish Docker image`.
Он продолжает успешный [бамп версии](versioning.md) в том же workflow.
Первую фактическую публикацию нужно проверить после появления workflow
в `main` и слияния следующего PR с типом, повышающим версию.

## Порядок сборки

1. Job запускается только после успешного `Bump version and tag`, если
   его output `bumped` равен `true`.
2. Checkout получает точный SHA служебного коммита версии из outputs бампа.
   Полная история позволяет проверить Git-тег.
3. `versioning.py check-image` сверяет SemVer, тег `vX.Y.Z`, текущий HEAD
   и SHA из бампа. Версии проекта в `pyproject.toml` и `uv.lock` должны
   совпадать с версией образа. Несоответствие останавливает публикацию.
4. Docker Buildx собирает существующий Dockerfile для `linux/amd64` и
   публикует результат в `ghcr.io/url-shortener-team/url-shortener-auth`.

Для сборки явно используется `context: .` из checkout коммита версии.
Это существенно: [стандартный Git context Docker Action](https://github.com/docker/build-push-action#git-context)
берёт ref события, который здесь относится к слиянию до служебного бампа.
Изменения `main` после создания тега не меняют выбранные исходники.

Все проверки CI уже выполнены перед бампом; бамп меняет только версии
в двух TOML-файлах. На этапе образа дополнительно проверяется соответствие
исходников версии, а `uv sync --locked` внутри Dockerfile проверяет lock.
Compose и дополнительные сервисы в job не запускаются.

## Теги и метаданные

Один результат сборки получает два тега:

| Тег | Пример | Назначение |
| --- | --- | --- |
| `X.Y.Z` | `ghcr.io/url-shortener-team/url-shortener-auth:0.1.1` | Версия сервиса |
| `sha-<полный SHA>` | `ghcr.io/url-shortener-team/url-shortener-auth:sha-<40 символов>` | Коммит, из которого собран образ |

Тег `latest` и сокращённые теги MAJOR/MINOR не публикуются.
OCI labels содержат:

- `org.opencontainers.image.source` — URL репозитория.
- `org.opencontainers.image.version` — `X.Y.Z`.
- `org.opencontainers.image.revision` — полный SHA коммита версии.

Шаг `Write published image summary` записывает теги, Git-тег, SHA
и registry digest в GitHub Actions Summary. Digest также доступен как output
`digest` job `image`. Для фиксации конкретного результата используйте ссылку
вида `ghcr.io/url-shortener-team/url-shortener-auth@sha256:...` из Summary.
Build record Docker Action хранится в artifacts 7 дней.

## Авторизация и доступ

Job имеет только `contents: read` и `packages: write`. Для входа в `ghcr.io`
используются `github.actor` и автоматически выданный `GITHUB_TOKEN`.
Отдельный PAT, GitHub App или пользовательский секрет для CI не требуется.
Git credentials при checkout образа не сохраняются.

[GitHub разрешает GITHUB_TOKEN публиковать связанные с репозиторием пакеты](https://docs.github.com/en/packages/working-with-a-github-packages-registry/working-with-the-container-registry).
Организация должна разрешать создание Container packages. Если пакет с этим
именем уже создан отдельно, у репозитория должен быть доступ к нему через
**Package settings → Manage Actions access**. Label `source` указывает
связанный репозиторий.

При первой публикации GitHub по умолчанию создаёт приватный пакет.
Видимость workflow не меняет. Для публичного скачивания владелец может
изменить её в настройках пакета; при приватном доступе локальный Docker
должен быть авторизован в GHCR. Это отдельно от встроенного токена CI.

После получения доступа опубликованную версию можно скачать:

```bash
docker pull ghcr.io/url-shortener-team/url-shortener-auth:0.1.1
docker image inspect ghcr.io/url-shortener-team/url-shortener-auth:0.1.1 \
  --format '{{json .Config.Labels}}'
```

`0.1.1` — пример: используйте версию из успешного запуска.
Настройки запуска и обязательные параметры PostgreSQL описаны
в [документации Docker](docker.md).

## Кеш и повтор запуска

Buildx использует GitHub Actions cache с областью `auth-image` для слоёв
сборки; экспортируется полный кеш `mode=max`. Кеш не выбирает версию:
исходники всегда определяются SHA из бампа.

При ошибке публикации проверьте лог `Publish Docker image`. После исправления
доступа или временного сбоя выберите **Re-run failed jobs**: job образа
повторит сборку того же SHA без нового бампа. Повторный запуск всего workflow
также распознаёт уже опубликованный бамп при условиях из документации
версионирования. Git-теги не переносятся.

Повтор сборки может обновить теги образа; digest фиксирует конкретный
результат. Базовые образы Dockerfile заданы тегами, поэтому один SHA исходников
не гарантирует одинаковый digest при разных запусках.

PR без бампа, прямой push без соответствующего слитого PR, расписание,
ручной запуск CI и ручной GitHub Release не публикуют образ. GitHub Release пользователь создаёт на уже
готовом Git-теге. Сборка не зависит от push-event тега, созданного
`GITHUB_TOKEN`, и не выпускает GitHub Release автоматически.
