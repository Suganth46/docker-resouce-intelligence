import asyncio
import signal
from unittest.mock import AsyncMock, Mock

from dri.api.server import AgentServer, DRIAPIServer
from dri.config import DRIConfig
from dri.main import DRIAgent


async def test_sigterm_drains_api_and_logs_before_storage(monkeypatch):
    agent = DRIAgent(DRIConfig())
    order = []
    agent.storage = AsyncMock()
    agent.storage.close.side_effect = lambda: order.append("storage")
    agent.log_collector = Mock()
    agent.log_collector.run = asyncio.Event().wait
    agent.log_collector.close = AsyncMock(side_effect=lambda: order.append("logs"))
    agent.api_server = DRIAPIServer(agent.config, agent.storage, Mock(), Mock())
    for name in ("_collect_metrics_loop", "_aggregate_metrics_loop", "_policy_check_loop",
                 "_event_listener_loop", "_recommendation_cache_loop", "_container_status_loop"):
        monkeypatch.setattr(agent, name, asyncio.Event().wait)

    async def serve(server):
        with server.capture_signals():
            signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
            while not server.should_exit:
                await asyncio.sleep(0.01)
            order.append("api")

    monkeypatch.setattr(AgentServer, "serve", serve)
    previous = signal.getsignal(signal.SIGTERM)
    await asyncio.wait_for(agent.run(), 5)
    assert signal.getsignal(signal.SIGTERM) == previous
    assert order == ["api", "logs", "storage"]
