import os
import sys
from pathlib import Path

from alembic import command
from alembic.config import Config


def main() -> None:
    project_root = Path(__file__).resolve().parent.parent
    command.upgrade(Config(str(project_root / "alembic.ini")), "head")
    os.execv(
        sys.executable,
        [
            sys.executable,
            "-m",
            "uvicorn",
            "main:app",
            "--app-dir",
            str(project_root / "src"),
            *sys.argv[1:],
        ],
    )


if __name__ == "__main__":
    main()
