from datetime import datetime, timedelta, timezone
from unittest.mock import Mock
from uuid import uuid4

import pytest

from dri.fleet.agent import Spool, endpoint
from dri.fleet.protocol import Command, Receipt


def test_bounded_retry_after_restart(tmp_path):
    path = tmp_path / "queue"
    spool = Spool(path, "one", 2)
    for i in range(3):
        spool.add("log", dict(container_id="a"*12, container_name="worker",
                              timestamp=datetime.now(timezone.utc), message=str(i)))
    batch = spool.batch()
    assert [r.fields["message"] for r in batch.records] == ["1", "2"]
    spool.db.close()
    spool = Spool(path, "one")
    assert spool.batch() == batch
    spool.ack(batch, Receipt(version=1, host_id="one", accepted=[r.id for r in batch.records]))
    assert not spool.batch().records
    with pytest.raises(ValueError):
        endpoint("http://server")


async def test_command_claim_survives_replay(tmp_path):
    path = tmp_path / "queue"
    command = Command(id=uuid4(), container_id="a"*64, host_id="one", action="restart",
                      expires_at=datetime.now(timezone.utc) + timedelta(minutes=1))
    client = Mock()
    container = client.containers.get.return_value
    container.id = command.container_id
    container.status = "running"
    container.labels = {"dri.remote-restart": "true"}
    for _ in range(2):
        spool = Spool(path, "one")
        await spool.execute(command, client)
        spool.db.close()
    container.restart.assert_called_once()
