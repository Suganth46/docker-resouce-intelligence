from datetime import datetime, timedelta, timezone

from dri.api import routes
from dri.core.storage import (MetricsStorage, AlertRecord, ActionRecord, DockerEventRecord,
                              MetricsSample, LogRecord)


async def test_timeline_filters_and_merges(monkeypatch):
    storage = MetricsStorage(":memory:")
    await storage.init()
    monkeypatch.setattr(routes, "storage", storage)
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    with storage.SessionLocal.begin() as db:
        for i, model in enumerate((ActionRecord, AlertRecord, LogRecord, MetricsSample, DockerEventRecord)):
            values = dict(container_id="abc", timestamp=start + timedelta(seconds=i))
            if model is LogRecord:
                values.update(message="example", level="ERROR")
            elif model is not MetricsSample:
                values["id"] = str(i)
            db.add(model(**values))
    end = start + timedelta(minutes=1)
    rows = await routes.incident_timeline("abc", start, end, None, 100)
    assert [r["source"] for r in rows] == ["actions", "alerts", "logs", "metrics", "events"]
    assert all(r["timestamp"].tzinfo == timezone.utc for r in rows)
    assert len(await routes.incident_timeline("abc", start, end, "metrics", 100)) == 1
    assert not await routes.incident_timeline("other", start, end, None, 100)
    await storage.close()
