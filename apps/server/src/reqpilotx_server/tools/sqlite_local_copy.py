"""Copy a stopped local PostgreSQL-backed workbench to a fresh SQLite root."""

from __future__ import annotations

import argparse
from datetime import date, datetime
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import tempfile
from urllib.parse import urlsplit
from uuid import UUID

from reqpilotx_server.infrastructure.sqlite import SQLiteDatabase


_TRANSIENT_TABLES = {"schema_migrations", "runtime_worker_fleet"}
_ACTIVE_JOB_STATES = {"PENDING", "RUNNING", "CANCEL_REQUESTED"}
_SQL_IDENTIFIER = re.compile(r"^[a-z_][a-z0-9_]*$")
_BUFFER = 1024 * 1024


def _digest(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _files(root: Path) -> dict[Path, tuple[int, int, int, int]]:
    files = {}
    for path in root.rglob("*"):
        if path.is_symlink():
            raise ValueError("Local storage copy requires real files and directories.")
        if path.is_dir():
            continue
        if not path.is_file():
            raise ValueError("Local storage contains a non-file object; stop its service first.")
        stat = path.stat()
        files[path.relative_to(root)] = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns)
    return files


def _copy_storage(source: Path, target: Path) -> tuple[int, dict[str, str]]:
    before = _files(source)
    digests = {}
    for relative in sorted(before):
        old, new = source / relative, target / relative
        new.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        digest = hashlib.sha256()
        with old.open("rb") as reader, new.open("xb") as writer:
            for chunk in iter(lambda: reader.read(_BUFFER), b""):
                digest.update(chunk)
                writer.write(chunk)
            writer.flush()
            os.fsync(writer.fileno())
        new.chmod(0o600)
        observed = digest.hexdigest()
        if _digest(new) != observed:
            raise ValueError("A copied source object failed integrity verification.")
        digests[relative.as_posix()] = observed
    if _files(source) != before:
        raise ValueError("The source storage changed during the copy; stop its API and worker before retrying.")
    return len(before), digests


def _quote(identifier: str) -> str:
    if not _SQL_IDENTIFIER.fullmatch(identifier):
        raise ValueError("An unsupported database identifier was found.")
    return '"' + identifier + '"'


def _sqlite_value(value):
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, (Decimal, UUID)):
        return str(value)
    return value


def _object_path(key: str) -> PurePosixPath:
    path = PurePosixPath(key)
    if path.is_absolute() or not path.parts or ".." in path.parts or "\\" in key:
        raise ValueError("A stored object has an invalid relative key.")
    return PurePosixPath("objects") / path


def _row_for_sqlite(record, columns, source_root: Path, destination_root: Path):
    values = {}
    for field in columns:
        if field in record:
            value = record[field]
            if field.endswith("_path") and isinstance(value, str) and Path(value).is_absolute():
                old = Path(value)
                if old.is_relative_to(source_root):
                    value = str(destination_root / old.relative_to(source_root))
            values[field] = _sqlite_value(value)
        elif field == "file_path" and record.get("storage_key"):
            values[field] = str(destination_root / _object_path(record["storage_key"]))
        elif field == "payload_path" and record.get("payload_storage_key"):
            values[field] = str(destination_root / _object_path(record["payload_storage_key"]))
    return values


