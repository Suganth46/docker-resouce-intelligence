"""Container incident records from both SQLAlchemy backends."""

from datetime import timezone

from .storage import MetricsSample, AlertRecord, ActionRecord, LogRecord, DockerEventRecord

SOURCES = {
    "metrics": (MetricsSample, lambda r: f"CPU {r.cpu_percent}% · Memory {r.memory_percent}%"),
    "logs": (LogRecord, lambda r: f"{r.level} {r.message}"),
    "events": (DockerEventRecord, lambda r: r.action),
    "alerts": (AlertRecord, lambda r: r.message),
    "actions": (ActionRecord, lambda r: f"{r.action_type} · {r.reason}"),
}


def timeline(storage, cid, start, end, source=None, limit=500):
    records = []
    with storage.SessionLocal() as session:
        for name, (model, describe) in SOURCES.items():
            if source and source != name:
                continue
            rows = session.query(model).filter(
                model.container_id == cid, model.timestamp.between(start, end)
            ).order_by(model.timestamp.desc(), model.id.desc()).limit(limit)
            for row in rows:
                records.append(dict(source=name, timestamp=row.timestamp.replace(tzinfo=timezone.utc),
                                    detail=describe(row)))
    return sorted(records, key=lambda row: row["timestamp"])[-limit:]
