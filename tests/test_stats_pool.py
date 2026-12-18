import asyncio
import threading
import time
from unittest.mock import Mock

from dri.core.collector import DockerStatsCollector


async def test_stats_queue_wait_does_not_consume_timeout_or_database_threads():
    collector = DockerStatsCollector()
    collector._parse_stats = lambda container, stats: container.name
    threads = set()

    def stats(stream):
        threads.add(threading.current_thread().name)
        time.sleep(1.5)
        return {"cpu_stats": {}}

    containers = [Mock() for _ in range(50)]
    for index, container in enumerate(containers):
        container.name = str(index)
        container.stats = stats
    try:
        batch = asyncio.gather(*(collector.collect_stats(c) for c in containers))
        await asyncio.sleep(0.1)
        assert await asyncio.wait_for(asyncio.to_thread(int, "1"), timeout=1) == 1
        assert await batch == [c.name for c in containers]
        assert len(threads) == 8
        assert all(name.startswith("dri-stats") for name in threads)
    finally:
        collector.stop()
