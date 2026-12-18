"""Wire contract. The authenticated host is part of every identity."""

from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

HOST_PATTERN = r"^[a-z0-9][a-z0-9-]{0,62}$"


class WireModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Observation(WireModel):
    id: UUID
    kind: Literal["metrics", "event", "log", "result"]
    container_id: str = Field(pattern=r"^[0-9a-f]{12}$")
    container_name: str = Field(max_length=256)
    timestamp: AwareDatetime
    fields: dict


class Batch(WireModel):
    version: Literal[1]
    host_id: str = Field(pattern=HOST_PATTERN)
    records: list[Observation] = Field(max_length=100)


class Command(WireModel):
    id: UUID
    host_id: str = Field(pattern=HOST_PATTERN)
    action: Literal["restart"]
    container_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    expires_at: AwareDatetime


class Receipt(WireModel):
    version: Literal[1]
    host_id: str = Field(pattern=HOST_PATTERN)
    accepted: list[UUID]
    commands: list[Command] = Field(default_factory=list)
