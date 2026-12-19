"""Main DRI agent orchestrator."""

import asyncio
import signal
import os
import sys
import uuid
import time
from datetime import datetime, timezone
from typing import Optional
import docker

from .config import DRIConfig, load_config, watch_config, StorageConfig, throttle_resource
from .core.root_cause import RootCauseService
from .core.llm_client import OllamaClient
from .core.log_analyzer import LogAnalyzer, summary
from .core.log_collector import DockerLogCollector
from .core.collector import DockerStatsCollector
from .core.storage import MetricsStorage
from .core.storage_base import StorageBackend
from .core.aggregator import MetricsAggregator
from .core.engine import PolicyEngine
from .core.decisions import Decisions
from .events.listener import DockerEventListener
from .actions.throttle import ThrottleAction
from .actions.isolate import IsolateAction
from .actions.heal import HealAction
from .api.server import DRIAPIServer
from .utils.logger import setup_logging, get_logger
from .utils.metrics import Action, AggregatedMetrics
from .utils.webhooks import WebhookDispatcher
from .utils.notifications import Notifications

logger_module = get_logger("main")


def _create_storage(cfg: StorageConfig) -> StorageBackend:
    """Storage factory: returns the backend selected by config.

    Explicit TimescaleDB configuration requires a URL.
    """
    if cfg.backend == "timescaledb":
        if not cfg.timescaledb_url or not cfg.timescaledb_url.strip():
            raise ValueError("timescaledb_url is required for TimescaleDB")
        from .core.storage_timescale import TimescaleStorage
        logger_module.info("Storage backend: TimescaleDB")
        return TimescaleStorage(
            dsn=cfg.timescaledb_url,
            retention_hours=cfg.retention_hours,
        )

    logger_module.info(
        f"Storage backend: SQLite ({cfg.sqlite_path!r})"
    )
    return MetricsStorage(cfg.sqlite_path)


