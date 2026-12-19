"""Docker event listener for tracking container lifecycle events."""

import asyncio
import json
import threading
import time
from collections import Counter
from datetime import datetime, timezone
from typing import AsyncIterator, Dict, Any, Optional, Callable, List
import docker

from ..utils.logger import get_logger

logger = get_logger("events")


class EventType:
    """Docker event types of interest."""
    OOM = "oom"
    DIE = "die"
    CREATE = "create"
    DESTROY = "destroy"
    START = "start"
    STOP = "stop"
    HEALTH_STATUS = "health_status"


class ContainerEvent:
    """Docker container event wrapper."""

    def __init__(self, event_data: Dict[str, Any]):
        self.timestamp = datetime.now(timezone.utc).replace(tzinfo=None)
        self.event_type = event_data.get("Type", "")
        self.action = event_data.get("Action", "")
        self.actor = event_data.get("Actor", {})
        self.container_id = self.actor.get("ID", "")[:12]
        self.container_name = self.actor.get("Attributes", {}).get("name", "unknown")
        self.attributes = dict(self.actor.get("Attributes", {}))
        if self.action.startswith("health_status:"):
            self.attributes["health_status"] = self.action.partition(":")[2].strip()
            self.action = EventType.HEALTH_STATUS

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary."""
        return {
            "timestamp": self.timestamp.isoformat(),
            "event_type": self.event_type,
            "action": self.action,
            "container_id": self.container_id,
            "container_name": self.container_name,
            "attributes": self.attributes,
        }


class DockerEventListener:
    """Listen to and process Docker events."""

    INTERESTING_EVENTS = [
        EventType.OOM,
        EventType.DIE,
        EventType.CREATE,
        EventType.DESTROY,
        EventType.START,
        EventType.STOP,
        EventType.HEALTH_STATUS,
    ]

    def __init__(self, docker_client: docker.DockerClient):
        """
        Initialize event listener.

        Args:
            docker_client: Docker client instance
        """
        self.client = docker_client
        self._running = False
        self._callbacks: List[Callable] = []

    def register_callback(self, callback: Callable) -> None:
        """Register callback for events."""
        self._callbacks.append(callback)

    async def _trigger_callbacks(self, event: ContainerEvent) -> None:
        """Trigger event callbacks."""
        for callback in self._callbacks:
            try:
                if asyncio.iscoroutinefunction(callback):
                    await callback(event)
                else:
                    callback(event)
            except Exception as e:
                logger.error(f"Event callback failed: {e}")

    async def stream_events(self) -> AsyncIterator[ContainerEvent]:
        """Resume at the last Docker second, discounting already delivered events."""
        loop = asyncio.get_running_loop()
        since = int(time.time())
        delivered = Counter()
        self._running = True
        failures = 0

        def produce(queue, start, cancelled):
            error = None
            try:
                stream = self.client.events(
                    filters={"type": "container"}, decode=True, since=start
                )
                for item in stream:
                    if cancelled.is_set():
                        return
                    # Apply backpressure instead of dropping events on a full queue.
                    pending = asyncio.run_coroutine_threadsafe(queue.put(item), loop)
                    while not pending.done():
                        if cancelled.wait(0.001):
                            pending.cancel()
                            return
                    pending.result()
            except Exception as exc:
                error = exc
            finally:
                if not cancelled.is_set():
                    asyncio.run_coroutine_threadsafe(queue.put(error), loop)

        while self._running:
            queue = asyncio.Queue(maxsize=256)
            cancelled = threading.Event()
            replay = delivered.copy()
            thread = threading.Thread(
                target=produce, args=(queue, since, cancelled), daemon=True, name="docker-events"
            )
            thread.start()
            try:
                while self._running:
                    item = await queue.get()
                    if item is None or isinstance(item, Exception):
                        if item is not None:
                            logger.warning(f"Docker event stream interrupted: {item}")
                        break
                    second = item.get("time", item.get("timeNano", since * 10**9) // 10**9)
                    if second != since:
                        since = second
                        delivered.clear()
                        replay.clear()
                    key = json.dumps(item, sort_keys=True)
                    if replay[key]:
                        replay[key] -= 1
                        continue
                    delivered[key] += 1
                    failures = 0
                    event = ContainerEvent(item)
                    if event.action in self.INTERESTING_EVENTS:
                        yield event
                        await self._trigger_callbacks(event)
            finally:
                cancelled.set()
            if self._running:
                await asyncio.to_thread(thread.join)
                failures = min(failures + 1, 5)
                await asyncio.sleep(min(2 ** failures, 30))

    def stop(self) -> None:
        """Stop listening to events."""
        self._running = False
        logger.info("Event listener stopped")
