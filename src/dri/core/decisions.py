"""Serialized policy decisions with immutable, database-backed audit events."""

import asyncio
from types import SimpleNamespace
from uuid import uuid4

from ..utils.metrics import Action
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
        self.active = {}
        self.blocked = set()
        self.restarts = {}
        self.restore_lock = asyncio.Lock()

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
        if (alert.container_id, alert.alert_type, alert.metric) in self.blocked:
            await self.record(alert, "blocked")
            return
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
            await self.agent.notifications.send(self.agent.webhook_dispatcher, alert, "pending")
            return
        await self.execute(alert, "policy")

    async def execute(self, alert, actor):
        await self.record(alert, "executing", actor, parameters=self.parameters(alert))
        action = await self.agent._execute_action(alert)
        success = action is not None and action.success
        details = {}
        if success and action.action_type in ("throttle", "isolate") and action.details.get("previous"):
            details = dict(previous=action.details["previous"], parameters=action.details["parameters"],
                           observe_until=(utcnow() + timedelta(
                               seconds=self.agent.config.observation_seconds)).isoformat())
        row = await self.record(alert, "executed" if success else "failed", actor, **details)
        if details:
            self.track(row)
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
                and (cid, alert.alert_type, alert.metric) not in self.blocked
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

    def track(self, row):
        for key, old in list(self.active.items()):
            if (old["container_id"] == row["container_id"]
                    and set(old["parameters"]).intersection(row["parameters"])):
                del self.active[key]
        self.active[row["action_id"]] = row

    async def recover(self):
        """Recover resource changes and expire approvals from prior processes."""
        offset = 0
        latest = {}
        while True:
            page = await self.agent.storage.audit(limit=500, offset=offset)
            for row in page:
                latest.setdefault(row["action_id"], row)
            if len(page) < 500:
                break
            offset += len(page)
        for row in reversed(list(latest.values())):
            if row["state"] == "pending":
                await self.agent.storage.append_decision(
                    dict(row, state="expired", actor="startup", timestamp=utcnow().isoformat())
                )
            elif row["state"] == "executed" and row.get("previous"):
                self.track(row)
            elif row["state"] == "rolled_back":
                self.blocked.add((row["container_id"], row["action"], row["metric"]))

    async def cleared(self, cid, resource, success):
        for key, row in list(self.active.items()):
            if (row["container_id"] == cid and row["action"] == "throttle"
                    and throttle_resource(row["metric"]) == resource):
                await self.agent.storage.append_decision(dict(
                    row, state="restored" if success else "restore_failed", actor="policy",
                    timestamp=utcnow().isoformat(), reason="Breach cleared",
                ))
                if success:
                    del self.active[key]

    async def observe(self, event):
        reason = event.action
        if reason == "health_status":
            if event.attributes.get("health_status") != "unhealthy":
                return
            reason = "unhealthy"
        elif reason not in ("oom", "start"):
            return
        for key, row in list(self.active.items()):
            if row["container_id"] != event.container_id:
                continue
            if utcnow() > datetime.fromisoformat(row["observe_until"]):
                continue
            if reason == "start":
                self.restarts[key] = self.restarts.get(key, 0) + 1
                if self.restarts[key] < 3:
                    continue
            await self.rollback(key, "monitor", reason)

    async def rollback(self, key, actor, reason="manual"):
        async with self.restore_lock:
            row = self.active.get(key)
            if not row:
                raise ValueError("No active resource change for this action")
            agent = self.agent
            cid = row["container_id"]
            alert = SimpleNamespace(alert_id=key, alert_type=row["action"], metric=row["metric"],
                                    container_id=cid, container_name=row["container_name"], message=reason)
            await self.record(alert, "rolling_back", actor)
            try:
                if row["action"] == "throttle":
                    resource = throttle_resource(row["metric"])
                    pending = agent.throttle_action.pending.get((cid, resource))
                    if not pending or pending["previous"] != row["previous"] or pending["parameters"] != row["parameters"]:
                        raise ValueError("Throttle was restored or superseded")
                    result = await agent.throttle_action.restore(cid, resource)
                    if not result.get("success") or set(result["restored"]) != set(row["previous"]):
                        raise ValueError("Docker could not restore every setting or settings changed")
                else:
                    def reset():
                        container = agent.docker_client.containers.get(cid)
                        if container.attrs["HostConfig"]["CpusetCpus"] != row["parameters"]["cpuset_cpus"]:
                            raise ValueError("CPU set was changed independently")
                        container.update(**row["previous"])
                        container.reload()
                        if container.attrs["HostConfig"]["CpusetCpus"] != row["previous"]["cpuset_cpus"]:
                            raise ValueError("Docker did not restore the CPU set")
                    await asyncio.to_thread(reset)
            except Exception as exc:
                await self.record(alert, "rollback_failed", actor, previous=row["previous"])
                raise ValueError("Rollback failed or the current settings changed") from exc
            del self.active[key]
            self.blocked.add((cid, row["action"], row["metric"]))
            await self.record(alert, "rolled_back", actor, previous=row["previous"])
            await agent.storage.save_action(Action(
                str(uuid4()), cid, row["container_name"], utcnow(), "rollback", reason,
                {"action_id": key, "restored": row["previous"]}, True,
            ))
