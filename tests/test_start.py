import sys
from pathlib import Path
from unittest.mock import patch

import pytest

import start


def test_start_migrates_before_replacing_process_with_uvicorn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "argv", ["start.py", "--workers", "2", "--port", "8100"])
    events: list[str] = []

    def migrate(config, revision: str) -> None:
        assert (
            Path(config.config_file_name)
            == Path(start.__file__).resolve().parents[1] / "alembic.ini"
        )
        assert revision == "head"
        events.append("migrate")

    def serve(executable: str, arguments: list[str]) -> None:
        assert executable == sys.executable
        assert arguments[:4] == [sys.executable, "-m", "uvicorn", "main:app"]
        assert arguments[-4:] == ["--workers", "2", "--port", "8100"]
        events.append("serve")

    with (
        patch("start.command.upgrade", side_effect=migrate),
        patch("start.os.execv", side_effect=serve),
    ):
        start.main()
    assert events == ["migrate", "serve"]


def test_failed_migration_prevents_server_start() -> None:
    with (
        patch("start.command.upgrade", side_effect=RuntimeError("Migration failed")),
        patch("start.os.execv") as serve,
    ):
        with pytest.raises(RuntimeError, match="Migration failed"):
            start.main()
    serve.assert_not_called()
