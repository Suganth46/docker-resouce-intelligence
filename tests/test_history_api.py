from datetime import datetime, timedelta
from unittest.mock import AsyncMock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from dri.api import routes
from tests.test_phase2 import _make_metrics


def test_history_downsampling_preserves_order_and_multicore(monkeypatch):
    storage = AsyncMock()
    storage.get_recent_metrics.return_value = [
        _make_metrics(cpu=i * 40, ts=datetime(2026, 1, 1) + timedelta(minutes=i))
        for i in range(7)
    ]
    monkeypatch.setattr(routes, "storage", storage)
    app = FastAPI()
    app.include_router(routes.router)
    rows = TestClient(app).get("/api/v1/metrics/abc/history?points=3").json()
    assert [r["cpu_percent"] for r in rows] == [0, 120, 240]
    assert all(r["timestamp"].endswith(("Z", "+00:00")) for r in rows)
    storage.get_recent_metrics.assert_awaited_once_with("abc", minutes=60)
