# Database upgrades and recovery

Back up before deploying a new version. Startup upgrades unversioned tables to
schema 1, including PostgreSQL byte counters, and checks the version on every
start. Allow a maintenance window for table locks and sufficient free space for
a rewrite. A newer unsupported version stops startup. Restore the pre-upgrade
backup to a separate database to roll back. Keep backups encrypted and restrict
access because they contain log evidence.

## SQLite

Run on the agent host with access to the database directory and WAL files.
The backup uses SQLite's online backup API while writes continue.

```sh
python -m dri.backup backup /var/lib/dri/metrics.db /secure/dri.db
python -m dri.backup restore /secure/dri.db /var/lib/dri/recovered.db
```

Both operations require a new destination and verify integrity. Stop the agent
before changing storage.sqlite_path to the recovered database. Restore ownership
for the agent user, start the agent, and check recent metrics and event counts.
Retain the original database and its WAL files until verification succeeds.

## TimescaleDB

Use a PostgreSQL client matching the server major version. Configure connection
settings through libpq and a protected password file. Take a consistent online
dump of the database named dri, then restore into an empty database with
matching PostgreSQL and TimescaleDB versions. Run as the database owner with
permission to install extensions.

```sh
set -eu
umask 077
pg_dump -Fc -d dri -f dri.dump
pg_restore --list dri.dump >/dev/null
createdb dri_recovered
psql -X -v ON_ERROR_STOP=1 -d dri_recovered -c 'CREATE EXTENSION IF NOT EXISTS timescaledb'
psql -X -v ON_ERROR_STOP=1 -d dri_recovered -c 'SELECT timescaledb_pre_restore()'
pg_restore --exit-on-error --no-owner -d dri_recovered dri.dump
psql -X -v ON_ERROR_STOP=1 -d dri_recovered -c 'SELECT timescaledb_post_restore()'
psql -X -d dri_recovered -c 'SELECT count(*), max(timestamp) FROM metrics_samples'
```

Use a single restore worker. If restoration fails, leave the live database
unchanged and retry in a fresh database. Verify counts and the newest samples
before stopping the agent and switching storage.timescaledb_url.
