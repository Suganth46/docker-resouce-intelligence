"""Measure an actual DRI process against disposable, network-isolated containers."""

import argparse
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
import yaml

CONFIG_PATH = Path(__file__).resolve().parents[1] / "config" / "config.yaml"
IMAGE = "alpine:3.22"
LOG_SCRIPT = (
    "i=0; while [ $i -lt 1200 ]; do "
    "if [ $((i % 10)) -eq 0 ]; then "
    'echo "ERROR request failed code=500 iter=$i"; '
    "else "
    'echo "INFO handled request iter=$i"; '
    "fi; "
    "i=$((i + 1)); sleep 1; done"
)
LOG_POLICY_RULE = {
    "metric": "log_errors_1m",
    "operator": ">",
    "value": 2,
    "duration_seconds": 0,
    "action": "warning",
}
DEFAULT_PORT = 18080


def load_policy_rules():
    """Load shipped global policy rules and add a log-error rule."""
    data = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8")) or {}
    rules = list(data.get("global_policy", {}).get("rules", []))
    rules.append(dict(LOG_POLICY_RULE))
    return rules


def build_config(mode, size, database, max_followed=None, port=DEFAULT_PORT):
    """Build an agent config dictionary for the requested benchmark mode."""
    if mode == "idle":
        return {
            "api": {"host": "127.0.0.1", "port": port},
            "logs": {"enabled": False},
            "storage": {"sqlite_path": str(database)},
            "collector_interval": 5,
            "global_policy": {"name": "observe", "rules": []},
        }
    followed = max(50, size) if max_followed is None else max_followed
    return {
        "api": {"host": "127.0.0.1", "port": port},
        "logs": {
            "enabled": True,
            "llm": {"enabled": False},
            "max_followed_containers": followed,
        },
        "storage": {"sqlite_path": str(database)},
        "collector_interval": 5,
        "global_policy": {"name": "loaded", "rules": load_policy_rules()},
    }


def _agent_process(parent):
    """Return the live Python agent process, skipping Windows venv launcher stubs."""
    children = []
    for child in parent.children(recursive=True):
        try:
            if child.is_running():
                children.append(child)
        except psutil.NoSuchProcess:
            continue
    return max(children, key=lambda p: p.memory_info().rss) if children else parent


def _stop_agent(agent):
    if not agent or agent.poll() is not None:
        return
    try:
        children = psutil.Process(agent.pid).children(recursive=True)
    except psutil.NoSuchProcess:
        children = []
    agent.terminate()
    for child in children:
        try:
            child.terminate()
        except psutil.NoSuchProcess:
            pass
    try:
        agent.wait(10)
    except subprocess.TimeoutExpired:
        agent.kill()
        agent.wait()
    for child in children:
        try:
            if child.is_running():
                child.kill()
        except psutil.NoSuchProcess:
            pass


