from datetime import datetime, timezone
import hashlib
import json

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from dri.fleet.agent import Spool
from dri.fleet.receiver import Fleet
from tests.test_phase2 import _make_metrics


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


async def test_lost_receipt_rotation_revocation_and_isolation(tmp_path):
    registry = tmp_path / "hosts.json"
    registry.write_text(json.dumps({"a": [digest("first")], "b": [digest("second")]}))
    fleet = Fleet(tmp_path, registry)
    app = FastAPI()
    fleet.install(app, digest("operator"))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://central") as client:
        path = "/fleet/v1/sync"
        for host, token, cpu in (("a", "first", 10), ("b", "second", 75)):
            spool = Spool(":memory:", host)
            spool.add("metrics", vars(_make_metrics("abcdef012345", cpu=cpu)))
            spool.add("log", dict(timestamp=datetime.now(timezone.utc), container_id="abcdef012345",
                                  container_name="worker", message="password=secret", level="ERROR"))
            data = spool.batch().model_dump(mode="json")
            client.headers["authorization"] = "Bearer " + token
            assert (await client.post("http://central" + path, json=data)).status_code == 403
            assert (await client.post(path, json=dict(data, host_id="unknown"))).status_code == 401
            for _ in range(2):
                response = await client.post(path, json=data)
                assert response.status_code == 200
                assert len(response.json()["accepted"]) == 2
            node = fleet.hosts[host]
            assert node.online()
            node.last_seen -= 31
            assert not node.online()
            rows = await node.storage.get_recent_metrics("abcdef012345")
            assert [r.cpu_percent for r in rows] == [cpu]
            log, = await node.storage.get_recent_logs("abcdef012345")
            assert "secret" not in log.message
        registry.write_text(json.dumps({"b": [digest("third")]}))
        assert (await client.post(path, json=data)).status_code == 401
        client.headers["authorization"] = "Bearer third"
        assert (await client.post(path, json=data)).status_code == 200
        registry.write_text("{}")
        assert (await client.post(path, json=data)).status_code == 401
