"""Policy engine for evaluating resource thresholds and triggering actions."""

import asyncio
import uuid
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Callable, Any

from ..config import DRIConfig, POLICY_METRICS, ThresholdRule, throttle_resource
from ..utils.logger import get_logger
from ..utils.metrics import AggregatedMetrics, Alert

logger = get_logger("engine")

RuleKey = tuple[str, tuple[tuple[str, str], ...], str, str, float, int, str]

def _metric_unit(metric: str) -> str:
    if "growth_rate" in metric:
        return "%/min"
    return "" if metric.startswith("log_") else "%"


def _resolve_metric_value(metric_name: str, metrics: AggregatedMetrics) -> float:
    return getattr(metrics, POLICY_METRICS[metric_name])


class PolicyEngine:
    """Evaluate policies and generate alerts."""

    def __init__(self, config: DRIConfig):
        """
        Initialize policy engine.

        Args:
            config: DRI configuration with policies
        """
        self._excluded_ids = set()
        self.config = config
        # Track each rule episode and its notification cooldown within the container.
        self._violation_tracker: Dict[str, Dict[RuleKey, datetime]] = defaultdict(dict)
        self._last_alerted: Dict[str, Dict[RuleKey, datetime]] = defaultdict(dict)
        self._alert_callbacks: List[Callable] = []

    def clear_violations(self, container_id: str) -> None:
        """End this container's rule episodes and notification cooldowns."""
        self._violation_tracker.pop(container_id, None)
        self._last_alerted.pop(container_id, None)

    def register_alert_callback(self, callback: Callable) -> None:
        """Register callback for generated alerts."""
        self._alert_callbacks.append(callback)

    async def _trigger_alert(self, alert: Alert) -> None:
        """Trigger alert callbacks."""
        for callback in self._alert_callbacks:
            try:
                if asyncio.iscoroutinefunction(callback):
                    await callback(alert)
                else:
                    callback(alert)
            except Exception as e:
                logger.error(f"Alert callback failed: {e}")

    def _evaluate_metric(
        self,
        rule: ThresholdRule,
        metrics: AggregatedMetrics,
    ) -> bool:
        """
        Evaluate a single metric against a rule.

        Args:
            rule: Threshold rule to evaluate
            metrics: Container metrics

        Returns:
            True if threshold breached
        """
        current_value = _resolve_metric_value(rule.metric, metrics)

        if rule.operator == ">":
            return current_value > rule.value
        elif rule.operator == "<":
            return current_value < rule.value
        elif rule.operator == ">=":
            return current_value >= rule.value
        elif rule.operator == "<=":
            return current_value <= rule.value
        elif rule.operator == "==":
            return current_value == rule.value

        return False

    def _applicable_policies(self, metrics):
        global_policy = self.config.global_policy
        return [
            policy for policy in (global_policy, *self.config.container_policies)
            if policy.enabled and (policy is global_policy or policy.selector)
            and policy.matches(metrics.container_id, metrics.image)
        ]

    def throttle_breached(self, metrics, resource):
        """Keep a resource throttled until all matching throttle conditions clear."""
        return not self.config.excludes_name(metrics.container_name) and any(
            rule.action == "throttle" and throttle_resource(rule.metric) == resource
            and self._evaluate_metric(rule, metrics)
            for policy in self._applicable_policies(metrics) for rule in policy.rules
        )

    async def evaluate(
        self,
        metrics: AggregatedMetrics,
    ) -> Optional[List[Alert]]:
        """
        Evaluate policies against metrics.

        Args:
            metrics: Container metrics to evaluate

        Yields:
            Alert if threshold breached
        """
        if metrics.container_status != "running":
            self.clear_violations(metrics.container_id)
            return None

        if self.config.excludes_name(metrics.container_name):  # policy_exclude_names
            if metrics.container_id not in self._excluded_ids:
                self._excluded_ids.add(metrics.container_id)
                logger.debug(f"Skipping policies for excluded container {metrics.container_name}")
            return None

        alerts = []
        now = datetime.now(timezone.utc)
        renotify_seconds: int = getattr(self.config, "alert_renotify_seconds", 300)

        for policy in self._applicable_policies(metrics):
            selector = tuple(sorted(policy.selector.items()))
            for rule in policy.rules:
                violation_key = (policy.name, selector, rule.metric, rule.operator,
                                 rule.value, rule.duration_seconds, rule.action)

                # Check if metric breaches threshold
                if self._evaluate_metric(rule, metrics):
                    cid = metrics.container_id

                    # --- Duration tracking ---
                    if violation_key not in self._violation_tracker[cid]:
                        # P0-4 fix: record start time on first breach
                        self._violation_tracker[cid][violation_key] = now

                    violation_start = self._violation_tracker[cid][violation_key]
                    violation_duration = (now - violation_start).total_seconds()

                    # P0-4 fix: duration_seconds==0 fires on first call (violation_duration==0 >= 0)
                    if violation_duration >= rule.duration_seconds:
                        # --- Re-notify suppression ---
                        last_fired = self._last_alerted[cid].get(violation_key)
                        if last_fired is not None and renotify_seconds > 0:
                            elapsed_since_fire = (now - last_fired).total_seconds()
                            if elapsed_since_fire < renotify_seconds:
                                continue  # still in cooldown — suppress

                        alert = Alert(
                            alert_id=str(uuid.uuid4()),
                            container_id=metrics.container_id,
                            container_name=metrics.container_name,
                            timestamp=now,
                            alert_type=rule.action,
                            metric=rule.metric,
                            current_value=self._get_metric_value(rule.metric, metrics),
                            threshold=rule.value,
                            mode=policy.mode or self.config.mode,
                            policy_name=policy.name,
                            rule=rule.model_dump(),
                            message=f"{rule.metric} {rule.operator} {rule.value}{_metric_unit(rule.metric)} for {violation_duration:.0f}s",
                        )
                        alerts.append(alert)
                        self._last_alerted[cid][violation_key] = now
                        await self._trigger_alert(alert)
                else:
                    # Breach cleared — reset BOTH trackers so the next episode fires immediately
                    cid = metrics.container_id
                    self._violation_tracker[cid].pop(violation_key, None)
                    self._last_alerted[cid].pop(violation_key, None)

        return alerts if alerts else None

    def _get_metric_value(self, metric: str, metrics: AggregatedMetrics) -> float:
        """Get metric value by name."""
        return _resolve_metric_value(metric, metrics)

    def update_config(self, config: DRIConfig) -> None:
        """Hot-reload policy configuration."""
        self.config = config
        logger.info("Policy configuration reloaded")
