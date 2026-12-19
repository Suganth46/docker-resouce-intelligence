import json
from unittest.mock import AsyncMock, Mock, patch

from dri.utils.notifications import Notifications
from dri.utils.webhooks import WebhookDispatcher


async def test_team_routing_and_cooldown(monkeypatch):
    routes = [{"provider": name, "container": "db-*", "severity": "critical",
               "url_env": name.upper()} for name in ("slack", "teams")]
    monkeypatch.setenv("DRI_NOTIFICATION_ROUTES", json.dumps(routes))
    for name in ("SLACK", "TEAMS"):
        monkeypatch.setenv(name, "https://example.invalid/private")
    sender = Notifications()
    dispatcher = AsyncMock()
    alert = Mock(container_id="abc", container_name="db-one", alert_type="warning", metric="cpu")
    await sender.send(dispatcher, alert)
    dispatcher.dispatch.assert_not_called()
    alert.alert_type = "critical"
    await sender.send(dispatcher, alert)
    await sender.send(dispatcher, alert)
    await sender.send(dispatcher, alert, "pending")
    slack, teams, pending, _ = dispatcher.dispatch.await_args_list
    assert "db-one" in slack.args[2]["text"]
    assert teams.args[2]["attachments"][0]["content"]["type"] == "AdaptiveCard"
    assert "Approval requested" in pending.args[2]["text"]
    assert pending.kwargs["raw"]


async def test_dispatch_does_not_log_webhook_secret():
    url = "https://example.invalid/private"
    dispatcher = WebhookDispatcher(max_retries=1, circuit_breaker_threshold=1)
    dispatcher._session = Mock()
    dispatcher._session.post.side_effect = RuntimeError(url)
    with patch("dri.utils.webhooks.logger") as logger:
        assert not await dispatcher.dispatch(url, "event", {})
        assert not await dispatcher.dispatch(url, "event", {})
    assert "private" not in str(logger.mock_calls)
