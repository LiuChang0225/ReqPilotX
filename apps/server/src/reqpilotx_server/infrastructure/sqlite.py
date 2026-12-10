"""Local durable database connections for short repository transactions."""

from contextlib import contextmanager
from pathlib import Path
import sqlite3
from typing import Iterator


class SQLiteDatabase:
    def __init__(self, path: Path):
        self.path = Path(path)

    @contextmanager
    def connection(self, *, immediate: bool = False) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=30.0)
        try:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA synchronous = FULL")
            with connection:
                if immediate:
                    connection.execute("BEGIN IMMEDIATE")
                yield connection
        finally:
            connection.close()

    def healthcheck(self) -> None:
        if not self.path.is_file():
            raise sqlite3.OperationalError("SQLite database is missing.")
        with self.connection() as connection:
            if connection.execute("SELECT 1").fetchone()[0] != 1:
                raise sqlite3.OperationalError("SQLite healthcheck failed.")

    def close(self) -> None:
        """All connections are scoped to their context manager."""
