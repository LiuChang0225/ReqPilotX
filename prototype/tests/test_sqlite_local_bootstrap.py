"""Validate SQLite startup without touching any configured runtime data."""

from __future__ import annotations

import sqlite3
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from .runtime_isolation import activate_test_runtime

activate_test_runtime()

from reqpilotx_server.infrastructure.runtime_settings import DatabaseBackend, RuntimeSettings
from reqpilotx_server.infrastructure.sqlite_migrations import SQLiteMigrationStateError, init_local_sqlite


class SQLiteLocalBootstrapTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        schema = self.root / "schema"
        schema.mkdir()
        self.initial = schema / "0001_initial.sql"
        self.initial.write_text("CREATE TABLE drafts(id TEXT PRIMARY KEY);", encoding="utf8")
        self.enterContext(patch(
            "reqpilotx_server.infrastructure.sqlite_migrations.sqlite_migration_dir", return_value=schema
        ))
        self.path = self.root / "local" / "app.db"

    def test_verified_store_uses_wal_and_applies_each_migration_once(self):
        init_local_sqlite(self.path)
        init_local_sqlite(self.path)
        with sqlite3.connect(self.path) as connection:
            self.assertEqual(connection.execute("PRAGMA journal_mode").fetchone(), ("wal",))
            self.assertEqual(connection.execute("SELECT version FROM reqpilotx_local_schema_migrations").fetchall(),
                             [("0001_initial",)])

    def test_drift_and_legacy_postgres_root_are_refused_before_writes(self):
        pg = self.path.parent / "managed-postgres/data"
        pg.mkdir(parents=True)
        marker = pg / "PG_VERSION"
        marker.write_text("16")
        with self.assertRaises(SQLiteMigrationStateError):
            init_local_sqlite(self.path)
        self.assertFalse(self.path.exists())
        self.assertEqual(marker.read_text(), "16")

        new_path = self.root / "migrated" / "app.db"
        init_local_sqlite(new_path)
        before = new_path.read_bytes()
        self.initial.write_text("CREATE TABLE other(id TEXT PRIMARY KEY);")
        with self.assertRaises(SQLiteMigrationStateError):
            init_local_sqlite(new_path)
        self.assertEqual(new_path.read_bytes(), before)

    def test_unknown_sqlite_and_failed_upgrade_preserve_existing_bytes(self):
        self.path.parent.mkdir()
        with sqlite3.connect(self.path) as connection:
            connection.execute("CREATE TABLE unrelated(id TEXT)")
        before = self.path.read_bytes()
        with self.assertRaises(SQLiteMigrationStateError):
            init_local_sqlite(self.path)
        self.assertEqual(self.path.read_bytes(), before)

        new_path = self.root / "migrated" / "app.db"
        init_local_sqlite(new_path)
        self.initial.with_name("0002_failed.sql").write_text("CREATE TABLE draft_events(id TEXT); COMMIT;")
        with self.assertRaises(SQLiteMigrationStateError):
            init_local_sqlite(new_path)
        with sqlite3.connect(new_path) as connection:
            self.assertIsNone(connection.execute(
                "SELECT name FROM sqlite_master WHERE name = 'draft_events'"
            ).fetchone())
            self.assertEqual(connection.execute("SELECT count(*) FROM reqpilotx_local_schema_migrations").fetchone(),
                             (1,))

    def test_explicit_postgresql_and_extra_worker_remain_available(self):
        env = {"REQPILOT_STORAGE_DIR": str(self.path.parent), "REQPILOT_LOCAL_WORKER_COUNT": "2"}
        local = RuntimeSettings.from_environment(environment=env)
        postgres = RuntimeSettings.from_environment(
            environment={**env, "REQPILOT_DATABASE_URL": "postgresql://localhost/reqpilotx"}
        )
        self.assertEqual((local.database_backend, local.sqlite_database_path, local.local_worker_count),
                         (DatabaseBackend.SQLITE_LOCAL, self.path, 2))
        self.assertEqual((postgres.database_backend, postgres.sqlite_database_path),
                         (DatabaseBackend.POSTGRESQL, None))


class SQLiteProductionSchemaTests(TestCase):
    def test_packaged_schema_exposes_requirement_and_export_views(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "app.db"
            init_local_sqlite(path)
            with sqlite3.connect(path) as connection:
                count = connection.execute(
                    """SELECT count(CASE WHEN r.entry_kind = 'REQUIREMENT' THEN 1 END)
                       FROM requirement_sets s LEFT JOIN requirements r ON r.requirement_set_id = s.id"""
                ).fetchone()[0]
                self.assertEqual(count, 0)
                connection.execute("SELECT display_text, table_refs, decision_reference_json FROM requirements")
                connection.execute("SELECT export_mode, source_hash, knowledge_base_version FROM export_jobs")
