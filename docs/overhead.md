# Agent overhead with idle Docker containers

[GitHub Actions run 50335902574](https://github.com/Suganth46/docker-resouce-intelligence/actions/runs/50335902574)
measured the agent on an Ubuntu 24.04 hosted runner with Python 3.12, using
the benchmark branch at 53a67df. These are single-run observations for the
stats worker and history-read fixes. They do not represent a production fleet
or a build with all outstanding pull requests combined.

| Containers | CPU (% of one core) | Peak sampled RSS (MiB) | SQLite file growth (KiB) | Median metrics latency (ms) | Requests | Seconds |
|---:|---:|---:|---:|---:|---:|---:|
| 10 | 5.3 | 111.51 | 414.41 | 66.08 | 15 | 46.0 |
| 50 | 18.0 | 114.43 | 836.88 | 271.39 | 14 | 45.8 |
| 200 | 51.8 | 127.65 | 0.00 | 998.79 | 12 | 48.6 |

The workload uses isolated Alpine sleep containers, no log collection,
no policy rules, and five seconds between collection cycles. Each pass
warms up until at least one sample per container on average has been stored,
then measures for at least 45 seconds. RSS is sampled after each response.
Growth is the change in combined SQLite database, WAL and shared-memory file
sizes. A zero delta means unchanged allocated file size. SQLite can reuse
allocated space, so this measurement cannot establish a row ingestion rate.

## Reproduce

Use an empty disposable Docker daemon on a Linux host with port 18080 free.
Run from the project root with a fresh Python 3.12 virtual environment.

```sh
python -m pip install . psutil
python benchmarks/overhead.py
```

The script writes overhead.json and cleans up only containers with the run's
unique label. The Agent overhead workflow also uploads that file. Compare
runs on equivalent machines and keep the commit and collection settings
with the results.
