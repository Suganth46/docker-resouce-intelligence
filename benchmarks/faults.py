"""Run bounded Docker fault scenarios on an empty disposable daemon."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time
from urllib.request import urlopen
import uuid

import docker

IMAGE = "python:3.12-alpine"
SCENARIOS = {
    "healthy": "time.sleep(35)",
    "memory": "a=[]\nfor _ in range(30): a.append(bytearray(1024**2)); time.sleep(.5)\ntime.sleep(15)",
    "cpu": "end=time.monotonic()+20\nwhile time.monotonic()<end: pass",
    "crash": "time.sleep(3); sys.exit(1)",
    "oom": "time.sleep(4); a=bytearray(96*1024**2); a[::4096]=bytes([1])*(len(a)//4096)",
    "errors": "for _ in range(120): print('ERROR request failed', flush=True); time.sleep(.1)\ntime.sleep(15)",
}
EXPECTED = {"cpu": {"cpu"}, "memory": {"memory"}, "errors": {"log_errors_1m"},
            "oom": {"memory", "oom"}, "crash": {"restart_count"}}
CONFIG = {
    "collector_interval": 1, "aggregator_interval": 2, "policy_check_interval": 2,
    "logs": {"enabled": True}, "api": {"host": "127.0.0.1", "port": 18081},
    "global_policy": {"name": "benchmark", "rules": [
        dict(metric=m, operator=">", value=v, duration_seconds=0, action="warning")
        for m, v in [("cpu", 25), ("memory", 55), ("log_errors_1m", 10)]
    ]},
}


def utc():
    return datetime.now(timezone.utc)


def score(runs):
    true = false = missed = 0
    delays = []
    for run in runs:
        expected = EXPECTED.get(run["scenario"], set())
        matches = [x["seconds"] for x in run["alerts"] if x["metric"] in expected]
        if matches:
            true += 1
            delays.append(min(matches))
        elif expected:
            missed += 1
        false += sum(x["metric"] not in expected for x in run["alerts"])
    return dict(detected=true, false_alarms=false, missed=missed,
                precision=true / (true + false) if true + false else None,
                recall=true / (true + missed) if true + missed else None,
                median_detection_seconds=statistics.median(delays) if delays else None)


def api(path):
    with urlopen("http://127.0.0.1:18081/api/v1/" + path, timeout=10) as response:
        return json.load(response)


def run(client, scenario):
    run_id = str(uuid.uuid4())
    container = client.containers.create(
        IMAGE, ["python", "-c", "import time,sys\n" + SCENARIOS[scenario]],
        labels={"dri.scenario": scenario, "dri.run": run_id}, network_disabled=True,
        cap_drop=["ALL"], read_only=True, pids_limit=8, nano_cpus=500000000,
        mem_limit="48m", memswap_limit="48m",
        restart_policy={"Name": "on-failure", "MaximumRetryCount": 4} if scenario == "crash" else {},
    )
    try:
        start = utc()
        container.start()
        time.sleep(25)
        end = utc()
        container.reload()
        if scenario == "oom" and not container.attrs["State"]["OOMKilled"]:
            raise RuntimeError(f"Expected OOMKilled, observed {container.attrs['State']}")
        if scenario == "crash" and container.attrs["RestartCount"] < 2:
            raise RuntimeError("Crash loop did not restart")
        alerts = []
        for row in api("alerts?limit=1000")["alerts"]:
            if row["container_id"] != container.id[:12]:
                continue
            stamp = datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            if start <= stamp <= end:
                alerts.append(dict(metric=row["metric"], seconds=(stamp - start).total_seconds()))
        return dict(scenario=scenario, run_id=run_id, container=container.id,
                    start=start.isoformat(), end=end.isoformat(), alerts=alerts)
    finally:
        container.remove(force=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("scenario", choices=["all", *SCENARIOS])
    args = parser.parse_args()
    client = docker.from_env()
    if client.containers.list() or not client.info().get("MemoryLimit"):
        sys.exit("Use an empty disposable Docker daemon with memory limits enabled")
    image = client.images.pull(IMAGE)
    with tempfile.TemporaryDirectory() as tmp:
        config = Path(tmp) / "config.yaml"
        config.write_text(json.dumps(dict(CONFIG, storage={"sqlite_path": str(Path(tmp) / "dri.db")})))
        agent = subprocess.Popen([sys.executable, "-m", "dri.main", "--config", str(config),
                                  "--api-port", "18081"], stdout=sys.stderr)
        try:
            for _ in range(30):
                if agent.poll() is not None:
                    raise RuntimeError("Agent failed to start")
                try:
                    version = api("health")["version"]
                    break
                except OSError:
                    time.sleep(1)
            else:
                raise RuntimeError("Agent did not become ready")
            runs = [run(client, name) for name in (SCENARIOS if args.scenario == "all" else [args.scenario])]
            report = dict(version=version, commit=subprocess.check_output(
                ["git", "rev-parse", "HEAD"], text=True).strip(), config=CONFIG,
                image=image.id, runs=runs, summary=score(runs))
            print(json.dumps(report, indent=2))
        finally:
            agent.terminate()
            try:
                agent.wait(10)
            except subprocess.TimeoutExpired:
                agent.kill()
                agent.wait()


if __name__ == "__main__":
    main()
