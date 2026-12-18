import asyncio
import time
from unittest.mock import AsyncMock, Mock

from httpx import ASGITransport, AsyncClient

from dri.api.server import DRIAPIServer
from dri.config import DRIConfig
from dri.core.aggregator import MetricsAggregator
from dri.core.collector import DockerStatsCollector
from dri.core.engine import PolicyEngine
from dri.core.storage import MetricsStorage
from dri.main import DRIAgent
from tests.test_phase2 import _make_metrics


async def test_health_and_scrape_snapshots():
    agent = DRIAgent(DRIConfig())
    agent.collector = DockerStatsCollector()
    storage = MetricsStorage(":memory:")
    await storage.init()
    aggregator = MetricsAggregator(storage)
    aggregator.add_metrics(_make_metrics())
    server = DRIAPIServer(agent.config, storage, aggregator, PolicyEngine(agent.config), agent)
    async with AsyncClient(transport=ASGITransport(app=server.app), base_url="http://test") as client:
        assert (await client.get("/health")).json()["status"] == "healthy"
        agent.collector.last_success = time.monotonic() - 90
        assert (await client.get("/health")).json()["status"] == "degraded"
        agent.collector.last_success = time.monotonic()
        agent.database_ok = False
        assert (await client.get("/health")).json()["status"] == "degraded"
        body = (await client.get("/metrics")).text
        for metric in ("container_cpu_percent", "container_memory_usage_bytes", "alerts_generated_total",
                       "actions_executed_total", "collection_duration_seconds", "collection_failures_total",
                       "log_queue_depth", "loop_lag_seconds", "database_latency_seconds"):
            assert "dri_" + metric in body
        assert 'container_id="abc123"' in body
        aggregator.mark_container_stopped("abc123")
        assert 'container_id="abc123"' not in (await client.get("/metrics")).text
    await storage.close()


async def test_supervision_restarts_crashed_loop(monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    agent = DRIAgent(DRIConfig())
    agent.running = True
    attempts = []

    async def service():
        attempts.append(True)
        if len(attempts) == 1:
            raise RuntimeError("crash")
        agent.running = False

    await agent._supervise(service)
    assert len(attempts) == 2


async def test_docker_outage_reconnects(monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    collector = DockerStatsCollector()
    collector.client = Mock()
    collector.client.containers.list.side_effect = OSError("offline")
    collector.connect = AsyncMock(side_effect=collector.stop)
    async for _ in collector.stream_metrics():
        raise AssertionError("outage returned metrics")
    collector.connect.assert_awaited_once()
    assert collector.failures == 5
