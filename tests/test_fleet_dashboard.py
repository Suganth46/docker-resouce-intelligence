import asyncio

from fastapi import FastAPI
from httpx import AsyncClient, ASGITransport

from dri.api import routes
from dri.fleet.agent import Spool
from dri.fleet.dashboard import install
from dri.fleet.receiver import Fleet
from tests.test_fleet_receiver import digest
from tests.test_phase2 import _make_metrics


async def test_concurrent_host_scoping(tmp_path, monkeypatch):
    import json

    for name in ("storage", "aggregator", "policy_engine", "agent", "recommender", "forecaster", "log_analyzer"):
        monkeypatch.setattr(routes, name, None)
    registry = tmp_path / "registry"
    registry.write_text(json.dumps({host: [digest(host)] for host in ("one", "two")}))
    fleet = Fleet(tmp_path, registry)
    app = FastAPI()
    monkeypatch.setenv("DRI_FLEET_VIEW_SHA256", digest("read"))
    install(app, fleet)
    for host, cpu in [("one", 15), ("two", 30)]:
        node = await fleet.host(host)
        spool = Spool(":memory:", host)
        spool.add("metrics", vars(_make_metrics("abcdef012345", cpu=cpu)))
        await node.accept(spool.batch())
    node.last_seen -= 40
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        assert (await client.get("/api/v1/fleet/hosts")).status_code == 401
        client.headers["X-Api-Key"] = "read"
        hosts = (await client.get("/api/v1/fleet/hosts")).json()
        assert hosts == [{"id": "one", "online": True}, {"id": "two", "online": False}]
        responses = await asyncio.gather(*[
            client.get("/api/v1/metrics", params={"host": name}) for name in ("one", "two")
        ])
        assert [r.json()["containers"][0]["cpu_percent"] for r in responses] == [15, 30]
        assert (await client.get("/api/v1/metrics")).status_code == 404
