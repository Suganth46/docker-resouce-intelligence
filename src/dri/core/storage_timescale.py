"""PostgreSQL initialization for the shared storage implementation."""

import asyncio

import sqlalchemy as sa
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from ..utils.logger import get_logger
from .storage import Base, MetricsSample, SQLStorage

logger = get_logger("storage_timescale")

# A hypertable requires the partition key in every unique index. Keep the
# generated serial ID while preserving SQLite's single-column rowid alias.
sa.event.listen(
    MetricsSample.__table__,
    "after_create",
    sa.DDL(
        "ALTER TABLE metrics_samples DROP CONSTRAINT metrics_samples_pkey, "
        "ADD PRIMARY KEY (id, timestamp)"
    ).execute_if(dialect="postgresql"),
)


class TimescaleStorage(SQLStorage):
    """TimescaleDB storage backend for metrics and alerts."""

    def __init__(self, dsn: str, retention_hours: int = 168):
        self.dsn = dsn
        self.retention_hours = retention_hours
        url = sa.engine.make_url(dsn)
        if url.drivername == "postgresql":
            url = url.set(drivername="postgresql+psycopg2")
        self.engine = create_engine(url, echo=False)
        self.SessionLocal = sessionmaker(bind=self.engine)

    async def init(self) -> None:
        """Initialize database schema and TimescaleDB hypertable."""
        loop = asyncio.get_running_loop()

        def _init_db() -> None:
            # Create all tables
            Base.metadata.create_all(self.engine)

            # Setup TimescaleDB hypertable
            with self.engine.begin() as conn:
                conn.execute(sa.text(
                    "SELECT create_hypertable('metrics_samples', 'timestamp', "
                    "if_not_exists => TRUE)"
                ))

        try:
            await loop.run_in_executor(None, _init_db)
            logger.info("TimescaleDB Storage initialized")
        except Exception as e:
            logger.error(f"Failed to initialize TimescaleDB storage: {e}")
            raise
