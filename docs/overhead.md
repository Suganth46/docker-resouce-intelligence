# Agent overhead with idle and loaded Docker containers

## Same-host idle vs loaded comparison

Measured on Windows 11 with Docker Desktop 29.2.1 (WSL2, 8 CPUs, 7.6 GiB RAM)
and Python 3.12.3, from commit `cd7b708` with the single-thread session fix in
`src/dri/core/storage.py` (which prevented a SQLAlchemy `QueuePool` deadlock
when 50+ containers raised alerts concurrently). These are single-run
observations from the same machine so idle and loaded figures are directly
comparable.

The `idle` passes completed in one `python benchmarks/overhead.py` run
alongside `loaded` 10 and 50; `loaded` 200 was re-run immediately afterward
because Docker Desktop returned a transient `cannot start a stopped process`
error while launching one container during the initial batch.

| Mode | Containers | CPU (% of one core) | Peak sampled RSS (MiB) | SQLite file growth (KiB) | Median metrics latency (ms) | Requests | Seconds |
|---|---:|---:|---:|---:|---:|---:|---:|
| idle | 10 | 1.7 | 102.84 | 414.41 | 16.0 | 15 | 45.3 |
| idle | 50 | 5.4 | 106.01 | 836.88 | 47.0 | 15 | 45.8 |
| idle | 200 | 13.6 | 116.19 | 0.00 | 156.0 | 15 | 47.6 |
| loaded | 10 | 2.4 | 105.09 | 1166.80 | 16.0 | 15 | 45.4 |
| loaded | 50 | 10.4 | 117.04 | 3786.77 | 78.0 | 15 | 46.0 |
| loaded | 200 | 43.1 | 184.77 | 2552.85 | 422.0 | 13 | 45.4 |

Loaded activity recorded during each measurement window (delta after warmup):

| Containers | Policy rules | `max_followed_containers` | Logs following | Lines ingested | Lines dropped | Alerts generated |
|---:|---:|---:|---:|---:|---:|---:|
| 10 | 5 | 50 | 10 | 450 | 0 | 5 |
| 50 | 5 | 50 | 50 | 2302 | 0 | 50 |
| 200 | 5 | 200 | 200 | 9107 | 0 | 200 |

### Workload details

- **idle**: isolated `alpine:3.22` sleep containers, log collection disabled,
  no policy rules, and five seconds between collection cycles.
- **loaded**: isolated `alpine:3.22` containers emitting 1 line/s each (90%
  `INFO`, 10% `ERROR`) via the `json-file` driver (bounded to `max-size: 1m`,
  `max-file: 1`), log collection enabled (LLM disabled), and the four shipped
  rules from `config/config.yaml` plus `log_errors_1m > 2` (`duration_seconds: 0`,
  `action: warning`).
- For 200 loaded containers, `logs.max_followed_containers` is raised from the
  shipped default of `50` to `200` so all 200 containers are actually followed.
- Each pass warms up until at least one metric sample per container on average
  has been stored (and, in `loaded` mode, every followed container is active
  with at least one ingested line per container on average), then measures for
  at least 45 seconds.
- RSS is sampled after each `/api/v1/metrics` response. Growth is the change
  in combined SQLite database, WAL, and shared-memory file sizes. A smaller or
  zero delta at higher container counts means SQLite reused space already
  allocated during warmup, so it does not reflect row ingestion rate.

## Previous CI reference (idle only, Ubuntu 24.04)

[GitHub Actions run 50335902574](https://github.com/Suganth46/docker-resouce-intelligence/actions/runs/50335902574)
measured idle containers on an Ubuntu 24.04 hosted runner with Python 3.12,
using the benchmark branch at `53a67df`.

| Containers | CPU (% of one core) | Peak sampled RSS (MiB) | SQLite file growth (KiB) | Median metrics latency (ms) | Requests | Seconds |
|---:|---:|---:|---:|---:|---:|---:|
| 10 | 5.3 | 111.51 | 414.41 | 66.08 | 15 | 46.0 |
| 50 | 18.0 | 114.43 | 836.88 | 271.39 | 14 | 45.8 |
| 200 | 51.8 | 127.65 | 0.00 | 998.79 | 12 | 48.6 |

## Reproduce

Use an empty disposable Docker daemon on a Linux host with port 18080 free.
Run from the project root with a fresh Python 3.12 virtual environment.

```sh
python -m pip install . psutil
python benchmarks/overhead.py
```

By default, the script runs both `idle` and `loaded` modes at 10, 50, and 200
containers, writes `overhead.json`, and cleans up only containers with each
run's unique label. Pass `--mode idle`, `--mode loaded`, `--sizes ...`,
`--duration ...`, or `--max-followed-containers ...` to customize a run. The
Agent overhead workflow also uploads `overhead.json`. Compare runs on
equivalent machines and keep the commit and collection settings with the
results.
