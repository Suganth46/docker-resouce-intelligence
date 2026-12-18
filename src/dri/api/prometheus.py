"""Render a fresh snapshot so stopped container labels disappear on the next scrape."""

from prometheus_client import CollectorRegistry, Counter, Gauge, generate_latest


def snapshot(aggregator, agent):
    registry = CollectorRegistry()
    for field, unit in (("cpu_percent", "percent"), ("memory_usage", "bytes"),
                        ("memory_percent", "percent")):
        name = "memory_usage_bytes" if field == "memory_usage" else field
        gauge = Gauge("dri_container_" + name, f"Current container {field} ({unit})",
                      ["container_id", "name"], registry=registry)
        for cid, window in list(aggregator._windows.items()):
            if window and cid not in aggregator._stopped_at:
                sample = window[-1]
                gauge.labels(cid, sample.container_name).set(getattr(sample, field))

    if agent:
        collector = agent.collector
        for name, value in (
            ("alerts_generated", agent.alerts_generated),
            ("actions_executed", agent.actions_executed),
            ("collection_failures", collector.failures if collector else 0),
        ):
            Counter("dri_" + name, name.replace("_", " "), registry=registry).inc(value)
        for name, value in (
            ("collection_duration_seconds", collector.duration if collector else 0),
            ("log_queue_depth", agent.log_collector.queue.qsize() if agent.log_collector else 0),
            ("loop_lag_seconds", agent.loop_lag),
            ("database_latency_seconds", agent.database_latency),
        ):
            Gauge("dri_" + name, name.replace("_", " "), registry=registry).set(value)
    return generate_latest(registry)