def measure(client, size, root, mode="idle", duration=45, max_followed=None, port=DEFAULT_PORT):
    run = str(uuid.uuid4())
    label = "dri.benchmark"
    directory = root / f"{mode}-{size}"
    directory.mkdir()
    database = directory / "metrics.db"
    config_data = build_config(mode, size, database, max_followed=max_followed, port=port)
    config = directory / "config.yaml"
    config.write_text(json.dumps(config_data), encoding="utf-8")
    loaded = mode == "loaded"
    followed_limit = config_data["logs"].get("max_followed_containers", 0)
    followed_target = min(size, followed_limit) if loaded else 0

    def launch(_index):
        cmd = ["sh", "-c", LOG_SCRIPT] if loaded else ["sleep", "1200"]
        kwargs = dict(
            detach=True,
            labels={label: run},
            network_disabled=True,
            cap_drop=["ALL"],
            read_only=True,
            pids_limit=4,
        )
        if loaded:
            kwargs["log_config"] = {
                "type": "json-file",
                "config": {"max-size": "1m", "max-file": "1"},
            }
        client.containers.run(IMAGE, cmd, **kwargs)

    def usage():
        return sum(p.stat().st_size for p in directory.glob("metrics.db*"))

    def request(path):
        with urlopen(f"http://127.0.0.1:{port}/api/v1/{path}", timeout=60) as response:
            return json.load(response)

    agent = None
    try:
        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(launch, range(size)))
        with (directory / "agent.log").open("w", encoding="utf-8") as log:
            agent = subprocess.Popen(
                [sys.executable, "-m", "dri.main", "--config", str(config), "--api-port", str(port)],
                stdout=log, stderr=log,
            )
            deadline = time.monotonic() + 240
            while time.monotonic() < deadline:
                if agent.poll() is not None:
                    raise RuntimeError(f"Agent stopped during warmup (see {directory / 'agent.log'})")
                try:
                    health = request("health")
                    ready = health["metrics_processed"] >= size
                    if ready and loaded:
                        log_totals = request("logs/status")["totals"]
                        ready = (
                            log_totals["following"] >= followed_target
                            and log_totals["lines_ingested"] >= followed_target
                        )
                    if ready:
                        break
                except OSError:
                    pass
                time.sleep(2)
            else:
                raise RuntimeError("Collection did not complete")
            process = _agent_process(psutil.Process(agent.pid))
            baseline = usage()
            base_health = request("health")
            base_logs = request("logs/status")["totals"] if loaded else {}
            process.cpu_percent()
            start = time.monotonic()
            latencies, rss = [], []
            while time.monotonic() - start < duration:
                tick = time.monotonic()
                count = request("metrics")["total_count"]
                if count < size:
                    raise RuntimeError(f"Expected {size} containers, got {count}")
                latencies.append((time.monotonic() - tick) * 1000)
                rss.append(process.memory_info().rss)
                time.sleep(3)
            cpu_percent = process.cpu_percent()
            elapsed = time.monotonic() - start
            end_health = request("health")
            end_logs = request("logs/status")["totals"] if loaded else {}
            result = dict(
                mode=mode,
                containers=size,
                cpu_percent=cpu_percent,
                peak_rss_mib=round(max(rss) / 2**20, 2),
                growth_kib=round((usage() - baseline) / 1024, 2),
                median_ms=round(statistics.median(latencies), 2),
                elapsed=round(elapsed, 1),
                requests=len(latencies),
                policy_rules=len(config_data["global_policy"]["rules"]),
                max_followed_containers=followed_limit if loaded else 0,
                logs_following=end_logs.get("following", 0),
                lines_ingested=end_logs.get("lines_ingested", 0) - base_logs.get("lines_ingested", 0),
                lines_dropped=end_logs.get("dropped", 0) - base_logs.get("dropped", 0),
                alerts_generated=end_health["alerts_generated"] - base_health["alerts_generated"],
            )
            print("DRI_RESULT", json.dumps(result), flush=True)
            return result
    finally:
        _stop_agent(agent)
        owned = client.containers.list(all=True, filters={"label": f"{label}={run}"})
        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(lambda container: container.remove(force=True), owned))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("idle", "loaded", "both"), default="both")
    parser.add_argument("--sizes", nargs="+", type=int, default=[10, 50, 200])
    parser.add_argument("--duration", type=int, default=45)
    parser.add_argument("--max-followed-containers", type=int, default=None)
    parser.add_argument("--output", default="overhead.json")
    args = parser.parse_args()

    modes = ("idle", "loaded") if args.mode == "both" else (args.mode,)
    client = docker.from_env()
    if client.containers.list():
        sys.exit("Use a dedicated Docker daemon with no running containers")
    client.images.pull(IMAGE)
    with tempfile.TemporaryDirectory() as root:
        results = [
            measure(
                client,
                n,
                Path(root),
                mode=mode,
                duration=args.duration,
                max_followed=args.max_followed_containers,
            )
            for mode in modes
            for n in args.sizes
        ]
    Path(args.output).write_text(json.dumps(results, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
