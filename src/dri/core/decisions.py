"""Serialized policy decisions with immutable, database-backed audit events."""

import asyncio
from datetime import datetime, timedelta, timezone

import sqlalchemy as sa

from ..config import throttle_resource


def utcnow():
    return datetime.now(timezone.utc)


def decision_table(metadata):
    return sa.Table(
        "action_decisions", metadata,
        sa.Column("sequence", sa.Integer, primary_key=True),
        sa.Column("action_id", sa.String(36), index=True, nullable=False),
        sa.Column("container_id", sa.String(64), index=True, nullable=False),
        sa.Column("state", sa.String(32), index=True, nullable=False),
        sa.Column("record", sa.Text, nullable=False),
    )


class Decisions:
    def __init__(self, agent):
        self.agent = agent
        self.pending = {}
        self.lock = asyncio.Lock()

    def parameters(self, alert):
        config = self.agent.config.actions
        if alert.alert_type == "throttle":
            values = config.throttle.model_dump(exclude_none=True)
            resource = throttle_resource(alert.metric)
            return {k: v for k, v in values.items() if k.startswith(str(resource))}
        if alert.alert_type == "isolate":
            return {"cpuset": config.isolate_cpuset}
        if alert.alert_type == "restart":
            return {"stop_timeout": config.restart_grace_period}
        return {"event": "resource_alert"}

    async def record(self, alert, state, actor="policy", **extra):
        row = dict(action_id=str(alert.alert_id), container_id=alert.container_id,
                   container_name=alert.container_name, action=alert.alert_type,
                   metric=alert.metric, reason=alert.message, actor=actor,
                   timestamp=utcnow().isoformat(), state=state, **extra)
        await self.agent.storage.append_decision(row)
        return row

    async def propose(self, alert):
        mode = getattr(alert, "mode", None)
        if mode not in ("dry_run", "approval", "enforce"):
            mode = self.agent.config.mode
        parameters = self.parameters(alert)
        if mode == "dry_run":
            await self.record(alert, "dry_run", parameters=parameters)
            return
        if mode == "approval":
            expires = utcnow() + timedelta(seconds=self.agent.config.approval_seconds)
            async with self.lock:
                await self.record(alert, "pending", parameters=parameters,
                                  expires_at=expires.isoformat())
                self.pending[str(alert.alert_id)] = (alert, expires, parameters)
            return
        await self.execute(alert, "policy")

    async def execute(self, alert, actor):
        await self.record(alert, "executing", actor, parameters=self.parameters(alert))
        action = await self.agent._execute_action(alert)
        success = action is not None and action.success
        await self.record(alert, "executed" if success else "failed", actor)
        return success

    async def expire(self):
        async with self.lock:
            for key, (alert, expires, _) in list(self.pending.items()):
                if expires <= utcnow():
                    await self.record(alert, "expired", "timer")
                    del self.pending[key]

    async def decide(self, key, approve, actor):
        await self.expire()
        async with self.lock:
            if key not in self.pending:
                raise ValueError("Action is no longer pending")
            alert, expires, parameters = self.pending[key]
            if not approve:
                await self.record(alert, "rejected", actor)
                del self.pending[key]
                return
            agent = self.agent
            cid = alert.container_id
            metrics = await agent.aggregator.aggregate(cid)
            container = await asyncio.to_thread(agent.docker_client.containers.get, cid)
            valid = (
                metrics and container.status == "running"
                and not agent.aggregator.is_container_stopped(cid)
                and not agent.config.excludes_name(metrics.container_name)
                and parameters == self.parameters(alert)
                and utcnow() < expires
                and any(
                    policy.name == alert.policy_name
                    and (policy.mode or agent.config.mode) == "approval"
                    and rule.model_dump() == alert.rule
                    and agent.policy_engine._evaluate_metric(rule, metrics)
                    for policy in agent.policy_engine._applicable_policies(metrics)
                    for rule in policy.rules
                )
            )
            if not valid:
                await self.record(alert, "invalidated", actor)
                del self.pending[key]
                raise ValueError("Container, policy or breach changed")
            await self.record(alert, "approved", actor)
            del self.pending[key]
            if not await self.execute(alert, actor):
                raise ValueError("Action failed, check action history")
