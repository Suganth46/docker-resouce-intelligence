import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from pydantic import ValidationError

from dri.config import DRIConfig, watch_config
from dri.core.engine import PolicyEngine
from dri.main import DRIAgent, runtime_config
from tests.test_engine_dedup import _make_agg_metrics


def test_override_precedence(tmp_path, monkeypatch):
    path = tmp_path / "agent.yaml"
    path.write_text("api: {port: 8123}\nlog_level: DEBUG")
    for name in ("DRI_LOG_LEVEL", "DRI_API_PORT"):
        monkeypatch.delenv(name, raising=False)
    config = runtime_config(path)
    assert (config.api.port, config.log_level) == (8123, "DEBUG")
    monkeypatch.setenv("DRI_LOG_LEVEL", "WARNING")
    monkeypatch.setenv("DRI_API_PORT", "8001")
    config = runtime_config(path)
    assert (config.api.port, config.log_level) == (8001, "WARNING")
    config = runtime_config(path, 8000, "INFO")
    assert (config.api.port, config.log_level) == (8000, "INFO")


@pytest.mark.parametrize("data", [{"api": {"prot": 80}}, {"storage": {"influxdb_enabled": True}},
                                  {"log_leve": "DEBUG"}])
def test_unknown_keys(data):
    with pytest.raises(ValidationError):
        DRIConfig.model_validate(data)


async def test_watch_changes_evaluation_and_rejects_invalid_edits(tmp_path):
    path = tmp_path / "agent.yaml"
    agent = DRIAgent(DRIConfig())
    agent.storage = AsyncMock()
    agent.policy_engine = PolicyEngine(agent.config)
    metrics = _make_agg_metrics()
    assert not await agent.policy_engine.evaluate(metrics)
    watcher = asyncio.create_task(watch_config(path, agent._reload_policies, 0.01))
    try:
        await asyncio.sleep(0)
        path.write_text("global_policy:\n  name: global\n  rules:\n"
                        "    - {metric: memory, operator: '>', value: 80, duration_seconds: 0, action: warning}")
        await asyncio.sleep(0.1)
        assert await agent.policy_engine.evaluate(metrics)
        active = agent.policy_engine.config
        with patch("dri.config.logger.error") as error:
            path.write_text("global_policy: {typo: true}")
            await asyncio.sleep(0.1)
            assert error.called
            assert agent.policy_engine.config is active
            agent.storage.append_decision.assert_awaited_once()
            assert agent.storage.append_decision.await_args.args[0]["state"] == "config_reload"
    finally:
        watcher.cancel()
        await asyncio.gather(watcher, return_exceptions=True)
