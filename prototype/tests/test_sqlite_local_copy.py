from __future__ import annotations

import hashlib
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from .runtime_isolation import activate_test_runtime

activate_test_runtime()

from reqpilotx_server.tools.sqlite_local_copy import copy_local_storage


class _Rows(list):
    def __init__(self, rows=(), columns=()):
        super().__init__(rows)
        self.description = [SimpleNamespace(name=column) for column in columns]

    def fetchall(self):
        return list(self)

    def fetchone(self):
        return self[0] if self else None


class _ReadOnlyPostgresCopy:
    def __init__(self, rows_by_table):
        self.rows_by_table = rows_by_table

    def __enter__(self):
        return self

    def __exit__(self, *_error):
        return None

    def execute(self, statement):
        query = statement if isinstance(statement, str) else statement.as_string()
        if query.startswith("SET TRANSACTION"):
            if "REPEATABLE READ READ ONLY" not in query:
                raise AssertionError(query)
            return _Rows()
        if query == "SELECT 1":
            return _Rows([(1,)])
        if query.startswith("SELECT tablename"):
            return _Rows([(name,) for name in sorted(self.rows_by_table)])
        if query.startswith("SELECT publication_currentness_generation"):
            rows = self.rows_by_table.get("sor_documents", ())
            return _Rows([(r["publication_currentness_generation"], r["id"]) for r in rows])
        if query.startswith('SELECT * FROM "'):
            rows = self.rows_by_table[query.split('"')[1]]
            return _Rows([tuple(row.values()) for row in rows], tuple(rows[0]))
        raise AssertionError(query)


class SQLiteLocalCopyTests(TestCase):
    def test_copy_preserves_source_identity_and_verified_object_bytes(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, destination = root / "source", root / "destination"
            original = source / "objects/project/input.txt"
            original.parent.mkdir(parents=True)
            content = b"Synthetic original for SQLite copy acceptance."
            original.write_bytes(content)
            digest = hashlib.sha256(content).hexdigest()
            rows = _ReadOnlyPostgresCopy({
                "projects": [{"id": "p", "name": "Synthetic", "customer_name": "Example",
                    "created_at": "2026-01-01T00:00:00Z", "knowledge_base_version": 2}],
                "sor_documents": [{"id": "d", "project_id": "p", "file_name": "input.txt",
                    "file_type": "TXT", "storage_key": "project/input.txt", "extracted_text": "",
                    "created_at": "2026-01-01T00:00:00Z", "source_sha256": digest,
                    "publication_currentness_generation": 5}],
                "stored_objects": [{"storage_key": "project/input.txt", "sha256": digest,
                    "size_bytes": len(content), "object_kind": "sor-document"}],
            })
            with patch("psycopg.connect", return_value=rows):
                receipt = copy_local_storage("postgresql://localhost/test", source, destination)
            self.assertEqual(receipt["status"], "VERIFIED")
            self.assertEqual(receipt["row_counts"]["sor_documents"], 1)
            self.assertEqual((destination / "objects/project/input.txt").read_bytes(), content)
            with sqlite3.connect(destination / "app.db") as db:
                result = db.execute("SELECT storage_key, file_path, publication_currentness_generation FROM sor_documents").fetchone()
                self.assertEqual(result, ("project/input.txt", str((destination / "objects/project/input.txt").resolve()), 5))
            self.assertEqual(original.read_bytes(), content)
            self.assertFalse((source / "app.db").exists())

    def test_active_tasks_leave_the_destination_unpublished(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, destination = root / "source", root / "destination"
            source.mkdir()
            rows = _ReadOnlyPostgresCopy({"runtime_jobs": [{"status": "RUNNING"}]})
            with patch("psycopg.connect", return_value=rows), self.assertRaisesRegex(ValueError, "Pause all active"):
                copy_local_storage("postgresql://localhost/test", source, destination)
            self.assertFalse(destination.exists())
