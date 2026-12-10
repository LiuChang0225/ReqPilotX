from .runtime_isolation import activate_test_runtime

activate_test_runtime()

from argparse import Namespace
import hashlib
from importlib.util import find_spec
from io import BytesIO
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from PIL import Image, ImageDraw, ImageFont
import pymupdf

from reqpilotx.application.fast_source_capture import capture_fast_source
from reqpilotx.domain.extraction.source_ir import SourceIRSnapshot
from reqpilotx_server.application.agent_workflow.source_document_loop_jobs import _verified_capture_chain
from reqpilotx_server.application.agent_workflow.source_ir_audit import audit_source_ir, source_ir_audit_receipt_path
from reqpilotx_server.application.agent_workflow.source_parser_plan import inspect_source_parser
from reqpilotx_server.application.agent_workflow.source_pipeline import source_pipeline_outcome


def _source(path, *, include_drawing=True):
    page_image = Image.new("RGB", (800, 400), "white")
    pen = ImageDraw.Draw(page_image)
    font = ImageFont.load_default(size=34)
    pen.text((40, 65), "Valve shall open within 30 ms.", fill="black", font=font)
    for y in (180, 265, 350):
        pen.line((70, y, 680, y), fill="black", width=4)
    for x in (70, 360, 680):
        pen.line((x, 180, x, 350), fill="black", width=4)
    for position, text in (((130, 200), "Metric"), ((415, 200), "Limit"), ((130, 285), "Open"), ((415, 285), "30")):
        pen.text(position, text, fill="black", font=font)
    buffer = BytesIO()
    page_image.save(buffer, format="PNG")
    with pymupdf.open() as pdf:
        pdf.new_page(width=400, height=200).insert_text((30, 50), "Digital original")
        scan = pdf.new_page(width=400, height=200)
        scan.insert_image(scan.rect, stream=buffer.getvalue())
        if include_drawing:
            pdf.new_page(width=400, height=200).draw_line((20, 40), (130, 90))
        pdf.save(path)
    return hashlib.sha256(path.read_bytes()).hexdigest()


