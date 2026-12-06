import json
import os
import secrets
import shutil
import subprocess
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from httpx2 import Client, Response

pytestmark = pytest.mark.compose
PROJECT_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def compose(tmp_path: Path) -> Iterator[Callable[..., str]]:
    if os.environ.get("RUN_COMPOSE_TESTS") != "1":
        pytest.skip("Enable Compose tests with RUN_COMPOSE_TESTS=1")
    if shutil.which("docker") is None:
        pytest.fail("Compose tests require Docker Engine and Docker Compose")

    project_name = f"auth-compose-test-{secrets.token_hex(6)}"
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("POSTGRES_", "APP_", "AUTH_", "COMPOSE_"))
    }
    env_file = tmp_path / "compose.env"
    env_file.write_text(
        "APP_DEBUG=false\n"
        "POSTGRES_HOST=unused-local-host\n"
        "POSTGRES_PORT=55432\n"
        "POSTGRES_DB=auth_compose_test\n"
        "POSTGRES_USER=app\n"
        f"POSTGRES_PASSWORD={secrets.token_urlsafe(24)}\n"
        "AUTH_PORT=0\n",
        encoding="utf-8",
    )
    env_file.chmod(0o600)
    command = [
        "docker",
        "compose",
        "--project-name",
        project_name,
        "--env-file",
        str(env_file),
        "--file",
        str(PROJECT_ROOT / "compose.yaml"),
    ]

    def run(*arguments: str, timeout: int = 120) -> str:
        result = subprocess.run(
            [*command, *arguments],
            cwd=tmp_path,
            env=environment,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        assert result.returncode == 0, result.stderr
        return result.stdout.strip()

    try:
        yield run
    finally:
        try:
            run("down", "--volumes", "--remove-orphans", timeout=60)
            subprocess.run(
                ["docker", "image", "rm", f"{project_name}-auth-service"],
                env=environment,
                capture_output=True,
                timeout=30,
                check=False,
            )
        finally:
            env_file.unlink(missing_ok=True)


def test_compose_persists_data_recovers_and_stops_gracefully(
    compose: Callable[..., str],
) -> None:
    def sql(statement: str) -> str:
        return compose(
            "exec",
            "-T",
            "postgres",
            "psql",
            "-U",
            "app",
            "-d",
            "auth_compose_test",
            "-v",
            "ON_ERROR_STOP=1",
            "-Atc",
            statement,
        )

    def states() -> dict[str, dict[str, Any]]:
        containers = [
            json.loads(line)
            for line in compose("ps", "--all", "--format", "{{json .}}").splitlines()
        ]
        return {item["Service"]: item for item in containers}

    with Client(trust_env=False, timeout=10) as client:

        def get(path: str) -> Response:
            address = compose("port", "auth-service", "8000")
            return client.get(f"http://{address}/{path}")

        def assert_ready() -> None:
            for path in ("health", "ready"):
                response = get(path)
                assert response.status_code == 200
                assert response.json() == {"status": "ok"}
            assert sql("SELECT version_num FROM auth.alembic_version") == "0001"

        compose("up", "--build", "-d", "--wait", "--wait-timeout", "90", timeout=180)
        initial = states()
        assert set(initial) == {"auth-service", "postgres"}
        assert all(item["Health"] == "healthy" for item in initial.values())
        assert_ready()
        print("Compose: first startup, automatic migration and healthchecks passed.")

        user_id = uuid4()
        sql(
            "INSERT INTO auth.users (id, username, password_hash) "
            f"VALUES ('{user_id}', 'ComposeCheck', 'test-password-hash')"
        )

        def assert_data() -> None:
            assert (
                sql(f"SELECT username FROM auth.users WHERE id = '{user_id}'")
                == "ComposeCheck"
            )

        compose("up", "--force-recreate", "-d", "--wait", "--wait-timeout", "90")
        recreated = states()
        assert all(
            recreated[name]["ID"] != item["ID"] for name, item in initial.items()
        )
        assert_ready()
        assert_data()
        print("Compose: data survived recreation of both containers.")

        compose("stop", "postgres")
        assert get("health").status_code == 200
        response = get("ready")
        assert response.status_code == 503
        assert response.json() == {
            "code": "service_unavailable",
            "message": "Service temporarily unavailable. Please try again later.",
        }
        assert states()["auth-service"]["ID"] == recreated["auth-service"]["ID"]
        compose("start", "--wait", "--wait-timeout", "90", "postgres")
        assert_ready()
        assert_data()
        print("Compose: API stayed alive without PostgreSQL; readiness recovered.")

        compose("restart", "postgres")
        compose("up", "-d", "--wait", "--wait-timeout", "90")
        assert_ready()
        assert_data()
        print("Compose: services recovered after PostgreSQL restart.")

        stopping_at = datetime.now(UTC).isoformat()
        compose("stop")
        stopped = states()
        assert stopped["postgres"]["State"] == "exited"
        assert stopped["postgres"]["ExitCode"] == 0
        assert stopped["auth-service"]["State"] == "exited"
        assert stopped["auth-service"]["ExitCode"] in (0, 143)
        logs = compose("logs", "--no-color", "--since", stopping_at, "auth-service")
        assert "Application shutdown complete." in logs
        print("Compose: both services stopped gracefully without SIGKILL.")

        compose("down")
        compose("up", "-d", "--wait", "--wait-timeout", "90")
        assert_ready()
        assert_data()
        print("Compose: data survived down/up with the persistent volume.")
