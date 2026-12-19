import pytest
from pydantic import ValidationError

from dri.fleet.protocol import Batch


def test_fleet_identity_and_version():
    assert Batch(version=1, host_id="db-1", records=[]).host_id == "db-1"
    for version, host in [(2, "db-1"), (1, "../etc"), (1, "")]:
        with pytest.raises(ValidationError):
            Batch(version=version, host_id=host, records=[])
