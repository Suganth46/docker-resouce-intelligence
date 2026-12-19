# Fleet protocol v1

A central server receives outbound HTTPS requests from collection-only agents.
The host ID is a stable lowercase DNS label assigned during enrollment. Never
reuse it for another machine. Container identity is the pair (host ID, short
Docker ID), never the display name. Keep each host in its own database.
Commands require the full Docker ID and may target only the authenticated host.

## Exchange

POST /fleet/v1/sync with a bearer credential and a JSON Batch from
`dri.fleet.protocol`. Each batch contains version 1, host_id and at most 100
records. Each record carries a stable UUID, kind, container_id, container_name,
an ISO 8601 timestamp with offset and kind-specific fields. Metrics contain
the ContainerMetrics counters, events contain action and attributes, logs
contain a masked message and level, and results contain a command ID and outcome.
Every empty batch is a heartbeat. Mark a host offline after 30 seconds without
an accepted exchange. The server returns a Receipt with accepted record UUIDs
and approved commands. Delete only acknowledged records from the local spool.

## Failure, trust and upgrade behavior

* Agents verify the server certificate and hostname. No HTTP or redirects.
  Store a distinct random bearer token per host. The server holds SHA-256
  digests. Overlap old and new digests for rotation, then remove the old one.
  Reject unknown, mismatched and revoked hosts before writing.
* Buffer locally in a bounded SQLite FIFO. Drop oldest telemetry when full.
  Retry failed exchanges with backoff. The server commits the receipt ID
  and observation together, so replay after a lost response is idempotent.
* Operators approve a short-lived restart for an exact container. The host
  persists a claim before acting and reports the outcome. A crash in the gap
  must leave an uncertain result for manual inspection, never a second restart.
  Reject expired, cross-host or unsupported commands.
* Reject unsupported versions and unknown fields. Upgrade the central server
  first and keep the previous endpoint until hosts drain old queues. Keep the
  original agent and spool available for rollback. Clock skew can prematurely
  expire commands, so synchronize all hosts before enrollment.

## Run a receiver and host collector

Use a dedicated single-worker receiver. Generate separate random credentials
with at least 32 bytes of entropy for each host and for the approving operator.
Keep the host token in a mode 0600 file and set DRI_FLEET_REGISTRY on the server
to the path to a private JSON object mapping host IDs to lists of lowercase
SHA-256 hex digests of the tokens without trailing newlines. Set
DRI_OPERATOR_SHA256 to the distinct operator digest. Set DRI_FLEET_DATA to
a private persistent directory. The registry is re-read on each request.
Remove a digest to revoke it. Rotate with an atomic file replacement.

```sh
uvicorn dri.fleet.central:create_app --factory --host 0.0.0.0 --port 8443 \
  --ssl-keyfile server.key --ssl-certfile server.crt --no-proxy-headers
```

On the Docker host, run the following with a writable spool on persistent
private storage. Omit --ca for a public trust root.

```sh
python -m dri.fleet.agent --host worker-1 --server https://central.example:8443 \
  --token-file /run/secrets/agent --ca /etc/dri/ca.crt --spool /var/lib/dri/outbox.db
```

POST an authenticated Command to /fleet/v1/approved-restarts with the operator
bearer token to approve a restart. Use a fresh UUID and an expiry at most five
minutes ahead. Only running containers labelled `dri.remote-restart=true`
are eligible. The agent refuses other action kinds. Back up the receiver
databases, including receipt IDs, and preserve command claims on the agent.
The outbox holds the latest 10,000 observations. Command claims and central
receipts are retained for replay protection. Monitor disk use.

## Read-only fleet dashboard

Build the dashboard with VITE_FLEET=true. Use a same-origin HTTPS reverse
proxy that sends /api/ to the central HTTPS listener with certificate and
hostname verification. Set VITE_API_BASE to that origin. Keep the host sync
endpoint separate from browser access. Use the team accounts configuration
from docs/team-access.md or set DRI_FLEET_VIEW_SHA256 to a distinct viewer
key digest and have the authenticated reverse proxy inject X-Api-Key. Do not
embed a secret in the browser build.

Select the host in the sidebar. The selection is scoped to one browser tab
and a switch reloads all views to clear previously displayed data. Every data
request requires the host query parameter. Host list and session requests are
global. The receiver is read-only for dashboard clients, including operators.
Use the approved-restart API with its separate operator credential for changes.
Hosts have independent SQLite storage and aggregation windows. A receiver
restart marks all hosts offline until they check in again.
