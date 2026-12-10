"""A continued workbench baseline advances without a model publish tool call."""

from argparse import Namespace
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from .runtime_isolation import activate_test_runtime
activate_test_runtime()

from reqpilotx_server.application.agent_workflow import source_document_reasoning, source_item_loop_jobs as loops


ROOT = Path(__file__).resolve().parents[2]
PLUGIN = ROOT / "plugins/reqpilot"


def _tool(_root, operation, **kwargs):
    command = [sys.executable, str(PLUGIN / "scripts/reqpilot.py"), "--project-root", str(ROOT), operation]
    for name, value in kwargs.items():
        if value is not None:
            for item in value if isinstance(value, tuple) else (value,):
                command.extend(("--" + name.replace("_", "-"), str(item)))
    process = subprocess.run(command, capture_output=True, text=True)
    if process.returncode:
        raise ValueError(process.stderr or process.stdout)
    return json.loads(process.stdout)


class SavedBaselineHostReasoningTests(TestCase):
    def test_continued_pdf_keeps_baseline_and_saves_exact_workbook(self):
        import pymupdf
        from reqpilotx.application.fast_source_capture import capture_fast_source
        from openpyxl import load_workbook
        from .test_plugin_workbench import artifact_tools, write

        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "synthetic.pdf"
            title, sentence = "Synthetic submission terms", "The supplier shall submit the drawing before approval."
            with pymupdf.open() as document:
                page = document.new_page()
                page.insert_text((35, 60), title)
                page.insert_text((35, 125), sentence)
                document.save(source)
            capture_fast_source(source, output_dir=root / "capture")
            captured = loops._read(root / "capture/source_ir.json")
            source_sha256 = captured["source_sha256"]
            by_text = {node["raw_text"]: node["source_node_id"] for node in captured["nodes"]}
            map_input, items_input = root / "map-input.json", root / "items-input.json"
            write(map_input, {"schema_version": "reqpilot-map-decisions/v1", "source_sha256": source_sha256,
                "nodes": [{"node_id": "root", "parent_id": None, "kind": "DOCUMENT", "label": "", "title": title,
                    "title_source_ids": [by_text[title]], "content_source_ids": [by_text[sentence]]}],
                "logical_tables": []})
            artifact_tools.compile_map(Namespace(source=source, source_ir=root / "capture/source_ir.json",
                input=map_input, output_dir=root / "map"))
            write(items_input, {"schema_version": "reqpilot-item-decisions/v1", "retain_map_structure": True,
                "text_decisions": [{"scope_id": "text:root", "items": [{"label": "Submission", "source_form": "PARAGRAPH",
                    "requirementness": "REQUIREMENT", "requirement_kinds": ["PROJECT"],
                    "text_spans": [{"content_ref": 1}], "confidence": 0.9,
                    "decision_summary": "Requires supplier drawing submission.", "reason_codes": ["deliverable"]}]}]})
            imported = root / "import"
            artifact_tools.compile_items(Namespace(map_dir=root / "map", input=items_input,
                baseline_dir=None, output_dir=imported))
            policy = {"source_sha256": source_sha256, "status": "SKIPPED", "reason": "NO_INTERNAL_EVIDENCE"}
            catalog = {"schema_version": "project-knowledge-facts/v1", "project_id": "p", "knowledge_base_version": "none",
                       "documents": [], "evidence_catalog": {}, "gaps": []}
            catalog["catalog_sha256"] = loops.canonical_json_sha256(catalog)
            write(imported / "knowledge-catalog.json", catalog)
            write(imported / "analysis-policy.json", policy)
            _tool(root, "review-open", review_dir=root / "review", source=source, baseline_dir=imported)
            write(root / "controls.json", {"steering": []})
            host = loops._SavedBaselineToolHost(task_root=root, workspace=root / "review",
                                              plugin_root=PLUGIN, analysis_policy=policy)
            head, baseline_dir = loops._saved_baseline_for_reasoning(host)
            baseline = loops.SourceRequirementBaselineArtifactV1.model_validate(
                loops._read(baseline_dir / "source-requirement-baseline.json"))
            map_sha256 = baseline.document_map_artifact_sha256
            meta = {"task_id": "synthetic", "request": {"full_workflow": True}, "project_id": "p", "document_id": "d",
                "source_sha256": source_sha256, "document_map_sha256": map_sha256,
                "knowledge_catalog_sha256": catalog["catalog_sha256"], "analysis_policy": policy}
            job = SimpleNamespace(payload={"baseline_sha256": baseline.artifact_sha256, "goal": "Complete the saved document."})
            context = Mock()
            context.cancellation_requested.return_value = False
            result = SimpleNamespace(runtime_thread_id="synthetic-stage-thread", runtime_turn_id="synthetic-stage-turn",
                response_sha256="a" * 64, tool_receipt_sha256="b" * 64, tool_activity_summary={},
                structured_output={"decisions": [{"source_item_id": baseline.records[0].source_record_id,
                    "action": "KEEP", "logic": "SINGLE", "reason": "One submission condition.",
                    "children": [], "context_quotes": []}]})
            driver = Mock()
            with (
                patch.object(source_document_reasoning, "_candidate", return_value=result) as model,
                patch.object(loops, "_portable", side_effect=_tool),
                patch.object(loops, "_source_context", return_value=(None, {"baseline": baseline}, None, None)),
                patch.object(loops, "_write_private", return_value={"object_sha256": "c" * 64}),
                patch.object(loops, "_carry_review_feedback"),
            ):
                published = loops._finish_saved_baseline(SimpleNamespace(), root, meta, job, context, host, driver,
                                                        head, baseline_dir)
            model.assert_called_once()
            driver.run.assert_not_called()
            self.assertTrue(published["application_saved"])
            self.assertEqual(published["workflow"]["analysis_state"], "SKIPPED")
            self.assertTrue(published["workflow"]["complete"])
            self.assertEqual(published["baseline_sha256"], baseline.artifact_sha256)
            verified = loops._read(host.workspace / "workspace-manifest.json")
            book_path = host.workspace / verified["delivery"]["path"] / "matrix.xlsx"
            book = load_workbook(book_path, read_only=True)
            try:
                self.assertEqual(book["_ReqPilotXMeta"]["B3"].value, baseline.artifact_sha256)
            finally:
                book.close()
