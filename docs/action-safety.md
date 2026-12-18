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
