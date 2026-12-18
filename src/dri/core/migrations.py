"""Forward-only startup migrations for SQLite and PostgreSQL."""

import sqlalchemy as sa

CURRENT_VERSION = 1
BYTE_COLUMNS = ("memory_usage", "memory_limit", "net_io_in", "net_io_out",
                "block_io_read", "block_io_write")


def migrate(conn, metadata):
    postgres = conn.dialect.name == "postgresql"
    if postgres:
        conn.execute(sa.text("SELECT pg_advisory_xact_lock(1146243401)"))
    else:
        conn.exec_driver_sql("BEGIN IMMEDIATE")

    conn.execute(sa.text(
        "CREATE TABLE IF NOT EXISTS dri_schema (id INTEGER PRIMARY KEY, version INTEGER NOT NULL)"
    ))
    version = conn.execute(sa.text("SELECT version FROM dri_schema WHERE id=1")).scalar()
    if version is not None and version != CURRENT_VERSION:
        raise RuntimeError(f"Unsupported DRI schema version {version}, expected {CURRENT_VERSION}")

    # An unversioned database is the original schema. create_all adds missing
    # tables but cannot change the types of existing PostgreSQL byte counters.
    metadata.create_all(conn)
    if version is None:
        if postgres:
            columns = {c["name"]: c["type"] for c in sa.inspect(conn).get_columns("metrics_samples")}
            for name in BYTE_COLUMNS:
                if not isinstance(columns[name], sa.BigInteger):
                    conn.exec_driver_sql(f"ALTER TABLE metrics_samples ALTER COLUMN {name} TYPE BIGINT")
        conn.execute(sa.text(
            "CREATE INDEX IF NOT EXISTS ix_alerts_ack_time ON alerts (acknowledged, timestamp)"
        ))
        conn.execute(sa.text("INSERT INTO dri_schema (id, version) VALUES (1, :version)"),
                     {"version": CURRENT_VERSION})
