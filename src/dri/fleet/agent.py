"""Outbound-only collector. No policy engine, API server or forecasting service."""

import argparse
import asyncio
from datetime import datetime, timezone
import logging
from pathlib import Path
import sqlite3
import ssl
from urllib.parse import urlsplit
from uuid import uuid4

import aiohttp
import docker

from .protocol import Batch, Observation, Receipt
from ..config import LogConfig
from ..core.collector import DockerStatsCollector
from ..core.log_collector import DockerLogCollector
from ..events.listener import DockerEventListener

logger = logging.getLogger(__name__)


class Spool:
    def __init__(self, path, host, capacity=10000):
        Batch(version=1, host_id=host, records=[])
        self.host, self.capacity = host, capacity
        self.db = sqlite3.connect(path)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS queue (id TEXT UNIQUE, payload TEXT);
            CREATE TABLE IF NOT EXISTS commands (id TEXT PRIMARY KEY, result TEXT);
            CREATE TABLE IF NOT EXISTS identity (host TEXT PRIMARY KEY);
        """)
        with self.db:
            identity = self.db.execute("SELECT host FROM identity").fetchone()
            if identity and identity[0] != host:
                raise ValueError("Spool belongs to another host")
            self.db.execute("INSERT OR IGNORE INTO identity VALUES (?)", (host,))

    def add(self, kind, data):
        fields = dict(data)
        timestamp = fields.pop("timestamp")
        if not timestamp.tzinfo:
            timestamp = timestamp.replace(tzinfo=timezone.utc)
        record = Observation(id=uuid4(), kind=kind, timestamp=timestamp,
                             container_id=fields.pop("container_id"),
                             container_name=fields.pop("container_name"), fields=fields)
        with self.db:
            self.db.execute("INSERT INTO queue VALUES (?, ?)", (str(record.id), record.model_dump_json()))
            self.db.execute("DELETE FROM queue WHERE rowid <= (SELECT rowid FROM queue "
                            "ORDER BY rowid DESC LIMIT 1 OFFSET ?)", (self.capacity,))

    def batch(self):
        rows = self.db.execute("SELECT payload FROM queue ORDER BY rowid LIMIT 100")
        return Batch(version=1, host_id=self.host,
                     records=[Observation.model_validate_json(row[0]) for row in rows])

    def ack(self, batch, receipt):
        accepted = set(receipt.accepted)
        if receipt.host_id != self.host or not accepted <= {r.id for r in batch.records}:
            raise ValueError("Receipt mismatch")
        with self.db:
            self.db.executemany("DELETE FROM queue WHERE id=?", [(str(k),) for k in accepted])

    async def save_logs(self, entries):
        for entry in entries:
            self.add("log", entry)

    async def cleanup_old_logs(self, hours):
        return 0  # Acknowledgement and queue capacity govern spool lifetime.

    async def execute(self, command, client):
        if command.host_id != self.host:
            raise ValueError("Command host mismatch")
        key = str(command.id)
        with self.db:
            claimed = self.db.execute("INSERT OR IGNORE INTO commands VALUES (?, 'uncertain')",
                                      (key,)).rowcount
        if claimed:
            def restart():
                if command.expires_at <= datetime.now(timezone.utc):
                    return "expired"
                container = client.containers.get(command.container_id)
                if (container.id != command.container_id or container.status != "running"
                        or container.labels.get("dri.remote-restart") != "true"):
                    return "refused"
                container.restart(timeout=10)
                return "restarted"
            try:
                outcome = await asyncio.to_thread(restart)
            except Exception:
                outcome = "uncertain"
            with self.db:
                self.db.execute("UPDATE commands SET result=? WHERE id=?", (outcome, key))
        outcome, = self.db.execute("SELECT result FROM commands WHERE id=?", (key,)).fetchone()
        self.add("result", dict(container_id=command.container_id[:12], container_name="remote",
                                command_id=key, outcome=outcome, timestamp=datetime.now(timezone.utc)))


def endpoint(server):
    url = urlsplit(server)
    if url.scheme != "https" or not url.hostname or url.username or url.query or url.fragment:
        raise ValueError("Expected an HTTPS origin")
    return server.rstrip("/") + "/fleet/v1/sync"


async def run(args):
    url = endpoint(args.server)
    tls = ssl.create_default_context(cafile=args.ca)
    spool = Spool(args.spool, args.host)
    client = docker.from_env()
    collector = DockerStatsCollector()
    collector.client = client
    events = DockerEventListener(client)
    logs = DockerLogCollector(client, LogConfig(enabled=True), spool)

    async def samples():
        async for sample in collector.stream_metrics():
            spool.add("metrics", vars(sample))

    async def lifecycle():
        async for event in events.stream_events():
            spool.add("event", dict(container_id=event.container_id, container_name=event.container_name,
                                    timestamp=event.timestamp, action=event.action,
                                    attributes={"health_status": event.attributes.get("health_status")}))

    async def sync():
        delay = 1
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
            while True:
                try:
                    batch = spool.batch()
                    token = Path(args.token_file).read_text().strip()
                    async with session.post(url, json=batch.model_dump(mode="json"), ssl=tls,
                                            allow_redirects=False,
                                            headers={"Authorization": "Bearer " + token}) as resp:
                        if resp.status != 200:
                            raise ValueError("Exchange rejected")
                        receipt = Receipt.model_validate(await resp.json())
                    spool.ack(batch, receipt)
                    for command in receipt.commands:
                        await spool.execute(command, client)
                    delay = 1
                    await asyncio.sleep(0.1 if len(batch.records) == 100 else 5)
                except (OSError, aiohttp.ClientError, asyncio.TimeoutError, ValueError):
                    logger.warning("Fleet exchange failed, retaining queued observations")
                    await asyncio.sleep(delay)
                    delay = min(60, 2 * delay)

    try:
        await asyncio.gather(samples(), lifecycle(), logs.run(), sync())
    finally:
        events.stop()
        collector.stop()
        logs.stop()
        await logs.close()
        client.close()
        spool.db.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for name in ("host", "server", "token-file", "spool"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--ca")
    asyncio.run(run(parser.parse_args()))
