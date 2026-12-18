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


@pytest.mark.parametrize("automatic", [False, True])
async def test_restore_once_and_suppress_repeated_change(agent, automatic):
    from dri.actions.throttle import ThrottleAction
    from dri.events.listener import ContainerEvent
    from tests.test_actions import _make_container

    container = _make_container()
    agent.docker_client.containers.get.return_value = container
    agent.throttle_action = ThrottleAction(agent.docker_client, storage=agent.storage)
    agent.config.mode = "enforce"
    agent.config.actions.throttle.cpu_shares = 256
    rule = agent.config.global_policy.rules[0]
    rule.metric, rule.action = "cpu", "throttle"
    metrics = _make_agg_metrics()
    metrics.cpu_percent = 95
    alert, = await agent.policy_engine.evaluate(metrics)
    await agent._handle_alert_action(alert)
    assert container.attrs["HostConfig"]["CpuShares"] == 256
    await agent.decisions.observe(ContainerEvent({"Action": "health_status: healthy",
                                                  "Actor": {"ID": "abc123"}}))
    assert container.update.call_count == 1
    if automatic:
        await agent.decisions.observe(ContainerEvent({"Action": "oom", "Actor": {"ID": "abc123"}}))
    else:
        await agent.decisions.rollback(alert.alert_id, "operator")
    assert container.attrs["HostConfig"]["CpuShares"] == 1024
    with pytest.raises(ValueError):
        await agent.decisions.rollback(alert.alert_id, "operator")
    await agent.decisions.propose(alert)
    assert container.update.call_count == 2
    assert (await agent.storage.get_recent_actions())[0].action_type == "rollback"
    assert (await agent.storage.audit(state="rolled_back"))[0]["reason"] == ("oom" if automatic else "manual")