def _copy_database(source, target, source_root, destination_root, digests):
    target.execute("PRAGMA defer_foreign_keys = ON")
    tables = target.execute("SELECT name FROM sqlite_schema WHERE type = 'table'").fetchall()
    existing = {row["name"] for row in tables}
    tables = source.execute(
        "SELECT tablename FROM pg_catalog.pg_tables WHERE schemaname = 'public' ORDER BY tablename"
    ).fetchall()
    counts = {}
    for (table,) in tables:
        quoted = _quote(table)
        if table in _TRANSIENT_TABLES:
            continue
        cursor = source.execute("SELECT * FROM " + quoted)
        column_names = [column.name for column in cursor.description]
        columns = {row["name"] for row in target.execute("PRAGMA table_info(" + quoted + ")")}
        for row in cursor:
            if table not in existing:
                raise ValueError(f"SQLite cannot represent the populated PostgreSQL table {table}.")
            record = dict(zip(column_names, row, strict=True))
            if table == "runtime_jobs" and record["status"] in _ACTIVE_JOB_STATES:
                raise ValueError("Pause all active document jobs before copying the local store.")
            if table == "stored_objects" and digests.get(_object_path(record["storage_key"]).as_posix()) != record["sha256"]:
                raise ValueError("A registered object's bytes do not match its source database.")
            unsupported = [name for name in record.keys() - columns if record[name] is not None]
            if unsupported:
                raise ValueError(f"SQLite is missing populated PostgreSQL columns in {table}: {', '.join(sorted(unsupported))}.")
            values = _row_for_sqlite(record, columns, source_root, destination_root)
            keys = sorted(values)
            placeholders = ", ".join("?" for _ in keys)
            target.execute(f"INSERT INTO {quoted} ({', '.join(map(_quote, keys))}) VALUES ({placeholders})",
                           tuple(values[key] for key in keys))
            counts[table] = counts.get(table, 0) + 1
    # Projection insert triggers maintain this fence for new writes. A copied
    # publication already has its canonical generation in the original store.
    generations = source.execute("SELECT publication_currentness_generation, id FROM sor_documents").fetchall()
    target.executemany("UPDATE sor_documents SET publication_currentness_generation = ? WHERE id = ?", generations)
    if target.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise ValueError("The copied SQLite rows failed foreign-key validation.")
    if target.execute("PRAGMA quick_check").fetchone()[0] != "ok":
        raise ValueError("The copied SQLite database failed its integrity check.")
    return counts


def copy_local_storage(source_url: str, source_root: Path, destination_root: Path) -> dict:
    """Publish a verified copy only after both the rows and local files are ready."""
    from reqpilotx_server.infrastructure.sqlite_migrations import init_local_sqlite
    import psycopg

    parsed = urlsplit(source_url)
    if parsed.scheme not in {"postgres", "postgresql"} or parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("The source must be a local PostgreSQL database URL.")
    if source_root.is_symlink() or destination_root.is_symlink():
        raise ValueError("Use real source and destination directories.")
    source_root = source_root.resolve(strict=True)
    destination_root = destination_root.resolve()
    if not source_root.is_dir() or destination_root.exists() or destination_root.is_relative_to(source_root):
        raise ValueError("Choose a new SQLite destination outside the source storage.")
    if (source_root / "app.db").exists():
        raise ValueError("The source directory already contains a SQLite application database.")
    destination_root.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix=".reqpilotx-sqlite-copy-", dir=destination_root.parent) as temporary:
        stage = Path(temporary)
        init_local_sqlite(stage / "app.db")
        # Observe one immutable database view while the stopped workbench's files are copied.
        with psycopg.connect(source_url, options="-c default_transaction_read_only=on", connect_timeout=10) as source:
            source.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            source.execute("SELECT 1").fetchone()
            file_count, digests = _copy_storage(source_root, stage)
            database = SQLiteDatabase(stage / "app.db")
            with database.connection(immediate=True) as target:
                counts = _copy_database(source, target, source_root, destination_root, digests)
            with database.connection() as target:
                target.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        result = {"schema_version": "reqpilotx-sqlite-local-copy/v1", "status": "VERIFIED",
                  "row_counts": counts, "file_count": file_count}
        (stage / "sqlite-copy-receipt.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        destination_root.mkdir(mode=0o700)
        try:
            os.replace(stage, destination_root)
        except OSError:
            destination_root.rmdir()
            raise
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-url-env", default="REQPILOT_DATABASE_URL")
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--destination-root", type=Path, required=True)
    args = parser.parse_args()
    url = os.environ.get(args.source_url_env)
    if not url:
        parser.error("The configured source PostgreSQL URL environment variable is empty.")
    print(json.dumps(copy_local_storage(url, args.source_root, args.destination_root), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
