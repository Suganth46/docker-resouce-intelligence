from datetime import datetime, timedelta
import shutil
import subprocess

import pytest

from dri.compose_diff import propose
from dri.core.insights import savings, replay
from tests.test_phase2 import _make_metrics


def test_limits_and_gaps():
    series = [_make_metrics(cpu=cpu, ts=datetime(2026, 1, 1) + timedelta(seconds=t))
              for cpu, t in [(200, 0), (150, 5), (25, 65), (175, 70)]]
    result = replay(series, 100, 500 * 1024**2, 5)
    assert result["cpu_percent"] == dict(limit=100, breaches=3, peak=200, seconds=5)
    assert result["memory_usage"]["breaches"] == 0
    assert (result["gaps"], result["gap_seconds"]) == (1, 60)


def test_savings_exclude_unlimited():
    rec = dict(container_name="worker", recommended_cpu_pct=60, recommended_memory_bytes=100,
               p95_cpu=50, p95_memory_bytes=80, confidence_tier="medium")
    rows = [dict(rec, container_id=cid) for cid in ("a", "b", "c")]
    report = savings(rows, {"a": {"NanoCpus": 10**9, "Memory": 200}, "b": {},
                             "c": {"CpuQuota": 120000, "Memory": 250}})
    assert report["totals"] == dict(cpu_saved_pct=100, memory_saved_bytes=250)
    assert report["rows"][1]["memory_saved_bytes"] is None


@pytest.mark.skipif(not shutil.which("docker"), reason="Compose CLI required")
def test_compose_patch(tmp_path):
    text = "services:\n  db:\n    image: redis # keep\n    cpus: '2' # old\n"
    path = tmp_path / "compose.yaml"
    path.write_text(text)
    patch = propose(text, "db", {"recommended_cpu_pct": 75, "recommended_memory_bytes": 2**28})
    assert path.read_text() == text
    subprocess.run(["git", "apply", "-"], cwd=tmp_path, input=patch, text=True, check=True)
    assert "image: redis # keep" in path.read_text() and "# old" in path.read_text()
    subprocess.run(["docker", "compose", "config", "-q"], cwd=tmp_path, check=True)
