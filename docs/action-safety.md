# Policy decisions

The default top-level `mode: dry_run` records parameters in Actions History
without dispatching a Docker change or policy webhook. Each policy may specify
its own mode. Use `approval` to require a decision or explicitly select
`enforce` to run automatically. Warning and critical alerts still work in all modes.

The default approval window is 300 seconds (`approval_seconds`). The agent
rechecks the running container, current policy, parameters and breach before
dispatch. Pending approvals belong to one process and cannot execute after
restart. Use an authenticated API and restrict proxy access to trusted
operators. GET /api/v1/actions/audit returns the JSON journal, newest first,
with optional container_id, state, limit and offset filters.

The default `observation_seconds` window is 300 seconds. An OOM, unhealthy
transition or three starts during that window triggers a restore of active
throttle or CPU isolation settings. A rollback blocks repeat enforcement for
the same container, action and metric across restarts. Ordinary recovery
of a cleared throttle does not block future episodes. Docker settings that
changed independently are left untouched. Inspect failed restores before
making further changes. Restart and webhook actions cannot be undone.

The decision journal is append-only through the application. Keep it in the
database backup. It can grow beyond the ordinary metrics retention period.
