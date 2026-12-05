from io import StringIO

from alembic import command
from alembic.config import Config


def test_offline_upgrade_contains_only_auth_objects(alembic_config: Config) -> None:
    output = StringIO()
    alembic_config.output_buffer = output
    command.upgrade(alembic_config, "head", sql=True)
    sql = output.getvalue()
    assert "CREATE SCHEMA IF NOT EXISTS auth" in sql
    assert sql.index("CREATE SCHEMA") < sql.index("CREATE TABLE auth.alembic_version")
    for table in ("users", "api_keys", "refresh_tokens"):
        assert f"CREATE TABLE auth.{table}" in sql
    assert "REFERENCES auth.users" in sql
    assert "lower(username)" in sql
    assert "public." not in sql
    assert "links." not in sql
    assert "BEGIN;" in sql
    assert "COMMIT;" in sql


def test_offline_downgrade_keeps_schema(alembic_config: Config) -> None:
    output = StringIO()
    alembic_config.output_buffer = output
    command.downgrade(alembic_config, "head:base", sql=True)
    sql = output.getvalue()
    for table in ("users", "api_keys", "refresh_tokens"):
        assert f"DROP TABLE auth.{table}" in sql
    assert "DROP SCHEMA" not in sql
    assert "CASCADE" not in sql
