"""TLS-only ingestion with a separate transactional receipt ledger per host."""

import asyncio
from datetime import datetime, timezone, timedelta
import hashlib
import json
from pathlib import Path
import re
import secrets
import time

from fastapi import HTTPException, Request
from pydantic import TypeAdapter
import sqlalchemy as sa

from .protocol import Batch, Command, HOST_PATTERN, Receipt
from ..core.aggregator import MetricsAggregator
from ..core.log_analyzer import LogAnalyzer
from ..core.log_parser import mask_sensitive
from ..core.storage import MetricsStorage, MetricsSample, LogRecord, DockerEventRecord, ActionRecord
from ..utils.metrics import ContainerMetrics


def authorized(request, digests):
    if request.url.scheme != "https":
        raise HTTPException(403, "HTTPS required")
    header = request.headers.get("authorization", "")
    if not header.startswith("Bearer ") or not header[7:]:
        raise HTTPException(401, "Credential required")
    value = hashlib.sha256(header[7:].encode()).hexdigest()
    if not any(secrets.compare_digest(value, digest) for digest in digests):
        raise HTTPException(401, "Credential rejected")


class Host:
    def __init__(self, directory, name):
        self.name = name
        self.storage = MetricsStorage(str(directory / f"{name}.db"))
        self.aggregator = MetricsAggregator(self.storage)
        self.log_analyzer = LogAnalyzer(storage=self.storage)
        self.lock = asyncio.Lock()
        self.last_seen = None

    async def init(self):
        await self.storage.init()
        with self.storage.engine.begin() as conn:
            conn.exec_driver_sql("CREATE TABLE IF NOT EXISTS fleet_receipts (id TEXT PRIMARY KEY)")
            conn.exec_driver_sql("CREATE TABLE IF NOT EXISTS fleet_commands "
                                 "(id TEXT PRIMARY KEY, payload TEXT, completed INTEGER DEFAULT 0)")

    def online(self):
        return self.last_seen is not None and time.monotonic() - self.last_seen < 30

    def enqueue(self, command):
        with self.storage.engine.begin() as conn:
            conn.exec_driver_sql("INSERT OR IGNORE INTO fleet_commands(id,payload) VALUES (?,?)",
                                 (str(command.id), command.model_dump_json()))

    def store(self, batch):
        fresh = []
        with self.storage.SessionLocal.begin() as session:
            for record in batch.records:
                rid = str(record.id)
                if not session.execute(sa.text(
                    "INSERT OR IGNORE INTO fleet_receipts VALUES (:id)"
                ), {"id": rid}).rowcount:
                    continue
                timestamp = record.timestamp.astimezone(timezone.utc)
                common = dict(container_id=record.container_id, container_name=record.container_name,
                              timestamp=timestamp.replace(tzinfo=None))
                fields = record.fields
                if record.kind == "metrics":
                    values = dict(fields, **common)
                    values["timestamp"] = timestamp
                    sample = TypeAdapter(ContainerMetrics).validate_python(values)
                    data = {k: v for k, v in vars(sample).items() if k in MetricsSample.__table__.c}
                    session.add(MetricsSample(**data))
                    fresh.append(("metrics", sample))
                elif record.kind == "log":
                    entry = dict(common, message=mask_sensitive(str(fields["message"]))[:4096],
                                 level=str(fields["level"])[:10])
                    session.add(LogRecord(**entry))
                    fresh.append(("log", entry))
                elif record.kind == "event":
                    session.add(DockerEventRecord(**common, id=rid, event_type="container",
                                action=str(fields["action"])[:50],
                                attributes=json.dumps(fields.get("attributes", {}))))
                    fresh.append(("event", record))
                else:
                    command_id = str(fields["command_id"])
                    updated = session.execute(sa.text(
                        "UPDATE fleet_commands SET completed=1 WHERE id=:id AND completed=0"
                    ), {"id": command_id})
                    if updated.rowcount:
                        session.add(ActionRecord(**common, id=command_id, action_type="restart",
                                    reason="Approved remote restart", details=json.dumps(fields),
                                    success=fields["outcome"] == "restarted"))
            commands = []
            for row in session.execute(sa.text("SELECT payload FROM fleet_commands WHERE completed=0")):
                cmd = Command.model_validate_json(row[0])
                if cmd.expires_at > datetime.now(timezone.utc):
                    commands.append(cmd)
        return fresh, commands

    async def accept(self, batch):
        async with self.lock:
            try:
                fresh, commands = await asyncio.to_thread(self.store, batch)
            except (ValueError, KeyError, TypeError) as exc:
                raise HTTPException(422, "Invalid observation fields") from exc
            self.last_seen = time.monotonic()
            for kind, value in fresh:
                if kind == "metrics":
                    self.aggregator.add_metrics(value)
                elif kind == "log":
                    self.log_analyzer.ingest(value)
                elif value.fields["action"] in ("stop", "die", "destroy"):
                    self.aggregator.mark_container_stopped(value.container_id)
                elif value.fields["action"] == "start":
                    self.aggregator.unmark_container_stopped(value.container_id)
            return Receipt(version=1, host_id=self.name,
                           accepted=[r.id for r in batch.records], commands=commands)


class Fleet:
    def __init__(self, directory, credentials):
        self.directory = Path(directory)
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.credentials = Path(credentials)
        self.hosts = {}
        self.lock = asyncio.Lock()

    def registry(self):
        registry = json.loads(self.credentials.read_text())
        if not all(re.fullmatch(HOST_PATTERN, host) and isinstance(keys, list)
                   and all(re.fullmatch("[a-f0-9]{64}", key) for key in keys)
                   for host, keys in registry.items()):
            raise HTTPException(503, "Invalid host registry")
        return registry

    async def host(self, name):
        if not self.registry().get(name):
            raise HTTPException(404, "Unknown host")
        async with self.lock:
            if name not in self.hosts:
                host = Host(self.directory, name)
                await host.init()
                self.hosts[name] = host
            return self.hosts[name]

    def install(self, app, operator_digest):
        @app.post("/fleet/v1/sync", response_model=Receipt)
        async def sync(request: Request, batch: Batch):
            authorized(request, self.registry().get(batch.host_id, []))
            host = await self.host(batch.host_id)
            return await host.accept(batch)

        @app.post("/fleet/v1/approved-restarts")
        async def approve(request: Request, command: Command):
            authorized(request, [operator_digest])
            now = datetime.now(timezone.utc)
            if not now < command.expires_at <= now + timedelta(minutes=5):
                raise HTTPException(422, "Expiry must be within five minutes")
            host = await self.host(command.host_id)
            await asyncio.to_thread(host.enqueue, command)
            return {"accepted": command.id}
