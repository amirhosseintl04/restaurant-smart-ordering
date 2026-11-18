"""The Alembic baseline creates exactly the tables and columns of the ORM models (SAD 8.1)."""

from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect

from restaurant_service.infrastructure.models import Base

SERVICE_DIR = Path(__file__).resolve().parents[1]


def _config(db_file: Path) -> Config:
    config = Config(str(SERVICE_DIR / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", f"sqlite+aiosqlite:///{db_file.as_posix()}")
    config.attributes["configure_logger"] = False
    return config


def test_upgrade_matches_models_and_downgrade_removes_everything(tmp_path: Path) -> None:
    db_file = tmp_path / "migrated.db"
    command.upgrade(_config(db_file), "head")

    engine = create_engine(f"sqlite:///{db_file.as_posix()}")
    try:
        inspector = inspect(engine)
        assert set(inspector.get_table_names()) == {"alembic_version", "restaurants", "outbox"}
        for table in Base.metadata.sorted_tables:
            migrated = {c["name"]: c["nullable"] for c in inspector.get_columns(table.name)}
            modelled = {c.name: c.nullable for c in table.columns}
            assert migrated == modelled, table.name
        outbox_indexes = {i["name"] for i in inspector.get_indexes("outbox")}
        assert outbox_indexes == {"ix_outbox_tenant_id", "ix_outbox_unpublished"}
    finally:
        engine.dispose()

    command.downgrade(_config(db_file), "base")
    engine = create_engine(f"sqlite:///{db_file.as_posix()}")
    try:
        assert set(inspect(engine).get_table_names()) == {"alembic_version"}
    finally:
        engine.dispose()
