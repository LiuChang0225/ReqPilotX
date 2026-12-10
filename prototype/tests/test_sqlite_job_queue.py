"""Local durable queue, fencing, retry and resume with a real SQLite database."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, UTC
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest import TestCase

from .runtime_isolation import activate_test_runtime

activate_test_runtime()

from reqpilotx_server.adapters.persistence.postgres_jobs import JobConflictError
from reqpilotx_server.adapters.persistence.sqlite_jobs import SQLiteJobQueue, source_item_semantic_head_job_id_sqlite
from reqpilotx_server.infrastructure.sqlite import SQLiteDatabase
from reqpilotx_server.infrastructure.sqlite_migrations import init_local_sqlite
from reqpilotx_server.ports.job_queue import JobLeaseLostError, JobStatus
from reqpilotx_server.worker.runtime import WorkerRuntime


class SQLiteJobQueueTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "app.db"
        init_local_sqlite(self.path)
        self.database = SQLiteDatabase(self.path)
        self.queue = SQLiteJobQueue(self.database)

    def enqueue(self, key, *, kind="agent.source-item.loop", aggregate="document", payload=None, max_attempts=2):
        return self.queue.enqueue(kind=kind, aggregate_type="sor-document", aggregate_id=aggregate,
            idempotency_key=key, payload={} if payload is None else payload, max_attempts=max_attempts)

    def test_persistent_idempotency_and_release_do_not_consume_an_attempt(self):
        original = self.enqueue("first", payload={"part": 7})
        self.assertEqual(self.enqueue("first", payload={"part": 7}).job_id, original.job_id)
        with self.assertRaises(JobConflictError):
            self.enqueue("first", payload={"part": 8})
        with self.assertRaises(JobConflictError):
            self.enqueue("another")

        claimed = self.queue.claim(worker_id="worker-first", lease_seconds=60)
        self.assertEqual((claimed.attempts, claimed.generation), (1, 1))
        released = self.queue.release_claim(job_id=original.job_id, worker_id="worker-first")
        self.assertEqual((released.status, released.attempts), (JobStatus.PENDING, 0))

        reopened = SQLiteJobQueue(SQLiteDatabase(self.path))
        recovered = reopened.claim(worker_id="worker-second", lease_seconds=60)
        self.assertEqual((recovered.job_id, recovered.attempts, recovered.generation),
                         (original.job_id, 1, 2))
        with self.assertRaises(JobLeaseLostError):
            self.queue.heartbeat(job_id=original.job_id, worker_id="worker-first", lease_seconds=60)
        self.assertEqual(reopened.heartbeat(job_id=original.job_id, worker_id="worker-second",
                                           lease_seconds=60, progress={"scope_count": 2}).progress,
                         {"scope_count": 2})

    def test_exhausted_leases_reap_and_retryable_leases_can_be_reclaimed(self):
        exhausted = self.enqueue("expired", max_attempts=1)
        job = self.queue.claim(worker_id="worker", lease_seconds=60)
        self.assertEqual(job.job_id, exhausted.job_id)
        past = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        with self.database.connection(immediate=True) as connection:
            connection.execute("UPDATE runtime_jobs SET lease_expires_at = ? WHERE id = ?", (past, job.job_id))
        terminal = self.queue.get(job.job_id)
        self.assertEqual((terminal.status, terminal.error_code, terminal.generation),
                         (JobStatus.FAILED, "job_attempts_exhausted", 2))
        retryable = self.enqueue("retry")
        first = self.queue.claim(worker_id="worker", lease_seconds=60)
        self.assertEqual(first.job_id, retryable.job_id)
        deferred = self.queue.fail(job_id=first.job_id, worker_id="worker", error_code="unavailable",
                                   error_message="Retry needed.", retry_delay_seconds=0)
        self.assertEqual(deferred.status, JobStatus.PENDING)
        second = self.queue.claim(worker_id="another", lease_seconds=60)
        final = self.queue.succeed(job_id=second.job_id, worker_id="another", result={"done": True})
        self.assertEqual(final.attempts, 2)
        self.assertEqual(final.progress["last_failure"]["error_code"], "unavailable")

    def test_filters_and_table_dependencies_are_checked_before_claim(self):
        table = self.enqueue("table", kind="agent.source-requirement.baseline")
        image = self.enqueue("image", kind="agent.source-item.images", payload={
            "application_entrypoint": "source-item-workbench-v1", "dependency_job_ids": [table.job_id],
        })
        self.assertIsNone(self.queue.claim(worker_id="worker", lease_seconds=60, job_id=image.job_id))
        self.queue.claim(worker_id="worker", lease_seconds=60, job_id=table.job_id)
        self.queue.succeed(job_id=table.job_id, worker_id="worker", result={"table_ready": True})
        self.assertIsNone(self.queue.claim(worker_id="worker", lease_seconds=60, job_id=image.job_id,
                                          required_entrypoint="other"))
        self.assertEqual(self.queue.claim(worker_id="worker", lease_seconds=60,
            required_entrypoint="source-item-workbench-v1", accepted_kinds=("agent.source-item.images",)
        ).job_id, image.job_id)
        plan = self.enqueue("plan", kind="document.extract", aggregate="another", payload={
            "execution_requirements": {"schema_version": "document-extraction-execution-requirements/v1",
                "connection_revision_required": True, "required_connection_revision": 3},
            "processing_plan": {"llm_provider": "openai"},
        })
        self.assertIsNone(self.queue.claim(worker_id="worker", lease_seconds=60, job_id=plan.job_id))
        self.assertIsNone(self.queue.claim(worker_id="worker", lease_seconds=60, job_id=plan.job_id,
            observed_connection_revision=3, claim_profile="local-extraction-no-llm"))
        self.assertEqual(self.queue.claim(worker_id="worker", lease_seconds=60, job_id=plan.job_id,
            observed_connection_revision=3).job_id, plan.job_id)

    def test_two_workers_cannot_claim_distinct_source_kinds_on_same_document(self):
        self.enqueue("table", kind="agent.source-requirement.baseline")
        self.enqueue("text", kind="agent.source-item-text.baseline")
        start = Barrier(2)

        def claim(worker_id):
            start.wait()
            return self.queue.claim(worker_id=worker_id, lease_seconds=60)

        with ThreadPoolExecutor(max_workers=2) as pool:
            claimed = list(pool.map(claim, ("worker-1", "worker-2")))
        self.assertEqual(len([job for job in claimed if job]), 1)

    def test_cancel_and_result_compare_and_set(self):
        pending = self.enqueue("pending")
        self.assertEqual(self.queue.request_cancel(pending.job_id).status, JobStatus.CANCELLED)
        job = self.enqueue("result")
        self.queue.claim(worker_id="worker", lease_seconds=60)
        self.queue.mark_non_cancellable(job_id=job.job_id, worker_id="worker")
        self.assertIsNone(self.queue.request_cancel(job.job_id))
        completed = self.queue.succeed(job_id=job.job_id, worker_id="worker", result={"answer": 1})
        self.assertIsNone(self.queue.compare_and_set_succeeded_result(job_id=job.job_id,
            expected_result={"answer": 0}, result={"answer": 2}, artifact_operation_id="replacement"))
        replaced = self.queue.compare_and_set_succeeded_result(job_id=job.job_id,
            expected_result={"answer": 1}, result={"answer": 2}, artifact_operation_id="replacement")
        self.assertEqual(replaced.generation, completed.generation + 1)
        self.assertEqual(replaced.result, {"answer": 2})

    def test_publication_fences_two_successors_to_the_same_predecessor(self):
        source, document_map, baseline = "a" * 64, "b" * 64, "c" * 64
        with self.database.connection(immediate=True) as connection:
            connection.execute("INSERT INTO projects(id, name, customer_name, created_at) VALUES ('p','test','test','now')")
            connection.execute("""INSERT INTO sor_documents(id, project_id, file_name, file_type, file_path,
                extracted_text, source_sha256, created_at) VALUES ('document','p','test.pdf','pdf','test.pdf','',?,'now')""",
                (source,))
        payload = {"project_id": "p", "source_sha256": source, "application_entrypoint": "source-item-workbench-v1"}
        identity = {"source_sha256": source, "document_map_artifact_sha256": document_map}
        predecessor = self.enqueue("predecessor", kind="agent.source-item.direct-revision", payload=payload)
        self.queue.claim(worker_id="seed", lease_seconds=60)
        self.queue.succeed(job_id=predecessor.job_id, worker_id="seed", result={
            **identity, "baseline_revision_artifact": {"baseline_artifact_sha256": baseline, "baseline_revision": 7},
        })
        self.enqueue("first", kind="agent.source-item.loop", payload=payload)
        self.enqueue("second", kind="agent.source-item.classify", payload=payload)
        first = self.queue.claim(worker_id="winner", lease_seconds=60)
        second = self.queue.claim(worker_id="loser", lease_seconds=60)
        expected = {**identity, "expected_live_baseline_sha256": baseline,
                    "expected_source_item_semantic_head_job_id": predecessor.job_id}
        accepted = self.queue.succeed(job_id=first.job_id, worker_id="winner", result={
            **expected, "baseline_revision_artifact": {"baseline_artifact_sha256": "d" * 64, "baseline_revision": 8},
        })
        rejected = self.queue.succeed(job_id=second.job_id, worker_id="loser", result={
            **expected, "baseline_revision_artifact": {"baseline_artifact_sha256": "e" * 64, "baseline_revision": 8},
        })
        self.assertEqual(accepted.status, JobStatus.SUCCEEDED)
        self.assertEqual((rejected.status, rejected.error_code), (JobStatus.FAILED, "source_item_publication_conflict"))
        self.assertIn("unpublished_result", rejected.progress)
        with self.database.connection() as connection:
            self.assertEqual(source_item_semantic_head_job_id_sqlite(connection, "p", "document", source),
                             accepted.job_id)

    def test_worker_fleet_matches_desired_code_and_runtime_revisions(self):
        identity = {"worker_id":"worker", "slot":"slot-1", "claim_profile":"general",
            "accepted_kinds":("agent.source-item.loop",), "connection_revision":3,
            "source_revision":"source-revision", "runtime_instance_id":"local-instance", "state":"IDLE"}
        self.queue.register_worker(**identity)
        request = {"desired_revision":3, "required_kind":"agent.source-item.loop",
                   "require_connection_revision":True, "plan":{"source_revision":"source-revision",
                    "runtime_instance_id":"local-instance"}}
        status = self.queue.worker_fleet_status(**request)
        self.assertEqual((status["state"], status["eligible_worker_count"]), ("READY", 1))
        self.assertNotIn("worker_id", status["workers"][0])
        self.assertEqual(self.queue.worker_fleet_status(**{**request, "desired_revision": 4})["state"], "SYNCING")
        self.queue.heartbeat_worker(**{**identity, "state":"DRAINING"})
        self.assertEqual(self.queue.worker_fleet_status(**request)["state"], "UNAVAILABLE")
        self.queue.unregister_worker(worker_id="worker")
        self.assertEqual(self.queue.worker_fleet_status(**request)["workers"], [])

    def test_worker_finishes_its_owned_delivery_with_a_second_connection(self):
        queued = self.enqueue("worker-result")
        reloaded_queue = SQLiteJobQueue(SQLiteDatabase(self.path))

        def handle(job, context):
            self.assertEqual(context.lease_fence().generation, job.generation)
            context.begin_publication()
            context.heartbeat({"phase": "publishing"})
            self.assertIsNone(self.queue.request_cancel(job.job_id))
            return {"completed": job.job_id}

        runtime = WorkerRuntime(queue=reloaded_queue, handlers={queued.kind: handle},
                                worker_id="restart-worker", lease_seconds=60)
        runtime.start()
        try:
            self.assertTrue(runtime.run_once())
        finally:
            runtime.close()
        result = self.queue.get(queued.job_id)
        self.assertEqual((result.status, result.result), (JobStatus.SUCCEEDED, {"completed": queued.job_id}))