class SourcePipelineTests(TestCase):
    def test_page_profile_uses_pdf_marks_and_preserves_source_identity(self):
        with TemporaryDirectory() as raw:
            source = Path(raw) / "synthetic.pdf"
            digest = _source(source)
            plan = inspect_source_parser(source, digest, operations={"capture", "capture-pdf-text"})
            self.assertEqual(plan["source_sha256"], digest)
            self.assertEqual(plan["initial_capture"], "capture")
            self.assertEqual([(page["kind"], page["follow_up"]) for page in plan["pages"]], [
                ("NATIVE_TEXT", None), ("SCAN", "reqpilot_read"), ("DRAWING", "capture-pdf-text"),
            ])

    def test_ocr_extension_replays_into_the_verified_source_chain(self):
        self._check_ocr_extension(include_table=False)

    def test_scanned_table_cell_correction_replays_into_the_verified_source_chain(self):
        if not all(find_spec(name) is not None for name in ("cv2", "numpy")):
            self.skipTest("OpenCV optional table dependency unavailable")
        self._check_ocr_extension(include_table=True)

    def _check_ocr_extension(self, *, include_table):
        binary = shutil.which("tesseract")
        if not binary:
            self.skipTest("Local Tesseract is unavailable")
        languages = subprocess.run([binary, "--list-langs"], capture_output=True, text=True, check=True).stdout.splitlines()
        if not {"eng", "chi_sim"}.issubset(languages):
            self.skipTest("The portable OCR profile requires eng and chi_sim")
        scripts = Path(__file__).resolve().parents[2] / "plugins/reqpilot/scripts"
        sys.path.insert(0, str(scripts))
        try:
            from artifact_tools import compile_map
            from visual_source_tools import read_pdf_visual, revise_visual_text
        finally:
            sys.path.remove(str(scripts))
        with TemporaryDirectory() as raw:
            root = Path(raw)
            workspace = root / "workspace"
            workspace.mkdir()
            source = workspace / "synthetic.pdf"
            digest = _source(source, include_drawing=False)
            operations = {"capture", "read-pdf-visual", "capture-pdf-text"}
            plan = inspect_source_parser(source, digest, operations=operations)
            capture = workspace / "native"
            capture_fast_source(source, output_dir=capture, expected_sha256=digest, include_structure=False)
            before = audit_source_ir(source, capture / "source_ir.json", plan, operations=operations, comparison_page=1)
            self.assertIn(2, before["unreadable_pages"])
            self.assertIn("Digital original", before["comparison"]["alternative_excerpt"])
            output = workspace / "ocr"
            parameters = None
            if include_table:
                self.assertTrue(plan["table_ocr_available"])
                parameters = workspace / "table-regions.json"
                parameters.write_text(json.dumps({"table_regions": [
                    {"page": 2, "bbox": [30, 85, 345, 180], "header_row_count": 1},
                ]}))
            sys.path.insert(0, str(scripts))
            try:
                from reqpilotx.adapters.documents.tesseract_reading import read_page

                def wrong_ocr(*args, **kwargs):
                    snapshot, context = read_page(*args, **kwargs)
                    first, *rest = snapshot.observations
                    first = first.model_copy(update={"raw_text": "Valve shall open within 80 ms."})
                    observations = [first]
                    for observation in rest:
                        table = observation.layout_table
                        if table:
                            cells = tuple(cell.model_copy(update={"raw_text": "80"})
                                          if (cell.row, cell.column) == (1, 1) else cell for cell in table.cells)
                            observation = observation.model_copy(update={"layout_table": table.model_copy(update={"cells": cells})})
                        observations.append(observation)
                    return snapshot.model_copy(update={"observations": tuple(observations)}), context

                with patch("reqpilotx.adapters.documents.tesseract_reading.read_page", side_effect=wrong_ocr):
                    result = read_pdf_visual(Namespace(source=source, source_ir=capture / "source_ir.json",
                        output_dir=output, input=parameters, page=[2]))
                changes = [
                    {"ref": result["refs"][0]["ref"], "text": "Valve shall open within 30 ms.", "reason": "Value checked against the original scan."},
                ]
                if include_table:
                    self.assertEqual(result["pages"][0]["diagnostics"], [])
                    table_ref = next(item["ref"] for item in result["refs"] if item["kind"] == "table")
                    changes.append({"ref": table_ref, "cells": [{"row": 1, "column": 1, "text": "30"}],
                                    "reason": "Cell checked against the original scan."})
                correction = workspace / "correction.json"
                correction.write_text(json.dumps({"changes": changes}))
                corrected = workspace / "corrected"
                revision = revise_visual_text(Namespace(source=source, source_ir=output / "source_ir.json",
                    output_dir=corrected, input=correction))
            finally:
                sys.path.remove(str(scripts))
            self.assertGreater(result["appended_node_count"], 0)
            producers = [
                {"operation": "capture", "arguments": {"source": source.name, "output_dir": "native"}},
                {"operation": "read-pdf-visual", "arguments": {"source": source.name, "source_ir": "native/source_ir.json", "output_dir": "ocr"}},
            ]
            base, chain = _verified_capture_chain(root, producers, output / "source_ir.json", source)
            self.assertEqual(base, capture.resolve())
            self.assertEqual([item["operation"] for item in chain], ["capture", "read-pdf-visual"])
            corrected_path = corrected / "source_ir.json"
            after = audit_source_ir(source, corrected_path, plan, operations=operations)
            self.assertNotIn(2, after["unreadable_pages"])
            self.assertIn(2, after["native_visual_gap_pages"])
            self.assertIn(2, after["pages_with_visual_body_evidence"])
            self.assertIn("80 ms", corrected_path.read_text())  # Preserve the raw, wrong observation.
            self.assertIn("30 ms", corrected_path.read_text())
            corrected_ir = SourceIRSnapshot.model_validate_json(corrected_path.read_bytes())
            if include_table:
                tables = [node.table_payload for node in corrected_ir.nodes if node.table_payload]
                cells = [(table.row_count, table.column_count, cell.raw_text) for table in tables
                         for cell in table.cells if (cell.row, cell.column) == (1, 1)]
                self.assertEqual(cells, [(2, 2, "80"), (2, 2, "30")])
            self.assertNotEqual(source_ir_audit_receipt_path(root, output / "source_ir.json"),
                                source_ir_audit_receipt_path(root, corrected_path))

            map_input = workspace / "map-input.json"
            title = next(node for node in corrected_ir.nodes if node.raw_text == "Digital original")
            corrected_refs = {entry["kind"]: entry["source_node_id"] for entry in revision["refs"]}
            decisions = {"schema_version": "reqpilot-map-decisions/v1", "source_sha256": digest,
                "nodes": [{"node_id": "main", "parent_id": None, "kind": "DOCUMENT", "title": title.raw_text,
                           "label": "", "title_source_ids": [title.source_node_id],
                           "content_source_ids": [corrected_refs["paragraph"]]}]}
            if include_table:
                decisions["logical_tables"] = [{"scope_id": "spec", "owner_node_id": "main", "title": "Limits",
                    "role": "TEST_MATRIX", "fragments": [{"source_node_id": corrected_refs["table"], "row_range": [0, 2]}]}]
            map_input.write_text(json.dumps(decisions))
            map_dir = workspace / "map"
            sys.path.insert(0, str(scripts))
            try:
                compile_map(Namespace(source=source, source_ir=corrected_path, output_dir=map_dir, input=map_input))
            finally:
                sys.path.remove(str(scripts))
            compiled_map = json.loads((map_dir / "document-map.json").read_text())
            self.assertIn("Valve shall open within 30 ms.", [entry["text"] for entry in compiled_map["nodes"][0]["source_content"]])
            self.assertEqual(source_ir_audit_receipt_path(root, map_dir / "map-source-ir.json"),
                             source_ir_audit_receipt_path(root, corrected_path))

            adopted = {title.source_node_id, *corrected_refs.values()}
            decisions["nodes"][0]["content_source_ids"].extend(
                node.source_node_id for node in corrected_ir.nodes if node.kind.value == "image")
            adopted.update(decisions["nodes"][0]["content_source_ids"])
            decisions["source_dispositions"] = [
                {"source_node_id": node.source_node_id, "disposition": "DUPLICATE_CAPTURE" if node.visual_text_ref else "NON_BUSINESS",
                 "reason": "Fixture retains the corrected observation and the actual scan image."}
                for node in corrected_ir.nodes if node.source_node_id not in adopted
            ]
            decisions["reviewed_visual_pages"] = [2]
            map_input.write_text(json.dumps(decisions))
            sys.path.insert(0, str(scripts))
            try:
                result_map = workspace / "reviewed-map"
                compile_map(Namespace(source=source, source_ir=corrected_path, output_dir=result_map, input=map_input))
                receipt = json.loads((result_map / "map-compilation-receipt.json").read_bytes())
                self.assertEqual(receipt["capture_status"], "PARTIAL")
                self.assertEqual(receipt["evidence_state"], "SUFFICIENT", receipt)
                self.assertEqual(receipt["reviewed_visual_pages"], [2])
                self.assertTrue(receipt["capture_diagnostics"])
                self.assertEqual(receipt["remaining_capture_diagnostics"], [])

                decisions["reviewed_visual_pages"] = [3]
                map_input.write_text(json.dumps(decisions))
                with self.assertRaisesRegex(ValueError, "adopted nonempty OCR body or table evidence"):
                    compile_map(Namespace(source=source, source_ir=corrected_path, output_dir=workspace / "invalid-map", input=map_input))
            finally:
                sys.path.remove(str(scripts))

            producers.append({"operation": "revise-visual-text", "arguments": {"source": source.name,
                "source_ir": "ocr/source_ir.json", "input": correction.name, "output_dir": "corrected"}})

            def replay(_root, operation, **kwargs):
                self.assertEqual(operation, "revise-visual-text")
                sys.path.insert(0, str(scripts))
                try:
                    return revise_visual_text(Namespace(**kwargs))
                finally:
                    sys.path.remove(str(scripts))

            with patch("reqpilotx_server.application.agent_workflow.source_document_loop_jobs._portable", side_effect=replay):
                _, chain = _verified_capture_chain(root, producers, corrected_path, source)
            self.assertEqual([item["operation"] for item in chain], ["capture", "read-pdf-visual", "revise-visual-text"])
            (output / "page-0002.png").write_bytes(b"altered")
            with self.assertRaisesRegex(ValueError, "source page image changed"):
                _verified_capture_chain(root, producers, output / "source_ir.json", source)

    def test_completion_distinguishes_missing_work_from_explicit_no_evidence(self):
        baseline = {"records": [{"source_record_id": "SRC-01", "requirementness": "REQUIREMENT"}]}
        args = {"baseline": baseline, "remaining_scopes": [], "analysis_policy": {"status": "AVAILABLE"}}
        outcome = source_pipeline_outcome(**args, decomposition=None, assessments=None)
        self.assertEqual(outcome["phase"], "DECOMPOSITION")
        reviewed = {"review_scope": {"decided_source_item_ids": ["SRC-01"]}}
        self.assertEqual(source_pipeline_outcome(**args, decomposition=reviewed, assessments=None)["phase"], "ASSESSMENT")
        outcome = source_pipeline_outcome(baseline=baseline, remaining_scopes=[], decomposition=reviewed,
            assessments=None, analysis_policy={"status": "SKIPPED", "reason": "NO_INTERNAL_EVIDENCE"})
        self.assertTrue(outcome["complete"])
        self.assertEqual(outcome["analysis_skip_reason"], "NO_INTERNAL_EVIDENCE")
