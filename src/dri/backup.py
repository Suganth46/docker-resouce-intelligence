"""Online SQLite backup and restore into a new file."""

import argparse
from contextlib import closing
import os
from pathlib import Path
import sqlite3


def copy_database(source: Path, target: Path):
    """Take a transaction-consistent snapshot without replacing an existing file."""
    source_uri = source.resolve(strict=True).as_uri() + "?mode=ro"
    with closing(sqlite3.connect(source_uri, uri=True)) as reader:
        if not reader.execute("SELECT 1 FROM sqlite_master WHERE name='metrics_samples'").fetchone():
            raise ValueError("Not a DRI database")
        os.close(os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        try:
            with closing(sqlite3.connect(target)) as writer:
                reader.backup(writer, pages=512)
                if writer.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                    raise ValueError("Snapshot integrity check failed")
        except BaseException:
            target.unlink(missing_ok=True)
            raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("backup", "restore"))
    parser.add_argument("source", type=Path)
    parser.add_argument("target", type=Path)
    args = parser.parse_args()
    copy_database(args.source, args.target)
