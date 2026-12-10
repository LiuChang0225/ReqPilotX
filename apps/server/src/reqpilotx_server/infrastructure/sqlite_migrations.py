"""Apply the versioned SQLite app schema to an explicitly selected local copy."""

from __future__ import annotations

import hashlib
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from reqpilotx_server.resource_paths import sqlite_migration_dir


_LEDGER = "reqpilotx_local_schema_migrations"


class SQLiteMigrationStateError(ValueError):
    """The local database or its packaged migration history is incompatible."""


def _load_schema() -> list[tuple[int, str, str, str]]:
    files = []
    for path in sorted(sqlite_migration_dir().glob("*.sql")):
        stem = re.fullmatch(r"([0-9]{4})_[a-z0-9_]+", path.stem)
        if stem is None or int(stem[1]) != len(files) + 1:
            raise SQLiteMigrationStateError(f"Invalid SQLite migration order: {path.name}")
        data = path.read_bytes()
        files.append((int(stem[1]), path.name, hashlib.sha256(data).hexdigest(), data.decode("utf-8")))
    if not files:
        raise SQLiteMigrationStateError("No local SQLite migrations are installed.")
    return files


def _applied(connection, schema):
    tables = {row[0] for row in connection.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
    )}
    if not tables:
        return 0
    if _LEDGER not in tables:
        raise SQLiteMigrationStateError("SQLite has no ReqPilotX migration history; use an explicit migration into a new directory.")
    # The original SQLite candidate used textual full migration stems as versions.
    rows = connection.execute(f"SELECT version, name, sha256 FROM {_LEDGER} ORDER BY version").fetchall()
    expected = [(Path(name).stem, name, digest) for _, name, digest, _ in schema[:len(rows)]]
    if [tuple(row) for row in rows] != expected or (not rows and tables - {_LEDGER}):
        raise SQLiteMigrationStateError("The SQLite migration history does not match this application version.")
    return len(rows)


def _statements(script):
    start = 0
    for end, character in enumerate(script):
        if character == ";" and sqlite3.complete_statement(script[start:end + 1]):
            yield script[start:end + 1]
            start = end + 1
    if script[start:].strip():
        yield script[start:]


def _migration_authorizer(action, *_context):
    if action in {sqlite3.SQLITE_TRANSACTION, sqlite3.SQLITE_SAVEPOINT,
                  sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_DETACH}:
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


def init_local_sqlite(database_path: Path) -> None:
    """Preflight existing evidence read-only, then atomically apply missing migrations."""
    path = Path(database_path).absolute()
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise SQLiteMigrationStateError("The SQLite database must be a regular local file.")
    if not path.exists():
        root = path.parent
        postgres_markers = (
            root / "managed-postgres/data/PG_VERSION",
            root / "postgres/PG_VERSION",
            root / "postgres-data/PG_VERSION",
            root / "database-password",
            root / "PG_VERSION",
            root.parent / "postgres/PG_VERSION",
            root.parent / "database-password",
        )
        if any(marker.exists() for marker in postgres_markers):
            raise SQLiteMigrationStateError("PostgreSQL data was detected; migrate into a new SQLite storage root.")
    for suffix in ("-wal", "-shm"):
        sidecar = path.with_name(path.name + suffix)
        if sidecar.is_symlink():
            raise SQLiteMigrationStateError("SQLite journal sidecars must be local files.")
        if not path.exists() and sidecar.exists():
            raise SQLiteMigrationStateError("SQLite journal exists without its database; restore the store explicitly.")

    schema = _load_schema()
    try:
        if path.is_file():
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)) as reader:
                if (_applied(reader, schema) == len(schema)
                        and reader.execute("PRAGMA journal_mode").fetchone()[0] == "wal"):
                    return

        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with closing(sqlite3.connect(path, timeout=30, isolation_level=None)) as writer:
            writer.execute("PRAGMA foreign_keys = ON")
            writer.execute("BEGIN IMMEDIATE")
            try:
                count = _applied(writer, schema)
                writer.execute(
                    f"CREATE TABLE IF NOT EXISTS {_LEDGER} ("
                    "version TEXT PRIMARY KEY, name TEXT NOT NULL, "
                    "sha256 TEXT NOT NULL CHECK(length(sha256) = 64), applied_at TEXT NOT NULL)"
                )
                for _, name, digest, sql in schema[count:]:
                    writer.set_authorizer(_migration_authorizer)
                    try:
                        for statement in _statements(sql):
                            writer.execute(statement)
                    finally:
                        writer.set_authorizer(None)
                    writer.execute(f"INSERT INTO {_LEDGER} VALUES (?, ?, ?, ?)",
                                   (Path(name).stem, name, digest, datetime.now(timezone.utc).isoformat()))
                writer.commit()
            except BaseException:
                writer.rollback()
                raise
            if writer.execute("PRAGMA journal_mode = WAL").fetchone()[0] != "wal":
                raise SQLiteMigrationStateError("SQLite WAL could not be enabled for the managed local database.")
    except sqlite3.Error as exc:
        raise SQLiteMigrationStateError("SQLite preflight or schema initialization failed.") from exc
