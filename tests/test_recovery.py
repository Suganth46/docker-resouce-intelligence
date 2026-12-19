import sqlite3

import pytest

from dri.backup import copy_database
from dri.core.storage import MetricsStorage, Base
from tests.test_phase2 import _make_metrics


async def test_online_backup_and_restore_legacy_schema(tmp_path):
    source, snapshot, restored = [tmp_path / name for name in ("live", "backup", "restored")]
    old = MetricsStorage(str(source))
    Base.metadata.create_all(old.engine)
    await old.save_metrics(_make_metrics(cpu=123))
    copy_database(source, snapshot)
    with pytest.raises(FileExistsError):
        copy_database(source, snapshot)
    await old.close()
    copy_database(snapshot, restored)
    new = MetricsStorage(str(restored))
    await new.init()
    await new.init()
    assert [row.cpu_percent for row in await new.get_recent_metrics("abc123")] == [123]
    await new.close()
    with sqlite3.connect(restored) as db:
        assert db.execute("SELECT version FROM dri_schema").fetchone() == (1,)
        db.execute("UPDATE dri_schema SET version=999")
    with pytest.raises(RuntimeError, match="Unsupported DRI schema version 999"):
        await new.init()
    await new.close()
