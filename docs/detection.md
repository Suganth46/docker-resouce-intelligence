# Reproduce a detection report

Install the project and run `python benchmarks/faults.py all > detection.json` on
a disposable Docker daemon with cgroup memory enforcement. The harness requires
an empty daemon, a free loopback port 18081 and access to pull python:3.12-alpine.
Replace all with healthy, memory, cpu, crash, oom or errors to run one scenario.
Only the test containers are restarted or removed. The temporary agent uses
warning rules and a private SQLite file.

The observation window is 25 seconds from startup. Each matching alert metric
counts once per fault, with delay measured to the first matching alert. Other
alerts count as false alarms. Recall is detected scenarios divided by all fault
scenarios. Precision is detections divided by detections plus false alarms.
Undefined ratios are null. The benchmark verifies that the crash loop and OOM
actually occurred. An event without a matching alert counts as a miss. Defaults
have no restart-count rule, so a missed crash loop is a meaningful result.
