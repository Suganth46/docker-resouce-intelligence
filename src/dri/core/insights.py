"""Read-only resource planning using configured limits and observed samples."""

from datetime import timezone


def savings(recommendations, hosts):
    rows = []
    for rec in recommendations:
        cid = rec["container_id"]
        if cid not in hosts:
            continue
        host = hosts[cid]
        nano = host.get("NanoCpus", 0)
        quota = host.get("CpuQuota", 0)
        period = host.get("CpuPeriod") or 100000
        cpu = nano / 1e7 if nano else 100 * quota / period if quota > 0 else None
        memory = host.get("Memory") or None
        rows.append(dict(
            container_id=cid, name=rec["container_name"], cpu_limit_pct=cpu,
            memory_limit_bytes=memory, p95_cpu_pct=rec["p95_cpu"],
            p95_memory_bytes=rec["p95_memory_bytes"],
            cpu_saved_pct=max(0, cpu - rec["recommended_cpu_pct"]) if cpu else None,
            memory_saved_bytes=max(0, memory - rec["recommended_memory_bytes"]) if memory else None,
            confidence=rec["confidence_tier"], coverage=rec.get("data_completeness"),
        ))
    return dict(rows=rows, totals={
        name: sum(row[name] or 0 for row in rows)
        for name in ("cpu_saved_pct", "memory_saved_bytes")
    })


def replay(samples, cpu_pct, memory_bytes, interval):
    """Count violating observations, extending each only to the next adjacent sample."""
    if not samples:
        raise ValueError("No samples in this period")
    times = [s.timestamp if s.timestamp.tzinfo else s.timestamp.replace(tzinfo=timezone.utc)
             for s in samples]
    spans = [(b - a).total_seconds() for a, b in zip(times, times[1:])] + [0]
    gaps = [span for span in spans if span > 2 * interval]
    result = dict(start=times[0], end=times[-1], samples=len(samples),
                  gaps=len(gaps), gap_seconds=sum(gaps))
    for field, limit in (("cpu_percent", cpu_pct), ("memory_usage", memory_bytes)):
        values = [getattr(s, field) for s in samples]
        breached = [i for i, value in enumerate(values) if value is not None and value > limit]
        result[field] = dict(limit=limit, breaches=len(breached),
                             seconds=sum(spans[i] for i in breached if spans[i] <= 2 * interval),
                             peak=max((v for v in values if v is not None), default=None))
    return result
