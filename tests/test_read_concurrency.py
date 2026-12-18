import asyncio

from dri.core.storage import MetricsStorage


async def test_200_parallel_history_queries_do_not_starve_session_close(tmp_path):
    storage = MetricsStorage(str(tmp_path / "history.db"))
    await storage.init()
    try:
        reads = asyncio.gather(*(storage.get_recent_metrics(str(i)) for i in range(200)))
        assert await asyncio.wait_for(reads, 10) == [[] for _ in range(200)]
    finally:
        await storage.close()
