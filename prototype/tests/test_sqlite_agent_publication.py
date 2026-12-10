"""Verify local Agent evidence persistence and queue-atomic extraction ownership."""

from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from .runtime_isolation import activate_test_runtime

activate_test_runtime()

from reqpilotx_server import db
from reqpilotx_server.adapters.persistence.sql_reading_catalog import SqlReadingCatalogRepository
from reqpilotx_server.adapters.persistence.sqlite_agent_repositories import (
    SQLiteAgentStructureLoopRepository, SQLiteAgentStructureSteerRepository,
)
from reqpilotx_server.adapters.persistence.sqlite_jobs import SQLiteJobQueue
from reqpilotx_server.infrastructure.runtime_settings import RuntimeSettings
from reqpilotx_server.infrastructure.sqlite import SQLiteDatabase
from reqpilotx_server.infrastructure.sqlite_migrations import init_local_sqlite
from reqpilotx_server.ports.agent_structure_steer_repository import AgentStructureSteerCommand, AgentStructureSteerStatus
from reqpilotx_server.ports.job_queue import JobStatus

from . import test_agent_structure_loop_repository as contract


class SQLiteAgentStructureLoopRepositoryTests(contract.AgentStructureLoopRepositoryTests):
    def setUp(self):
        super().setUp()
        scope = self._scope()
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        path = Path(temporary.name) / "app.db"
        init_local_sqlite(path)
        database = SQLiteDatabase(path)
        _insert_document(database, scope["project_id"], scope["document_id"], scope["source_sha256"])
        self.repository = SQLiteAgentStructureLoopRepository(database)


    def test_attempt_is_immutable_idempotent_and_stream_scoped(self):
        first, created = self.repository.append_attempt(**self._scope(), request=self.request, receipt=self.receipt)
        persisted, reused = self.repository.append_attempt(**self._scope(), request=self.request, receipt=self.receipt)
        self.assertIs(created, True)
        self.assertIs(reused, False)
        self.assertEqual(first, persisted)
        self.assertEqual(self.repository.list_attempts(**{**self._scope(), "document_id": "unknown"}), ())
        changed = self.request.model_copy(update={"public_summary": "Changed scope"})
        with self.assertRaisesRegex(contract.AgentStructureLoopConflict, "attempt request SHA drifted"):
            self.repository.append_attempt(**self._scope(), request=changed, receipt=self.receipt)
        self.assertEqual(self.repository.list_attempts(**self._scope()), (first,))


class SQLiteAssetPublicationTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        settings = RuntimeSettings.from_environment(
            environment={"REQPILOT_STORAGE_DIR": str(root), "REQPILOT_DATABASE_BACKEND": "sqlite-local"}
        )
        self.enterContext(patch.object(db, "_RUNTIME_SETTINGS", settings))
        assert settings.sqlite_database_path is not None
        init_local_sqlite(settings.sqlite_database_path)
        self.database = SQLiteDatabase(settings.sqlite_database_path)
        self.queue = SQLiteJobQueue(self.database)
        self.source = "b" * 64
        _insert_document(self.database, "p", "d", self.source)
        self.identity = {"project_id": "p", "document_id": "d", "source_sha256": self.source}
        self.job = self.queue.enqueue(kind="document.extract", aggregate_type="sor-document", aggregate_id="d",
                                      idempotency_key="extract", payload=self.identity)
        with self.database.connection(immediate=True) as connection:
            connection.execute("""UPDATE runtime_jobs
                SET status='RUNNING', generation=1, lease_owner='worker', lease_expires_at=?, progress=?
                WHERE id=?""", ((datetime.now(UTC) + timedelta(minutes=10)).isoformat(),
                                json.dumps({"non_cancellable": True}), self.job.job_id))
        self.fence = {**self.identity, "job_id": self.job.job_id,
                      "worker_id": "worker", "attempt_generation": 1}

    def test_knowledge_objects_and_reading_locator_survive_local_storage(self):
        guide_key, index_key = "knowledge/source", "knowledge/index"
        guide = db.add_knowledge_document(
            "p", "manual.txt", "TXT", guide_key, "", source_sha256="f" * 64, source_size=20,
        )
        self.assertEqual(guide["storage_key"], guide_key)
        self.assertFalse(db.release_stored_object_if_unreferenced(guide_key))
        db.register_stored_object(
            storage_key=index_key, sha256="a" * 64, size_bytes=21,
            media_type="application/json", object_kind="knowledge-index",
        )
        indexed = db.upsert_knowledge_document_sync(
            guide["id"], profile_id="project", provider="test", retrieval_backend="local",
            status="READY", payload_path=index_key,
        )
        self.assertEqual(indexed["payload_storage_key"], index_key)
        self.assertFalse(db.release_stored_object_if_unreferenced(index_key))
        db.delete_knowledge_document(guide["id"])
        self.assertTrue(db.release_stored_object_if_unreferenced(guide_key))
        self.assertTrue(db.release_stored_object_if_unreferenced(index_key))

        db.register_stored_object(
            storage_key="sources/original", sha256=self.source, size_bytes=12,
            media_type="application/pdf", object_kind="sor-source",
        )
        with self.database.connection(immediate=True) as connection:
            connection.execute("UPDATE sor_documents SET storage_key='sources/original' WHERE id='d'")
        source = SqlReadingCatalogRepository().get_source_document(project_id="p", sor_document_id="d")
        self.assertEqual(source.source_locator, "sources/original")

    def test_steer_moves_only_the_current_generation_to_delivering(self):
        repo = SQLiteAgentStructureSteerRepository(self.database)
        now = datetime.now(UTC)
        command = AgentStructureSteerCommand(
            steer_command_id="agent-structure-steer-" + "a" * 32, job_id=self.job.job_id,
            project_id="p", document_id="d", command_id="steer", expected_job_generation=1,
            source_sha256=self.source, expected_revision_number=0, expected_effective_snapshot_id="snapshot",
            intent="REVIEW_PARENTAGE", focus_structure_node_ids=(), suggested_operations=(),
            suggested_operations_authority="NONE", payload_sha256="d" * 64, status=AgentStructureSteerStatus.PENDING,
            status_reason_code="", runtime_thread_id="", runtime_turn_id="", created_at_utc=now, updated_at_utc=now,
        )
        self.assertEqual(repo.create(command), command)
        self.assertIsNone(repo.claim_next(job_id=self.job.job_id, expected_job_generation=2))
        delivery = repo.claim_next(job_id=self.job.job_id, expected_job_generation=1)
        self.assertEqual(delivery.status, AgentStructureSteerStatus.DELIVERING)
        self.assertIsNone(repo.claim_next(job_id=self.job.job_id, expected_job_generation=1))
        delivered = repo.mark_delivered(steer_command_id=command.steer_command_id,
            expected_payload_sha256=command.payload_sha256, runtime_thread_id="thread", runtime_turn_id="turn")
        self.assertEqual(delivered.status, AgentStructureSteerStatus.DELIVERED)

    def test_atomic_promotion_and_cas_bind_storage_to_success(self):
        db.register_source_asset_staging_reference(**self.fence, storage_key="source/asset", sha256="c"*64,
                                                   size_bytes=11, media_type="image/png")
        db.seal_source_asset_publication_attempt(**self.fence)
        db.stage_extraction_result_artifact_reference(
            **self.fence, storage_key="extract/result", artifact_sha256="d"*64, size_bytes=12, media_type="application/json",
        )
        receipt = {"schema_version": "document-extraction-result-artifact/v1", "storage_key": "extract/result",
                   "sha256": "d"*64, "size": 12, "media_type": "application/json"}
        with self.assertRaisesRegex(RuntimeError, "receipt binding"):
            self.queue.succeed(job_id=self.job.job_id, worker_id="worker", result={**receipt, "size": 13})
        self.assertEqual(self.queue.get(self.job.job_id).status, JobStatus.RUNNING)
        with self.database.connection() as connection:
            self.assertEqual(connection.execute("SELECT count(*) FROM source_asset_references").fetchone()[0], 0)
        result = self.queue.succeed(job_id=self.job.job_id, worker_id="worker", result=receipt)
        self.assertEqual(result.status, JobStatus.SUCCEEDED)
        replacement = {**receipt, "storage_key": "extract/corrected", "sha256": "e"*64}
        db.stage_extraction_result_artifact_cas_operation(operation_id="replacement", job_id=self.job.job_id,
            expected_result=receipt, **self.identity, storage_key=replacement["storage_key"],
            artifact_sha256=replacement["sha256"], size_bytes=replacement["size"], media_type=replacement["media_type"])
        updated = self.queue.compare_and_set_succeeded_result(job_id=self.job.job_id, expected_result=receipt,
            result=replacement, artifact_operation_id="replacement")
        self.assertEqual(updated.result, replacement)
        with self.database.connection() as connection:
            self.assertEqual(connection.execute("SELECT storage_key FROM source_asset_references").fetchone()[0],
                             "source/asset")
            self.assertEqual(connection.execute("SELECT storage_key FROM extraction_result_artifact_references").fetchone()[0],
                             "extract/corrected")
            self.assertEqual(connection.execute("SELECT count(*) FROM source_asset_staging_references").fetchone()[0], 0)
            self.assertEqual(connection.execute("SELECT count(*) FROM extraction_result_artifact_staging_references").fetchone()[0], 0)


def _insert_document(database, project, document, source):
    with database.connection(immediate=True) as connection:
        connection.execute(
            "INSERT INTO projects(id,name,customer_name,created_at) VALUES(?,?,?,?)",
            (project, "Temporary test", "", datetime.now(UTC).isoformat()),
        )
        connection.execute(
            """INSERT INTO sor_documents(id,project_id,file_name,file_type,file_path,extracted_text,source_sha256,created_at)
               VALUES(?,?, 'sample.pdf','pdf','sample.pdf','',?,?)""",
            (document, project, source, datetime.now(UTC).isoformat()),
        )
