"""Format and route selected alerts without exposing webhook URLs or raw logs."""

from fnmatch import fnmatchcase
import json
import os
import time


class Notifications:
    def __init__(self):
        self.routes = json.loads(os.getenv("DRI_NOTIFICATION_ROUTES", "[]"))
        self.until = {}
        for route in self.routes:
            if route["provider"] not in ("slack", "teams"):
                raise ValueError("Unsupported notification provider")
            if not os.getenv(route["url_env"], "").startswith("https://"):
                raise ValueError("Notification routes require an HTTPS webhook in the environment")
            if not isinstance(route.get("cooldown", 300), int) or route.get("cooldown", 300) < 0:
                raise ValueError("Invalid notification cooldown")

    async def send(self, dispatcher, alert, kind="alert"):
        if not dispatcher or not self.routes:
            return
        now = time.monotonic()
        self.until = {key: expiry for key, expiry in self.until.items() if expiry > now}
        for index, route in enumerate(self.routes):
            if not fnmatchcase(alert.container_name, route.get("container", "*")):
                continue
            if not fnmatchcase(alert.alert_type, route.get("severity", "*")):
                continue
            key = (index, kind, alert.container_id, alert.alert_type, alert.metric)
            if key in self.until:
                continue
            self.until[key] = now + route.get("cooldown", 300)
            title = "Approval requested" if kind == "pending" else "DRI alert"
            text = f"{title} · {alert.container_name} · {alert.alert_type} · {alert.metric}"
            if route["provider"] == "slack":
                payload = {"text": text, "mrkdwn": False}
            else:
                payload = {"type": "message", "attachments": [{
                    "contentType": "application/vnd.microsoft.card.adaptive",
                    "content": {"type": "AdaptiveCard", "version": "1.4",
                                "body": [{"type": "TextBlock", "text": text, "wrap": True}]},
                }]}
            await dispatcher.dispatch(os.environ[route["url_env"]], kind, payload, raw=True)
