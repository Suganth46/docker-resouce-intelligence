"""Measure an actual DRI process against disposable, network-isolated containers."""

from concurrent.futures import ThreadPoolExecutor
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
import psutil


def measure(client, size, root):
    run = str(uuid.uuid4())
    label = "dri.benchmark"
    directory = root / str(size)
    directory.mkdir()
    database = directory / "metrics.db"
    config = directory / "config.yaml"
    config.write_text(json.dumps({
        "api": {"host": "127.0.0.1", "port": 18080},
        "logs": {"enabled": False},
        "storage": {"sqlite_path": str(database)},
        "collector_interval": 5,
        "global_policy": {"name": "observe", "rules": []},
    }))

    def launch(index):
        client.containers.run("alpine:3.22", ["sleep", "1200"], detach=True,
                              labels={label: run}, network_disabled=True,
                              cap_drop=["ALL"], read_only=True, pids_limit=4)

    def usage():
        return sum(p.stat().st_size for p in directory.glob("metrics.db*"))

    def request(path):
        with urlopen("http://127.0.0.1:18080/api/v1/" + path, timeout=60) as response:
            return json.load(response)

    agent = None
    try:
        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(launch, range(size)))
        with (directory / "agent.log").open("w") as log:
            agent = subprocess.Popen(
                [sys.executable, "-m", "dri.main", "--config", str(config), "--api-port", "18080"],
                stdout=log, stderr=log,
            )
            process = psutil.Process(agent.pid)
            deadline = time.monotonic() + 240
            while time.monotonic() < deadline:
                if agent.poll() is not None:
                    raise RuntimeError("Agent stopped during warmup")
                try:
                    if request("health")["metrics_processed"] >= size:
                        break
                except OSError:
                    pass
                time.sleep(2)
            else:
                raise RuntimeError("Collection did not complete")
            baseline = usage()
            process.cpu_percent()
            start = time.monotonic()
            latencies, rss = [], []
            while time.monotonic() - start < 45:
                tick = time.monotonic()
                count = request("metrics")["total_count"]
                if count < size:
                    raise RuntimeError(f"Expected {size} containers, got {count}")
                latencies.append((time.monotonic() - tick) * 1000)
                rss.append(process.memory_info().rss)
                time.sleep(3)
            result = dict(containers=size, cpu_percent=process.cpu_percent(),
                          peak_rss_mib=round(max(rss) / 2**20, 2),
                          growth_kib=round((usage() - baseline) / 1024, 2),
                          median_ms=round(statistics.median(latencies), 2),
                          elapsed=round(time.monotonic() - start, 1), requests=len(latencies))
            print("DRI_RESULT", json.dumps(result), flush=True)
            return result
    finally:
        if agent and agent.poll() is None:
            agent.terminate()
            try:
                agent.wait(10)
            except subprocess.TimeoutExpired:
                agent.kill()
                agent.wait()
        owned = client.containers.list(all=True, filters={"label": f"{label}={run}"})
        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(lambda container: container.remove(force=True), owned))


if __name__ == "__main__":
    client = docker.from_env()
    if client.containers.list():
        sys.exit("Use a dedicated Docker daemon with no running containers")
    client.images.pull("alpine:3.22")
    with tempfile.TemporaryDirectory() as root:
        results = [measure(client, n, Path(root)) for n in (10, 50, 200)]
    Path("overhead.json").write_text(json.dumps(results, indent=2))
