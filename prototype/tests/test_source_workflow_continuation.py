from .runtime_isolation import activate_test_runtime

activate_test_runtime()

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from reqpilotx_server.application.agent_workflow import (
    document_map_jobs,
    source_document_loop_jobs as source,
    source_item_loop_jobs as review_loop,
    source_workflow_continuation as continuation,
)
from reqpilotx_server.application.errors import ApplicationError
from reqpilotx_server.ports.job_queue import JobStatus

from .test_source_document_loop_jobs import Jobs


_SOURCE = "a" * 64
_MAP = "b" * 64
_BASELINE = "c" * 64
_TASK = "loop-" + "1" * 32
_PROJECT = "project"
_DOCUMENT = "document"


class SourceWorkflowContinuationTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.container = SimpleNamespace(settings=SimpleNamespace(object_root=Path(directory.name)), jobs=Jobs())
        self.document = {"source_sha256": _SOURCE, "file_name": "test.pdf"}
        self.response = SimpleNamespace(headers={})
        for target, name, value in (
            (continuation, "_container", self.container),
            (continuation, "_require_project_document", self.document),
            (continuation, "provider_loop_ready", True),
        ):
            patched = patch.object(target, name, return_value=value)
            patched.start()
            self.addCleanup(patched.stop)

    def test_continues_a_saved_native_task_without_creating_another_map_or_tool_set(self):
        root = source._task_root(self.container, _PROJECT, _DOCUMENT, _TASK)
        review = root / "workspace/review"
        review.mkdir(parents=True)
        head = {"current": {"document_map_sha256": _MAP, "baseline_sha256": _BASELINE}}
        head["review_sha256"] = source.canonical_json_sha256(head)
        (review / "workspace-manifest.json").write_text(json.dumps(head))
        job = self.container.jobs.enqueue(kind=source.EXTRACTION_JOB_KIND, idempotency_key="prior-job",
            payload={"project_id": _PROJECT, "source_sha256": _SOURCE, "task_id": _TASK})
        job.status = JobStatus.SUCCEEDED
        meta = {"task_id": _TASK, "project_id": _PROJECT, "document_id": _DOCUMENT, "source_sha256": _SOURCE,
                "runtime_kind": source.TRANSPORT_KIND, "workflow_version": 1, "origin": "USER_REQUEST",
                "request": {"goal": "保存原结构"}, "latest_job_id": job.job_id, "resume_commands": {}, "plugin_bundle_sha256": "d" * 64}
        (root / "task.json").write_text(json.dumps(meta))
        (root / "controls.json").write_text('{"steering": [], "interrupt_commands": []}')
        plugin = Path(__file__).resolve().parents[2] / "plugins/reqpilot"
        host_before = source.SourceDocumentToolHost(task_root=root, meta=meta, workspace=root / "workspace", plugin_root=plugin)
        request = continuation.SourceWorkflowContinueRequestV1(command_id="continue-once", expected_source_sha256=_SOURCE,
            expected_task_id=_TASK, expected_document_map_sha256=_MAP)
        with (
            patch.object(continuation, "_raw_existing", return_value=(self.container, root, meta)),
            patch.object(source, "_raw_existing", return_value=(self.container, root, meta)),
            patch.object(source, "_require_project_document", return_value=self.document),
            patch.object(continuation, "load_native_source_graph", return_value=None),
            patch.object(source, "load_native_source_graph", return_value=None),
            patch("reqpilotx_server.application.agent_workflow.source_requirement_reference_bridge._load_effective_reference",
                  side_effect=ApplicationError(status_code=404, detail="No published Map")),
            patch.object(source, "_record_review_feedback") as feedback,
            patch.object(source, "_prepare_source_document_loop") as prepare,
        ):
            result = continuation.continue_source_workflow(_PROJECT, _DOCUMENT, request, self.response)
            replay = continuation.continue_source_workflow(_PROJECT, _DOCUMENT, request, self.response)
        self.assertEqual(result, replay)
        self.assertEqual(result["task"]["task_id"], _TASK)
        self.assertEqual(result["task"]["working_baseline_sha256"], _BASELINE)
        self.assertEqual(result["task"]["workflow"]["phase"], "DECOMPOSITION")
        self.assertEqual(len(self.container.jobs.jobs), 2)
        feedback.assert_called_once()
        prepare.assert_not_called()
        resumed = json.loads((root / "task.json").read_text())
        host_after = source.SourceDocumentToolHost(task_root=root, meta=resumed, workspace=root / "workspace", plugin_root=plugin)
        self.assertEqual(host_before.specs(), host_after.specs())
        with patch.object(host_after, "_run") as run:
            for operation in ("capture", "compile-map"):
                result = host_after.invoke("reqpilot_run", {"operation": operation, "arguments": {}})
                self.assertEqual(json.loads(result["content_items"][0]["text"])["status"], "SAVED_MAP_ALREADY_AVAILABLE")
            run.assert_not_called()

    def test_imported_baseline_starts_the_remaining_work_against_exact_map_and_ledger(self):
        result, start_review, fill_items = self._run_imported(covered=("table-scope",))
        self.assertEqual(result["mode"], "WORKING_BASELINE")
        request = start_review.call_args.args[2]
        self.assertEqual((request.expected_document_map_sha256, request.expected_baseline_sha256), (_MAP, _BASELINE))
        self.assertTrue(request.full_workflow)
        fill_items.assert_not_called()

    def test_map_without_items_reports_that_it_only_queued_the_missing_source_scopes(self):
        result, start_review, fill_items = self._run_imported(covered=())
        self.assertEqual(result["mode"], "FILL_SOURCE_ITEMS")
        self.assertEqual(result["jobs"], [{"job_id": "scope", "status": "PENDING"}])
        self.assertEqual(fill_items.call_args.args[2].expected_document_map_sha256, _MAP)
        start_review.assert_not_called()

    def test_scope_planning_can_finish_without_queuing_redundant_image_work(self):
        result, start_review, fill_items = self._run_imported(covered=(), fill_result={
            "jobs": [], "remaining_scope_ids": [], "baseline_sha256": _BASELINE,
        })
        self.assertEqual(result["mode"], "WORKING_BASELINE")
        fill_items.assert_called_once()
        self.assertEqual(start_review.call_args.args[2].expected_baseline_sha256, _BASELINE)

    def test_mixed_imported_map_queues_images_with_their_table_prerequisite(self):
        from reqpilotx_server.application.agent_workflow import (
            native_structure_bridge,
            source_item_image_jobs,
            source_item_visual,
            source_requirement_jobs,
            source_requirement_reference_bridge,
        )

        node = SimpleNamespace(node_id="section", source_content=[], source_anchors=[SimpleNamespace(anchor_kind="IMAGE")])
        mapping = SimpleNamespace(artifact_sha256=_MAP, artifact_id="map", nodes=[node],
                                  logical_tables=[SimpleNamespace(scope_id="table-scope")])
        baseline = SimpleNamespace(artifact_sha256=_BASELINE, covered_scope_ids=())
        request = document_map_jobs.SourceItemDocumentStartRequestV1(command_id="continue-map", expected_source_sha256=_SOURCE,
            expected_artifact_id="map", expected_document_map_sha256=_MAP)
        with (
            patch.object(native_structure_bridge, "get_native_structure_reference", return_value={"source_sha256": _SOURCE, "artifact_id": "map"}),
            patch.object(source_requirement_reference_bridge, "_load_effective_reference", return_value={"document_map": mapping, "baseline": baseline}),
            patch.object(source_requirement_jobs, "start_source_requirement_baseline", return_value={"job_id": "table"}),
            patch.object(source_item_visual, "image_node_table_scope_ids", return_value=["table-scope"]),
            patch.object(source_item_image_jobs, "start_source_item_images", return_value={"job_id": "image"}) as image,
        ):
            result = document_map_jobs.start_document_source_items(_PROJECT, _DOCUMENT, request, self.response)
        self.assertEqual(image.call_args.args[2].dependency_job_ids, ("table",))
        self.assertEqual(result["jobs"], [{"job_id": "table"}, {"job_id": "image"}])

    def test_review_evidence_tool_uses_frozen_initial_catalogue(self):
        root = self.container.settings.object_root / "review-tool"
        review = root / "review"
        catalog = review / "versions/initial/knowledge-catalog.json"
        catalog.parent.mkdir(parents=True)
        catalog.write_text('{"catalog_sha256":"frozen"}')
        host = review_loop._SavedBaselineToolHost(task_root=root, analysis_policy={"status": "AVAILABLE"}, workspace=review,
            plugin_root=Path(__file__).resolve().parents[2] / "plugins/reqpilot")
        self.assertIn("reqpilot_find_evidence", [spec.name for spec in host.specs()])
        with patch.object(review_loop, "lookup_frozen_evidence", return_value={"matches": []}) as lookup:
            self.assertTrue(host.invoke("reqpilot_find_evidence", {"query": "24 ms"})["success"])
            lookup.assert_called_once_with(catalog.resolve(), {"query": "24 ms"})
            catalog.write_text('{"catalog_sha256":"changed"}')
            self.assertFalse(host.invoke("reqpilot_find_evidence", {"query": "24 ms"})["success"])
            lookup.assert_called_once()

    def _run_imported(self, *, covered, fill_result=None):
        from reqpilotx_server.application.agent_workflow import native_structure_bridge, source_requirement_reference_bridge

        document_map = SimpleNamespace(artifact_sha256=_MAP, nodes=[], logical_tables=[SimpleNamespace(scope_id="table-scope")])
        baseline = SimpleNamespace(artifact_sha256=_BASELINE, covered_scope_ids=covered)
        request = continuation.SourceWorkflowContinueRequestV1(command_id="continue-map", expected_source_sha256=_SOURCE, expected_artifact_id="saved-map")
        with (
            patch.object(native_structure_bridge, "get_native_structure_reference", return_value={"source_sha256": _SOURCE, "artifact_id": "saved-map"}),
            patch.object(source_requirement_reference_bridge, "_load_effective_reference", return_value={"document_map": document_map, "baseline": baseline}),
            patch.object(continuation, "start_source_item_loop", return_value={"job_id": "review", "job_status": "PENDING"}) as start_review,
            patch.object(continuation, "start_document_source_items", return_value=fill_result or {"jobs": [{"job_id": "scope", "status": "PENDING"}]}) as fill_items,
        ):
            result = continuation.continue_source_workflow(_PROJECT, _DOCUMENT, request, self.response)
            with self.assertRaises(ApplicationError) as rejected:
                continuation.continue_source_workflow(_PROJECT, _DOCUMENT, request.model_copy(update={"expected_artifact_id": "other-map"}), self.response)
            self.assertEqual(rejected.exception.status_code, 409)
        return result, start_review, fill_items