class DRIAgent:
    """Main Docker Resource Intelligence agent."""

    def __init__(self, config: DRIConfig, config_path: Optional[str] = None):
        self.config_path = config_path
        """
        Initialize DRI agent.

        Args:
            config: DRI configuration
        """
        self.config = config
        self.running = False

        # Initialize components
        self.docker_client: Optional[docker.DockerClient] = None
        self.collector: Optional[DockerStatsCollector] = None
        self.storage: Optional[StorageBackend] = None
        self.aggregator: Optional[MetricsAggregator] = None
        self.policy_engine: Optional[PolicyEngine] = None
        self.log_collector: Optional[DockerLogCollector] = None
        self.root_cause: Optional[RootCauseService] = None
        self.log_analyzer: Optional[LogAnalyzer] = None
        self.event_listener: Optional[DockerEventListener] = None
        self.api_server: Optional[DRIAPIServer] = None
        self.webhook_dispatcher: Optional[WebhookDispatcher] = None
        self.notifications = Notifications()

        # Action handlers
        self.throttle_action: Optional[ThrottleAction] = None
        self.isolate_action: Optional[IsolateAction] = None
        self.heal_action: Optional[HealAction] = None

        # Counters for monitoring
        self.alerts_generated = 0
        self.actions_executed = 0
        self.loop_lag = 0.0
        self.database_latency = 0.0
        self.database_ok = True
        self.failed_loops = set()

        # Event & restart tracking
        self.restart_counts: dict[str, int] = {}
        self._container_died: set[str] = set()

        # Per-(container_id, rule_key) action cooldown to prevent repeating
        # the same throttle/isolate/restart/webhook every policy-check tick.
        # Key: (container_id, alert_type, metric), Value: last-fired timestamp.
        self.decisions = Decisions(self)
        self._excluded_action_ids = set()
        self._action_cooldowns: dict[tuple, datetime] = {}
        self._ACTION_COOLDOWN_SECONDS: int = 120  # 2 minutes between repeats
        self._oom_last_alerted: dict[str, datetime] = {}
        self._policy_tasks: dict[str, asyncio.Task] = {}

    @property
    def metrics_processed(self) -> int:
        """Total metrics processed by the agent."""
        return self.aggregator.metrics_processed if self.aggregator else 0

    async def initialize(self) -> None:
        """Initialize all agent components."""
        logger_module.info("Initializing DRI agent...")

        try:
            # Docker client
            self.docker_client = docker.from_env()
            logger_module.info("Connected to Docker daemon")

            # Storage — backend determined by config flag
            self.storage = _create_storage(self.config.storage)
            await self.storage.init()
            await self.decisions.recover()

            if self.config.logs.enabled:
                llm = self.config.logs.llm
                if llm.enabled:
                    client = OllamaClient(llm.base_url, llm.model, llm.timeout_seconds,
                                          {"num_ctx": llm.num_ctx, "num_predict": llm.max_output_tokens,
                                           "temperature": llm.temperature},
                                          probe_interval_seconds=llm.probe_interval_seconds)
                    self.root_cause = RootCauseService(client, None, llm)
                self.log_analyzer = LogAnalyzer(
                    self.config.logs.crash_patterns, warmup_minutes=self.config.logs.warmup_minutes,
                    memory_growth_pct=self.config.logs.memory_growth_pct,
                    cpu_saturation_pct=self.config.logs.cpu_saturation_pct,
                    surge_warmup_minutes=self.config.logs.surge_warmup_minutes,
                    policy_exclude_names=self.config.policy_exclude_names,
                    storage=self.storage, root_cause=self.root_cause,
                )
                self.log_collector = DockerLogCollector(
                    self.docker_client, self.config.logs, self.storage, self.log_analyzer.ingest
                )

                self.log_analyzer.collection_info = self.log_collector.collection_info
                self.log_analyzer.collection_state = self.log_collector.collection_state

            # Aggregator
            self.aggregator = MetricsAggregator(self.storage)

            # Policy engine
            self.policy_engine = PolicyEngine(self.config)
            self.policy_engine.register_alert_callback(self._on_alert)

            # Collector
            self.collector = DockerStatsCollector()
            await self.collector.connect()

            # Event listener
            self.event_listener = DockerEventListener(self.docker_client)
            self.event_listener.register_callback(self._on_docker_event)

            # Webhook dispatcher
            self.webhook_dispatcher = WebhookDispatcher()
            await self.webhook_dispatcher.init_session()

            # Action handlers
            self.throttle_action = ThrottleAction(self.docker_client, storage=self.storage)
            await self.throttle_action.initialize()
            self.isolate_action = IsolateAction(self.docker_client)
            self.heal_action = HealAction(self.docker_client, self.webhook_dispatcher)

            # API server
            if self.storage is None or self.aggregator is None or self.policy_engine is None:
                raise RuntimeError("Missing API dependencies")
            self.api_server = DRIAPIServer(
                self.config,
                self.storage,
                self.aggregator,
                self.policy_engine,
                self,  # agent reference for live counters
                log_analyzer=self.log_analyzer,
            )

            logger_module.info("DRI agent initialized successfully")

        except Exception as e:
            logger_module.error(f"Failed to initialize agent: {e}")
            raise

    async def _on_alert(self, alert) -> None:
        """Handle generated alerts."""
        self.alerts_generated += 1
        logger_module.warning(
            f"Alert generated: {alert.alert_type} "
            f"[container={alert.container_id}, metric={alert.metric}, value={alert.current_value}]"
        )

        if self.log_analyzer:
            async def enrich():
                metrics = await self.aggregator.aggregate(alert.container_id) if self.aggregator else None
                return await self.log_analyzer.explain(alert.container_id, 10, metrics)

            try:
                explanation = await asyncio.wait_for(enrich(), timeout=2.0)
                if explanation.verdict != "none":
                    evidence = " | evidence: " + summary(explanation)
                    alert.message = alert.message[:500 - len(evidence)] + evidence
                    if self.root_cause:
                        self.root_cause.enqueue(explanation)
            except Exception as exc:
                logger_module.warning("Alert enrichment unavailable", container_id=alert.container_id, error=type(exc).__name__)

        # Save to storage
        if self.storage:
            try:
                await self.storage.save_alert(alert)
            except Exception:
                cid = alert.container_id
                if self._oom_last_alerted.get(cid) == alert.timestamp:
                    self._oom_last_alerted.pop(cid, None)
                raise

        await self.notifications.send(self.webhook_dispatcher, alert)

    async def _on_docker_event(self, event) -> None:
        """Handle Docker events.

        Persists event record to storage and tracks container restarts.
        Definition of restart count: A container restart is counted when a
        ``die`` event for a container_id is followed by a subsequent ``start``
        event for the same container_id.
        """
        logger_module.info(
            f"Docker event: {event.action} "
            f"[container={event.container_id}, name={event.container_name}]"
        )

        cid = getattr(event, "container_id", "")
        action = getattr(event, "action", "")

        if cid:
            if action in ("die", "stop", "destroy"):
                self._mark_container_stopped(cid)
            elif action == "start" and self.aggregator:
                self.aggregator.unmark_container_stopped(cid)

            if action == "die":
                self._container_died.add(cid)
            elif action == "start":
                if cid in self._container_died:
                    self.restart_counts[cid] = self.restart_counts.get(cid, 0) + 1
                    self._container_died.remove(cid)
                    if self.aggregator:
                        self.aggregator.update_restart_count(cid, self.restart_counts[cid])

        if self.storage:
            await self.storage.save_event(event)
        try:
            await self.decisions.observe(event)
        except ValueError as exc:
            logger_module.warning(f"Automatic rollback unavailable: {exc}")

    def _mark_container_stopped(self, container_id: str) -> None:
        if self.aggregator:
            self.aggregator.mark_container_stopped(container_id)
        if self.policy_engine:
            self.policy_engine.clear_violations(container_id)
        self._oom_last_alerted.pop(container_id, None)

    def healthy(self):
        stale_after = max(30, 3 * self.config.collector_interval)
        return (self.database_ok and not self.failed_loops and self.collector is not None
                and time.monotonic() - self.collector.last_success < stale_after)

    async def _monitor(self):
        from sqlalchemy import text

        def ping():
            with self.storage.engine.connect() as connection:
                connection.execute(text("SELECT 1"))

        while self.running:
            deadline = time.monotonic() + 1
            await asyncio.sleep(1)
            self.loop_lag = max(0, time.monotonic() - deadline)
            if self.storage:
                started = time.monotonic()
                try:
                    await asyncio.wait_for(asyncio.to_thread(ping), timeout=3)
                    self.database_ok = True
                except Exception:
                    self.database_ok = False
                self.database_latency = time.monotonic() - started

    async def _supervise(self, service):
        while self.running:
            try:
                await service()
            except Exception as exc:
                logger_module.error(f"{service.__name__} failed: {exc}")
            if self.running:
                self.failed_loops.add(service.__name__)
                await asyncio.sleep(2)
                self.failed_loops.discard(service.__name__)

    async def _collect_metrics_loop(self) -> None:
        """Continuously collect metrics."""
        if not self.collector:
            return

        logger_module.info(
            f"Starting metrics collection (interval: {self.config.collector_interval}s)"
        )

        try:
            async for metrics in self.collector.stream_metrics(
                interval=self.config.collector_interval
            ):
                if not self.running:
                    break

                # Store metrics
                if self.storage:
                    await self.storage.save_metrics(metrics)

                # Add to aggregator window
                if self.aggregator:
                    self.aggregator.add_metrics(metrics)

        except Exception as e:
            logger_module.error(f"Metrics collection error: {e}")

    async def _retention_loop(self):
        while self.running:
            try:
                await self.storage.cleanup_old_data(self.config.storage.retention_hours)
            except Exception as exc:
                logger_module.error(f"Retention failed: {exc}")
            await asyncio.sleep(3600)

    async def _aggregate_metrics_loop(self) -> None:
        """Continuously aggregate metrics."""
        logger_module.info(
            f"Starting metrics aggregation (interval: {self.config.aggregator_interval}s)"
        )

        while self.running:
            try:
                await asyncio.sleep(self.config.aggregator_interval)

                if not self.aggregator:
                    continue

                # Aggregate all metrics
                if self.log_analyzer:
                    for cid in list(self.aggregator._windows):
                        self.aggregator.update_log_stats(cid, self.log_analyzer.stats(cid))
                all_metrics = await self.aggregator.aggregate_all()

            except Exception as e:
                logger_module.error(f"Aggregation error: {e}")

    async def _policy_check_loop(self) -> None:
        """Continuously evaluate policies."""
        logger_module.info(
            f"Starting policy checks (interval: {self.config.policy_check_interval}s)"
        )

        while self.running:
            try:
                await asyncio.sleep(self.config.policy_check_interval)
                await self.decisions.expire()

                if not self.running:
                    break
                if not self.aggregator or not self.policy_engine:
                    continue

                # Evaluate policies for all containers
                if self.log_analyzer:
                    for cid in list(self.aggregator._windows):
                        self.aggregator.update_log_stats(cid, self.log_analyzer.stats(cid))
                all_metrics = await self.aggregator.aggregate_all()

                if not self.running:
                    break
                for cid, metrics in all_metrics.items():
                    if metrics.container_status != "running" or self.aggregator.is_container_stopped(cid):
                        self.policy_engine.clear_violations(cid)
                        self._oom_last_alerted.pop(cid, None)
                    elif cid not in self._policy_tasks:
                        # Avoid overlapping actions or queuing stale samples for a busy container.
                        self._policy_tasks[cid] = asyncio.create_task(self._check_container(metrics))
            except Exception as e:
                logger_module.error(f"Policy check error: {e}")

    async def _check_container(self, metrics: AggregatedMetrics) -> None:
        cid = metrics.container_id
        try:
            if not self.running or self.aggregator.is_container_stopped(cid):
                return
            alerts = await self.policy_engine.evaluate(metrics)
            for alert in alerts or ():
                if not self.running:
                    return
                await self._handle_alert_action(alert)

            if not self.running or self.aggregator.is_container_stopped(cid):
                return
            await self._restore_cleared_throttles(metrics)
            if self.running and not self.aggregator.is_container_stopped(cid):
                await self._check_oom_prediction(metrics)
        except Exception:
            logger_module.exception(f"Policy check failed for container {cid}")
        finally:
            self._policy_tasks.pop(cid, None)

    async def _check_oom_prediction(self, metrics) -> None:
        """Emit a deduplicated warning alert when OOM risk is critical."""
        if not self.heal_action:
            return
        cid = metrics.container_id
        try:
            oom = await self.heal_action.predict_oom(metrics)
            if oom.get("risk_level") != "critical":
                self._oom_last_alerted.pop(cid, None)
                return

            now = datetime.now(timezone.utc)
            renotify_seconds: int = getattr(self.config, "alert_renotify_seconds", 300)
            last_fired = self._oom_last_alerted.get(cid)
            if (
                last_fired is not None
                and renotify_seconds > 0
                and (now - last_fired).total_seconds() < renotify_seconds
            ):
                return

            from .utils.metrics import Alert

            warn_alert = Alert(
                alert_id=str(uuid.uuid4()),
                container_id=cid,
                container_name=metrics.container_name,
                timestamp=now,
                alert_type="warning",
                metric="memory_percent",
                current_value=metrics.memory_percent,
                threshold=95.0,
                message=oom.get("reason", "OOM risk critical"),
            )
            self._oom_last_alerted[cid] = now
            await self._on_alert(warn_alert)
        except Exception as oom_exc:
            logger_module.error(
                f"OOM prediction error for {cid}: {oom_exc}"
            )


    async def _restore_cleared_throttles(self, metrics):
        if not self.throttle_action:
            return
        for cid, resource in list(self.throttle_action.pending):
            if cid != metrics.container_id or self.policy_engine.throttle_breached(metrics, resource):
                continue
            result = await self.throttle_action.restore(cid, resource)
            await self.decisions.cleared(cid, resource, result["success"])
            if result["success"]:
                # A new episode may begin inside the previous action cooldown.
                for key in list(self._action_cooldowns):
                    if key[:2] == (cid, "throttle") and throttle_resource(key[2]) == resource:
                        del self._action_cooldowns[key]
            await self.storage.save_action(Action(
                action_id=str(uuid.uuid4()), container_id=cid, container_name=metrics.container_name,
                timestamp=datetime.now(timezone.utc).replace(tzinfo=None), action_type="restore",
                reason=f"{resource} throttle conditions cleared", details=result,
                success=result["success"], error_message=result.get("error"),
            ))

    async def _handle_alert_action(self, alert) -> None:
        """Handle actions triggered by alerts."""
        # Alert callbacks can yield while a Docker stop event is processed.
        if self.aggregator and self.aggregator.is_container_stopped(alert.container_id):
            return
        if alert.alert_type in ("throttle", "isolate", "restart") and self.config.excludes_name(
            alert.container_name
        ):  # policy_exclude_names
            if alert.container_id not in self._excluded_action_ids:
                self._excluded_action_ids.add(alert.container_id)
                logger_module.warning(f"Refusing {alert.alert_type} for excluded container {alert.container_name}")
            return
        try:
            # ----------------------------------------------------------------
            # Per-(container, alert_type, metric) cooldown — prevent the same
            # action from firing on every policy-check tick once a threshold
            # is continuously exceeded.
            # ----------------------------------------------------------------
            cooldown_key = (alert.container_id, alert.alert_type, alert.metric)
            now = datetime.now(timezone.utc)
            last_fired = self._action_cooldowns.get(cooldown_key)
            if last_fired is not None:
                elapsed = (now - last_fired).total_seconds()
                if elapsed < self._ACTION_COOLDOWN_SECONDS:
                    return  # still within cooldown, skip
            self._action_cooldowns[cooldown_key] = now

            if alert.alert_type in ("throttle", "isolate", "restart", "webhook"):
                await self.decisions.propose(alert)
        except Exception:
            logger_module.exception("Could not persist or process policy decision")

    async def _execute_action(self, alert):
        if self.aggregator and self.aggregator.is_container_stopped(alert.container_id):
            return None
        now = datetime.now(timezone.utc)
        try:
            action: Optional[Action] = None
            result: dict = {"success": False, "error": "no handler matched"}

            if alert.alert_type == "throttle":
                # Apply throttling
                if self.throttle_action and self.config.actions.throttle:
                    result = await self.throttle_action.throttle(
                        alert.container_id,
                        self.config.actions.throttle,
                        metric=alert.metric,
                    )
                    if result.get("already_applied"):
                        return
                    action = Action(
                        action_id=str(alert.alert_id),
                        container_id=alert.container_id,
                        container_name=alert.container_name,
                        timestamp=now.replace(tzinfo=None),
                        action_type="throttle",
                        reason=alert.message,
                        details=result,
                        success=result["success"],
                        error_message=result.get("error"),
                    )

            elif alert.alert_type == "isolate":
                # Apply CPU isolation
                if self.isolate_action and self.config.actions.isolate_cpuset:
                    result = await self.isolate_action.isolate(
                        alert.container_id,
                        self.config.actions.isolate_cpuset,
                    )
                    action = Action(
                        action_id=str(alert.alert_id),
                        container_id=alert.container_id,
                        container_name=alert.container_name,
                        timestamp=now,
                        action_type="isolate",
                        reason=alert.message,
                        details=result,
                        success=result["success"],
                        error_message=result.get("error"),
                    )

            elif alert.alert_type == "restart":
                # Graceful container restart
                if self.heal_action:
                    result = await self.heal_action.graceful_restart(
                        alert.container_id,
                        stop_timeout=self.config.actions.restart_grace_period,
                        reason=alert.message,
                    )
                    action = Action(
                        action_id=str(alert.alert_id),
                        container_id=alert.container_id,
                        container_name=alert.container_name,
                        timestamp=now,
                        action_type="restart",
                        reason=alert.message,
                        details=result,
                        success=result["success"],
                        error_message=result.get("error"),
                    )

            elif alert.alert_type == "webhook":
                # Trigger webhook
                if self.heal_action and self.config.actions.webhook_url:
                    success = await self.heal_action.trigger_webhook(
                        self.config.actions.webhook_url,
                        "resource_alert",
                        alert.to_dict(),
                    )
                    result = {"success": success}
                    action = Action(
                        action_id=str(alert.alert_id),
                        container_id=alert.container_id,
                        container_name=alert.container_name,
                        timestamp=now,
                        action_type="webhook",
                        reason=alert.message,
                        details=result,
                        success=success,
                        error_message=None if success else "webhook dispatch failed",
                    )

            # Persist the action record (success OR failure) so history is
            # always complete and the dashboard can surface failed actions.
            if action is not None and self.storage:
                await self.storage.save_action(action)
                if action.success:
                    self.actions_executed += 1
            return action

        except Exception as e:
            logger_module.error(f"Failed to handle alert action: {e}")

    async def _event_listener_loop(self) -> None:
        """Listen to Docker events."""
        if not self.event_listener:
            return

        logger_module.info("Starting Docker event listener")

        try:
            async for event in self.event_listener.stream_events():
                if not self.running:
                    break

                # Handle specific events
                if event.action == "oom":
                    logger_module.critical(
                        f"OOM event detected "
                        f"[container={event.container_id}, name={event.container_name}]"
                    )

        except Exception as e:
            logger_module.error(f"Event listener error: {e}")

    async def _recommendation_cache_loop(self) -> None:
        """Run the background recommendation/forecast cache worker."""
        if not self.api_server:
            return
        await self.api_server.cache_worker.run()

    async def _container_status_loop(self) -> None:
        """Periodically poll all containers (incl. stopped) to detect lifecycle
        transitions and keep the aggregator's stopped-at registry up-to-date.

        Runs every ``config.container_status_interval`` seconds.  On each tick:

        1. Calls ``collector.get_all_containers()`` to obtain the full list
           including stopped/exited containers.
        2. Checks every retained metrics window against Docker's running set,
           including containers that exited before the first poll.
        3. Calls ``aggregator.mark_container_stopped()`` /
           ``unmark_container_stopped()`` accordingly.
        4. Calls ``aggregator.cleanup_stopped_containers()`` to evict windows
           that have been stopped longer than the configured grace period.
        """
        if not self.collector or not self.aggregator:
            return

        logger_module.info(
            f"Starting container status poll "
            f"(interval: {self.config.container_status_interval}s, "
            f"cleanup after: {self.config.container_status_cleanup_minutes}m)"
        )

        while self.running:
            try:
                await asyncio.sleep(self.config.container_status_interval)

                if not self.running:
                    break

                all_containers = await self.collector.get_all_containers(raise_on_error=True)

                # Build the current running set (12-char IDs).
                current_running: set = {
                    (c.id or "")[:12]
                    for c in all_containers
                    if getattr(c, "status", "") == "running"
                }

                for cid in list(self.aggregator._windows):
                    if cid in current_running:
                        self.aggregator.unmark_container_stopped(cid)
                    else:
                        self._mark_container_stopped(cid)

                # Evict windows for containers stopped longer than the grace period.
                self.aggregator.cleanup_stopped_containers(
                    max_stopped_minutes=self.config.container_status_cleanup_minutes
                )

            except Exception as e:
                logger_module.error(f"Container status poll error: {e}")

    async def _reload_policies(self, candidate: DRIConfig) -> None:
        """Publish only live policy fields, preserving startup overrides."""
        fields = ("global_policy", "container_policies", "alert_renotify_seconds")
        updated = self.config.model_copy(update={k: getattr(candidate, k) for k in fields})
        journal = getattr(self.storage, "append_decision", None)
        if journal:
            await journal(dict(
                action_id=str(uuid.uuid4()), container_id="", container_name="agent",
                action="reload", state="config_reload", actor="file watcher",
                timestamp=datetime.now(timezone.utc).isoformat(), reason="Validated policy update",
                parameters={"policies": [p.name for p in updated.container_policies],
                            "global_rules": len(updated.global_policy.rules)},
            ))
        if self.policy_engine:
            self.policy_engine.update_config(updated)
        self.config = updated

    async def run(self) -> None:
        """Run the DRI agent."""
        self.running = True
        logger_module.info("Starting DRI agent...")

        loop = asyncio.get_running_loop()
        stop_requested = asyncio.Event()

        def signal_handler(sig, frame):
            logger_module.info(f"Received signal {sig}, shutting down...")
            self.running = False
            loop.call_soon_threadsafe(stop_requested.set)

        old_term = signal.signal(signal.SIGTERM, signal_handler)
        old_int = signal.signal(signal.SIGINT, signal_handler)

        try:
            # Concurrently run all agent loops + the HTTP API server
            tasks = [
                self._monitor(),
                self._supervise(self._collect_metrics_loop),
                self._aggregate_metrics_loop(),
                self._policy_check_loop(),
                self._supervise(self._event_listener_loop),
                self._recommendation_cache_loop(),
                self._container_status_loop(),
            ]

            if self.config_path:
                tasks.append(watch_config(self.config_path, self._reload_policies))
            if self.root_cause:
                tasks.append(self.root_cause.run())
            if self.log_collector:
                tasks.append(self.log_collector.run())

            if self.api_server:
                logger_module.info(
                    f"Starting API server on "
                    f"{self.config.api.host}:{self.config.api.port}"
                )
                tasks.append(self.api_server.start())

            if self.storage:
                tasks.append(self._retention_loop())

            services = [asyncio.create_task(task) for task in tasks]
            group = asyncio.gather(*services)
            stop_waiter = asyncio.create_task(stop_requested.wait())
            try:
                await asyncio.wait((group, stop_waiter), return_when=asyncio.FIRST_COMPLETED)
                if group.done():
                    await group
            finally:
                self.running = False
                stop_waiter.cancel()
                for service in services:
                    if not service.done():
                        service.cancel()
                await asyncio.gather(group, stop_waiter, *services, return_exceptions=True)

        except Exception as e:
            logger_module.error(f"Agent error: {e}")
        finally:
            try:
                await self.shutdown()
            finally:
                signal.signal(signal.SIGINT, old_int)
                signal.signal(signal.SIGTERM, old_term)

    async def shutdown(self) -> None:
        """Shutdown the agent gracefully."""
        self.running = False
        logger_module.info("Shutting down DRI agent...")

        try:
            # Docker mutations in executor threads cannot be cancelled safely. Let
            # their owning tasks finish auditing before closing storage and clients.
            await asyncio.gather(*self._policy_tasks.values())
            if self.root_cause:
                await self.root_cause.close()
            if self.collector:
                self.collector.stop()
                await self.collector.disconnect()

            if self.event_listener:
                self.event_listener.stop()

            if self.log_collector:
                self.log_collector.stop()
                await self.log_collector.close()

            if self.storage:
                await self.storage.close()

            if self.webhook_dispatcher:
                await self.webhook_dispatcher.close_session()

            if self.docker_client:
                self.docker_client.close()

            logger_module.info("DRI agent shut down successfully")

        except Exception as e:
            logger_module.error(f"Shutdown error: {e}")


def runtime_config(path, port=None, level=None):
    data = load_config(path).model_dump()
    data["api"]["port"] = port if port is not None else os.getenv("DRI_API_PORT", data["api"]["port"])
    data["log_level"] = level or os.getenv("DRI_LOG_LEVEL", data["log_level"])
    return DRIConfig.model_validate(data)


async def main():
    """Main entry point."""
    import argparse

    parser = argparse.ArgumentParser(description="Docker Resource Intelligence Agent")
    parser.add_argument(
        "--config",
        help="Path to configuration file",
        default=os.getenv("DRI_CONFIG", "config/config.yaml"),
    )
    parser.add_argument(
        "--log-level",
        help="Logging level",
        default=None,
        choices=["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"],
    )
    parser.add_argument(
        "--api-port",
        help="API server port",
        type=int,
        default=None,
    )

    args = parser.parse_args()

    config = runtime_config(args.config, args.api_port, args.log_level)
    setup_logging(
        level=config.log_level,
        json_format=config.log_json,
        log_file=config.log_file,
    )

    # Initialize and run agent
    agent = DRIAgent(config, args.config)
    await agent.initialize()
    await agent.run()


if __name__ == "__main__":
    asyncio.run(main())
