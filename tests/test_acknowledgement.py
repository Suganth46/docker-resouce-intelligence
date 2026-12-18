from httpx import ASGITransport, AsyncClient

from dri.api.server import DRIAPIServer
from dri.config import DRIConfig
from dri.core.aggregator import MetricsAggregator
from dri.core.engine import PolicyEngine
from dri.core.storage import MetricsStorage
from tests.test_timescale import _make_alert


async def check_ack(storage):
    await storage.save_alert(_make_alert())
    cfg = DRIConfig(api={"api_key": "operator"})
    server = DRIAPIServer(cfg, storage, MetricsAggregator(storage), PolicyEngine(cfg))
    async with AsyncClient(transport=ASGITransport(app=server.app), base_url="http://test") as client:
        path = "/api/v1/alerts/alert-1/acknowledge"
        assert (await client.post(path)).status_code == 401
        client.headers["X-Api-Key"] = "operator"
        assert (await client.post(path.replace("alert-1", "unknown"))).status_code == 404
        for _ in range(2):
            assert (await client.post(path)).json()["acknowledged"]
        assert (await client.get("/api/v1/alerts")).json()["alerts"][0]["acknowledged"]
    assert (await storage.get_recent_alerts())[0].acknowledged


async def test_sqlite_ack():
    storage = MetricsStorage(":memory:")
    await storage.init()
    try:
        await check_ack(storage)
    finally:
        await storage.close()
