from datetime import timedelta
from unittest.mock import AsyncMock, Mock

import pytest
import pytest_asyncio

from dri.config import DRIConfig, ThresholdRule
from dri.core.engine import PolicyEngine
from dri.core.storage import MetricsStorage
from dri.main import DRIAgent
from tests.test_engine_dedup import _make_agg_metrics


@pytest_asyncio.fixture
async def agent():
    cfg = DRIConfig()
    cfg.global_policy.rules = [
        ThresholdRule(metric="memory", operator=">", value=80, duration_seconds=0, action="restart")
    ]
    app = DRIAgent(cfg)
    app.storage = MetricsStorage(":memory:")
    await app.storage.init()
    app.policy_engine = PolicyEngine(cfg)
    app.aggregator = Mock()
    app.aggregator.is_container_stopped.return_value = False
    app.aggregator.aggregate = AsyncMock(return_value=_make_agg_metrics())
    app.docker_client = Mock()
    app.docker_client.containers.get.return_value.status = "running"
    app.heal_action = AsyncMock()
    app.heal_action.graceful_restart.return_value = {"success": True}
    try:
        yield app
    finally:
        await app.storage.close()


async def propose(app):
    alert, = await app.policy_engine.evaluate(_make_agg_metrics())
    await app._handle_alert_action(alert)
    app.heal_action.graceful_restart.assert_not_called()
    return alert.alert_id


async def test_safe_default(agent):
    await propose(agent)
    row, = await agent.storage.audit()
    assert row["state"] == "dry_run"
    assert row["parameters"] == {"stop_timeout": 30}
    agent.docker_client.containers.get.assert_not_called()


@pytest.mark.parametrize("case", ["approve", "reject", "expire", "recovered", "stopped"])
async def test_pending_actions(agent, case):
    agent.config.global_policy.mode = "approval"
    key = await propose(agent)
    if case == "expire":
        alert, expiry, params = agent.decisions.pending[key]
        agent.decisions.pending[key] = alert, expiry - timedelta(days=1), params
    if case == "recovered":
        agent.aggregator.aggregate.return_value.memory_percent = 10
    if case == "stopped":
        agent.docker_client.containers.get.return_value.status = "exited"
    if case in ("approve", "reject"):
        await agent.decisions.decide(key, case == "approve", "operator")
    with pytest.raises(ValueError):
        await agent.decisions.decide(key, True, "operator")
    assert agent.heal_action.graceful_restart.await_count == int(case == "approve")
    states = [row["state"] for row in await agent.storage.audit("abc123")]
    assert states[-1] == "pending"
    if case == "approve":
        assert states == ["executed", "executing", "approved", "pending"]
