"""The full-PDF worker finishes a verified draft from saved source items."""

from contextlib import ExitStack
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from .runtime_isolation import activate_test_runtime

activate_test_runtime()

from openpyxl import load_workbook

from reqpilotx_server.adapters.agents.provider_tool_loop import ProviderToolLoopDriver, TRANSPORT_KIND
from reqpilotx_server.application.agent_workflow import source_document_loop_jobs as jobs
from reqpilotx_server.application.agent_workflow.native_source_graph import validate_native_source_graph
from reqpilotx_server.application.agent_workflow.source_document_stages import analysis_policy, stage_index


ROOT = Path(__file__).resolve().parents[2]
PLUGIN = ROOT / "plugins/reqpilot"


class SourceDocumentReasoningTests(unittest.TestCase):
    def _run_portable(self, root, operation, **arguments):
        command = [sys.executable, str(PLUGIN / "scripts/reqpilot.py"), "--project-root", str(ROOT), operation]
        for key, value in arguments.items():
            if value is not None:
                for item in value if isinstance(value, (tuple, list)) else (value,):
                    command.extend(("--" + key.replace("_", "-"), str(item)))
        result = subprocess.run(command, cwd=root, capture_output=True, text=True, check=False)
        if result.returncode:
            raise ValueError(result.stderr or result.stdout)
        return json.loads(result.stdout)

    def _fixture(self, root, *, use_evidence, incomplete_map=False):
        from .test_plugin_workbench import item_decisions, make_fixture, write

        workspace = root / "workspace"
        workspace.mkdir()
        source, _, map_input = make_fixture(workspace / "fixture")
        if incomplete_map:
            map_input["nodes"][1]["content_source_ids"] = []
        original_sha = hashlib.sha256(source.read_bytes()).hexdigest()
        catalog_dir = workspace / "knowledge"
        if use_evidence:
            proof = workspace / "synthetic-test-report.txt"
            proof.write_text("Synthetic test only: the valve opened in 28 ms and closed in 35 ms at 12 V and 23 C.")
            registration = workspace / "evidence-registration-input.json"
            write(registration, {"schema_version": "reqpilot-evidence-input/v1", "project_id": "p",
                "knowledge_base_version": 1, "declaration": {"origin": "HOST_REGISTERED", "reference": "Synthetic"},
                "documents": [{"source_path": proof.name, "record": {
                    "id": "figment-1", "project_id": "p", "file_name": proof.name,
                    "source_sha256": hashlib.sha256(proof.read_bytes()).hexdigest(), "doc_version": "1",
                    "doc_type": "CASE", "status": "ACTIVE", "authority": "INTERNAL_CONTROLLED",
                    "claim_role": "TEST_RESULT"}}]})
            self._run_portable(workspace, "register-evidence", input=registration, output_dir=catalog_dir)
        else:
            catalog_dir.mkdir()
            write(catalog_dir / "knowledge-catalog.json", {"documents": [], "evidence_catalog": {}})
        catalog = json.loads((catalog_dir / "knowledge-catalog.json").read_bytes())
        goal = "Process this synthetic document and explicitly decide KEEP or SPLIT for its requirements."
        meta = {"source_sha256": original_sha, "workflow_version": 3, "task_id": "synthetic-source-task",
            "job_kind": jobs.EXTRACTION_JOB_KIND, "project_id": "p", "document_id": "d",
            "request": {"full_workflow": True, "goal": goal}, "origin": "USER_REQUEST",
            "analysis_policy": analysis_policy(catalog), "plugin_bundle_sha256": "a" * 64,
            "runtime_kind": TRANSPORT_KIND, "latest_job_id": "job"}
        meta["source_path"] = str(source.relative_to(workspace))
        write(root / "task.json", meta)
        write(root / "controls.json", {"steering": [{"command_id": "start", "text": goal,
            "origin": "USER_REQUEST", "source_item_ids": [], "status": "INCLUDED_IN_GOAL"}]})
        host = jobs.SourceDocumentToolHost(task_root=root, meta=meta, workspace=workspace,
                                           plugin_root=PLUGIN, project_root=ROOT)

        def tool(name, **arguments):
            result = host.invoke(name, arguments)
            self.assertTrue(result["success"], result)
            return json.loads(result["content_items"][0]["text"])

        def compile_(operation, **arguments):
            return tool("reqpilot_run", operation=operation, arguments=arguments)

        tool("reqpilot_inspect_parser")
        compile_("capture", source=meta["source_path"], output_dir="capture")
        tool("reqpilot_audit_source_ir", source_ir="capture/source_ir.json")
        write(workspace / "map-input.json", map_input)
        compile_("compile-map", source_ir="capture/source_ir.json", input="map-input.json", output_dir="map")
        write(workspace / "items-input.json", item_decisions(workspace / "map"))
        compile_("compile-items", map_dir="map", input="items-input.json", output_dir="items")
        if not incomplete_map:
            from reqpilotx.application.agent_workflow.source_item_visual import build_source_item_image_scope_packet
            from reqpilotx.application.agent_workflow.source_requirement_baseline import (
                DocumentMapArtifactV1,
                SourceRequirementBaselineArtifactV1,
            )

            self.assertIsNone(jobs._source_completion_baseline(host, stage_index(root)))
            document_map = DocumentMapArtifactV1.model_validate_json((workspace / "map/document-map.json").read_bytes())
            baseline = SourceRequirementBaselineArtifactV1.model_validate_json(
                (workspace / "items/source-requirement-baseline.json").read_bytes())
            packet = build_source_item_image_scope_packet(document_map, node_id="s6", baseline=baseline,
                table_previews=json.loads((workspace / "map/table-previews.json").read_bytes()))
            images = [{"item_key": f"dimension-{index}", "display_label": "Dimension",
                       "image_anchor_ids": [item["anchor_id"]], "requirementness": "REQUIREMENT",
                       "requirement_kinds": ["QUALITY"], "confidence": .99,
                       "decision_summary": "The visible dimension identifies a required physical limit.",
                       "reason_codes": ["normative_drawing"], "visual_interpretation": "Original dimension label."}
                      for index, item in enumerate(packet["images"])]
            write(workspace / "images-input.json", {"schema_version": "reqpilot-image-decisions/v1",
                "source_sha256": original_sha, "document_map_artifact_sha256": document_map.artifact_sha256,
                "scopes": [{"node_id": "s6", "packet_sha256": packet["packet_sha256"], "items": images}]})
            compile_("compile-images", map_dir="map", baseline_dir="items", input="images-input.json", output_dir="images")
        return host, meta

    def _driver(self, calls):
        class Completions:
            def create(self, **kwargs):
                request = json.loads(kwargs["messages"][1]["content"])
                mode = request["execution_mode"]
                calls.append(mode)
                objects = [request["files"][name] for name in request["files"]["batch.json"]["record_files"]]
                if mode == "SOURCE_DOCUMENT_DECOMPOSITION":
                    decisions = []
                    for parent in objects:
                        split = parent["requirement_display_id"] == "REQ-0001"
                        children = [{"text": line, "derivation_type": "VERBATIM_SPAN",
                            "requirement_kinds": ["QUALITY"],
                            "source_quotes": [{"segment_index": part["segment_index"], "quote": line}]}
                            for part in parent["segments"] for line in part["text"].splitlines()] if split else []
                        decisions.append({"source_item_id": parent["source_item_id"], "action": "SPLIT" if split else "KEEP",
                            "reason": "Opening and closing limits are independently verifiable." if split else "Preserve this complete original item.",
                            "logic": "ALL_OF", "children": children, "context_quotes": []})
                else:
                    decisions = []
                    for payload in objects:
                        unit = payload["unit"]
                        proof = payload["registered_evidence"][0]
                        if unit["requirement_display_id"].startswith("REQ-0001-"):
                            decisions.append({"unit_id": unit["unit_id"], "decision": "COMPLIANT",
                                "reason": "The synthetic opening and closing results meet both specified limits.",
                                "evidence": [{"fact_id": proof["fact_id"], "quote": proof["quote"]}],
                                "clarification_question": ""})
                        else:
                            decisions.append({"unit_id": unit["unit_id"], "decision": "PENDING_EVIDENCE",
                                "reason": "This report does not cover the requested requirement.", "evidence": [],
                                "clarification_question": "Provide a matching internal verification record."})
                return {"model": "synthetic-model", "choices": [
                    {"message": {"content": json.dumps({"decisions": decisions})}, "finish_reason": "stop"},
                ]}

        class Client:
            chat = SimpleNamespace(completions=Completions())

            def with_options(self, **kwargs):
                return self

        return ProviderToolLoopDriver("opencode-go", "synthetic-model", Client)

    def test_worker_continues_to_verified_xlsx_with_or_without_frozen_knowledge(self):
        for use_evidence in (False, True):
            with self.subTest(use_evidence=use_evidence), TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                host, meta = self._fixture(root, use_evidence=use_evidence)
                if use_evidence:
                    response = host.invoke("reqpilot_run", {"operation": "review-open",
                        "arguments": {"baseline_dir": "images", "source": meta["source_path"]}})
                    self.assertTrue(response["success"], response)
                    self.assertFalse((host.review_dir / "versions/initial/source-item-decomposition.json").exists())
                calls, written = [], {}
                context = Mock()
                context.cancellation_requested.return_value = False
                driver = self._driver(calls)
                container = SimpleNamespace(settings=SimpleNamespace(agent_provider="opencode-go"))
                job = SimpleNamespace(job_id="job", aggregate_id="d", payload={
                    "project_id": "p", "task_id": meta["task_id"], "application_entrypoint": jobs.ENTRYPOINT,
                    "phase": "INITIAL_SOURCE", "goal": meta["request"]["goal"], "origin": "USER_REQUEST",
                })

                def persist(_container, *, stage, value, **attributes):
                    written[stage] = value
                    return {"object_id": stage}

                with ExitStack() as stack:
                    stack.enter_context(patch.object(jobs, "_raw_existing", return_value=(container, root, meta)))
                    stack.enter_context(patch.object(jobs, "_portable", side_effect=self._run_portable))
                    stack.enter_context(patch.object(jobs, "SourceDocumentToolHost", return_value=host))
                    stack.enter_context(patch.object(jobs, "build_provider_tool_loop_driver", return_value=driver))
                    stack.enter_context(patch.object(jobs, "_write_private", side_effect=persist))
                    stack.enter_context(patch.object(jobs, "_require_project_document", return_value={}))
                    stack.enter_context(patch.object(jobs, "_document_source_sha256", return_value=meta["source_sha256"]))
                    stack.enter_context(patch("reqpilotx_server.application.agent_workflow.native_loop_capabilities.native_loop_plugin_for_job",
                                              return_value=PLUGIN))
                    stack.enter_context(patch("reqpilotx_server.application.agent_workflow.source_item_manual_publication.attach_manual_publication_contexts"))
                    result = jobs.run_durable_source_document_loop(job, context)
                    if use_evidence:
                        before_resume = list(calls)
                        resumed = jobs.run_durable_source_document_loop(job, context)
                        self.assertEqual(resumed["status"], "SOURCE_GRAPH_READY")
                        self.assertEqual(resumed["delivery_receipt"], result["delivery_receipt"])
                        self.assertEqual(calls, before_resume)
                self.assertEqual(result["status"], "SOURCE_GRAPH_READY")
                graph = written["native-source-graph"]
                validate_native_source_graph(graph)
                self.assertEqual(graph["runtime_receipt"]["status"], "CHECKPOINT")
                self.assertEqual(graph["host_verification"]["review"]["feedback"], [])
                self.assertEqual(result["workflow"]["analysis_state"], "COMPLETE" if use_evidence else "SKIPPED")
                self.assertEqual(result["workflow"]["analysis_skip_reason"], None if use_evidence else "NO_INTERNAL_EVIDENCE")
                self.assertEqual(result["workflow"]["remaining_source_scopes"], 0)
                image_ids = [record["source_record_id"] for record in graph["baseline"]["records"] if record.get("image_bindings")]
                self.assertTrue(image_ids)
                self.assertTrue(all(graph["decomposition"]["dispositions"][sid]["action"] == "KEEP" for sid in image_ids))
                self.assertEqual(sum(len(children) for children in graph["decomposition"]["records"].values()), 2)
                self.assertIn("SOURCE_DOCUMENT_DECOMPOSITION", calls)
                self.assertEqual("SOURCE_DOCUMENT_ASSESSMENT" in calls, use_evidence)
                review = root / "workspace/review"
                head = json.loads((review / "workspace-manifest.json").read_bytes())
                workbook_path = review / head["delivery"]["path"] / "matrix.xlsx"
                self.assertEqual(hashlib.sha256(workbook_path.read_bytes()).hexdigest(), result["delivery_receipt"]["xlsx_sha256"])
                workbook = load_workbook(workbook_path, read_only=True)
                try:
                    self.assertEqual(workbook["_ReqPilotXMeta"]["B3"].value, result["baseline_sha256"])
                finally:
                    workbook.close()
                if use_evidence:
                    records = list(graph["assessments"]["records"].values())
                    self.assertTrue(any(record["decision"] == "COMPLIANT" and record["evidence"] for record in records))
                    self.assertTrue(any(record["decision"] == "PENDING_EVIDENCE" for record in records))

    def test_partial_structure_cannot_select_host_completion(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            host, _ = self._fixture(root, use_evidence=False, incomplete_map=True)
            self.assertIsNone(jobs._source_completion_baseline(host, stage_index(root)))
