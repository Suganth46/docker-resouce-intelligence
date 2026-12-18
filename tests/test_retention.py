import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

from dri.config import DRIConfig
from dri.core.aggregator import MetricsAggregator
from dri.core.background import RecommendationCacheWorker
from dri.core.storage import MetricsStorage, ActionRecord, AlertRecord, DockerEventRecord
from dri.main import DRIAgent
from tests.test_phase2 import _make_metrics


async def test_retention_and_removed_containers():
    storage = MetricsStorage(":memory:")
    await storage.init()
    try:
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        models = (ActionRecord, AlertRecord, DockerEventRecord)
        with storage.SessionLocal.begin() as session:
            for model in models:
                session.add(model(id="old", timestamp=now - timedelta(days=2)))
                session.add(model(id="new", timestamp=now))
        await storage.cleanup_old_data(24)
        with storage.SessionLocal() as session:
            for model in models:
                assert [row.id for row in session.query(model)] == ["new"]
        await storage.save_recommendation_cache("gone", {}, now)
        await storage.save_forecast_cache("gone", "cpu_percent", 24, {}, now)
        agg = MetricsAggregator(storage)
        agg.add_metrics(_make_metrics("gone"))
        agg._windows.clear()
        await RecommendationCacheWorker(storage, agg, AsyncMock(), None)._refresh_all()
        assert not await storage.get_all_recommendation_caches()
        assert await storage.get_forecast_cache("gone", "cpu_percent", 24) is None
    finally:
        await storage.close()


async def test_hourly_retention_without_metrics(monkeypatch):
    agent = DRIAgent(DRIConfig())
    agent.storage = AsyncMock()
    agent.running = True

    async def tick(delay):
        assert delay == 3600
        agent.running = agent.storage.cleanup_old_data.await_count < 2

    monkeypatch.setattr(asyncio, "sleep", tick)
    await agent._retention_loop()
    assert agent.storage.cleanup_old_data.await_count == 2
