from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

from tests.test_phase2 import _make_metrics


async def test_aggregate_reads_history_once():
    from dri.core.aggregator import MetricsAggregator

    storage = AsyncMock()
    storage.get_recent_metrics.return_value = [
        _make_metrics(cpu=30, ts=datetime.now(timezone.utc) - timedelta(minutes=10))
    ]
    aggregator = MetricsAggregator(storage)
    aggregator.add_metrics(_make_metrics(cpu=10))
    result = await aggregator.aggregate("abc123")
    storage.get_recent_metrics.assert_awaited_once_with("abc123", minutes=60)
    assert result.cpu_percent_5m == 10
    assert result.cpu_percent_15m == result.cpu_percent_60m == 20
