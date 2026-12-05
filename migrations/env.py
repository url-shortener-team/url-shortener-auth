import asyncio
from logging.config import fileConfig

from alembic import context
from alembic.runtime.environment import NameFilterParentNames, NameFilterType
from sqlalchemy import Connection, Table
from sqlalchemy.schema import CreateSchema, SchemaItem

from core.config import DatabaseSettings
from db.models import api_key, refresh_token, user  # noqa: F401
from db.models.base import Base
from db.session import create_engine

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata


def run_migrations(connection: Connection) -> None:
    def include_name(
        name: str | None,
        type_: NameFilterType,
        parent_names: NameFilterParentNames,
    ) -> bool:
        if type_ == "schema":
            return name == "auth"
        return parent_names.get("schema_name") == "auth"

    def include_object(
        object_: SchemaItem,
        name: str | None,
        type_: NameFilterType,
        reflected: bool,
        compare_to: SchemaItem | None,
    ) -> bool:
        if isinstance(object_, Table):
            return object_.schema == "auth"
        return True

    connection.execute(CreateSchema("auth", if_not_exists=True))
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        version_table_schema="auth",
        include_schemas=True,
        include_name=include_name,
        include_object=include_object,
        compare_type=True,
        compare_server_default=True,
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    engine = create_engine(DatabaseSettings())
    try:
        async with engine.begin() as connection:
            await connection.run_sync(run_migrations)
    finally:
        await engine.dispose()


def run_migrations_offline() -> None:
    context.configure(
        dialect_name="postgresql",
        target_metadata=target_metadata,
        version_table_schema="auth",
        literal_binds=True,
    )
    with context.begin_transaction():
        context.execute(CreateSchema("auth", if_not_exists=True))
        context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
elif (connection := config.attributes.get("connection")) is not None:
    run_migrations(connection)
else:
    asyncio.run(run_migrations_online())
