from unittest.mock import MagicMock

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

from dri.config import StorageConfig
from dri.core.storage_timescale import Base, MetricsSample, TimescaleStorage
from dri.main import _create_storage


def test_required_timescale_url():
    with pytest.raises(ValueError, match="timescaledb_url"):
        _create_storage(StorageConfig(backend="timescaledb"))


def test_postgres_byte_counters():
    ddl = str(CreateTable(MetricsSample.__table__).compile(dialect=postgresql.dialect()))
    for col in ("memory_usage", "memory_limit", "net_io_in", "net_io_out",
                "block_io_read", "block_io_write"):
        assert f"{col} BIGINT" in ddl


async def test_hypertable_creation_failure_aborts_startup(monkeypatch):
    monkeypatch.setattr("dri.core.storage_timescale.migrate", MagicMock())
    storage = TimescaleStorage("sqlite://")
    storage.engine = MagicMock()
    connection = storage.engine.begin.return_value.__enter__.return_value
    connection.execute.side_effect = RuntimeError("extension missing")
    with pytest.raises(RuntimeError, match="extension missing"):
        await storage.init()


def test_unqualified_postgres_url_selects_installed_driver(monkeypatch):
    create = MagicMock()
    monkeypatch.setattr("dri.core.storage_timescale.create_engine", create)
    TimescaleStorage("postgresql://localhost/dri")
    assert create.call_args.args[0].drivername == "postgresql+psycopg2"
