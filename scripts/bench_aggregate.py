"""Compare five aggregation passes with 20 containers and one week of minute samples."""

import asyncio
from tempfile import TemporaryDirectory
from datetime import datetime, timedelta, timezone
from statistics import median
from time import perf_counter
from unittest.mock import AsyncMock

from dri.core.aggregator import MetricsAggregator
from dri.core.storage import MetricsSample, MetricsStorage
from dri.utils.metrics import ContainerMetrics


async def main(directory):
    storage = MetricsStorage(directory + "/benchmark.db")
    await storage.init()
    now = datetime.now(timezone.utc)
    aggregator = MetricsAggregator(storage)
    with storage.engine.begin() as conn:
        for i in range(20):
            cid = str(i)
            conn.execute(MetricsSample.__table__.insert(), [
                dict(container_id=cid, timestamp=now - timedelta(minutes=m),
                     cpu_percent=20., memory_percent=45.)
                for m in range(1, 7 * 1440 + 1)
            ])
            aggregator.add_metrics(ContainerMetrics(cid, cid, now, 20, 2, 45, 100, 45, 0, 0, 0, 0, 1))
    storage.get_recent_metrics = AsyncMock(wraps=storage.get_recent_metrics)
    times = []
    for _ in range(5):
        start = perf_counter()
        assert len(await aggregator.aggregate_all()) == 20
        times.append(perf_counter() - start)
    print("Median seconds", median(times), "queries/pass", storage.get_recent_metrics.await_count / 5)
    await storage.close()


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        asyncio.run(main(directory))
