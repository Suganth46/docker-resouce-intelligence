from datetime import datetime
from typing import get_args
from unittest.mock import AsyncMock

from pydantic import BaseModel, TypeAdapter

from dri.api import models, routes


async def test_unknown_filter_does_not_expose_other_metrics(monkeypatch):
    aggregator = AsyncMock()
    aggregator.aggregate_all.return_value = {"other": object()}
    monkeypatch.setattr(routes, "aggregator", aggregator)
    response = await routes.get_metrics(container_id="missing")
    assert response.total_count == 0
    assert response.containers == []


def test_all_api_datetime_fields_serialize_as_utc():
    checked = set()
    for model in vars(models).values():
        if not isinstance(model, type) or not issubclass(model, BaseModel) or model is BaseModel:
            continue
        for name, field in model.model_fields.items():
            if field.annotation != datetime and datetime not in get_args(field.annotation):
                if name != "computed_at":
                    continue
            adapter = TypeAdapter(field.rebuild_annotation())
            for raw in ("2026-01-01T00:00:00", "2026-01-01T05:30:00+05:30"):
                assert adapter.dump_python(adapter.validate_python(raw), mode="json") == "2026-01-01T00:00:00Z", (model, name)
            checked.add(name)
    assert {"timestamp", "computed_at", "predicted_at", "first_seen", "generated_at"} <= checked
