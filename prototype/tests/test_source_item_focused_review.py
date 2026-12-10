"""Scoped feedback keeps unrelated review scopes and their evidence stable."""

from argparse import Namespace
import json
import shutil
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from .runtime_isolation import activate_test_runtime
activate_test_runtime()

from reqpilotx_server.application.agent_workflow import source_item_loop_jobs as loops
from reqpilotx_server.application.agent_workflow import source_requirement_reference_bridge as reference
from reqpilotx_server.application.agent_workflow.source_item_classification_jobs import _carry_review_feedback


class FocusedReviewTests(TestCase):
    def setUp(self):
        from .test_source_document_stages import CompiledStagePairTests

        fixture = CompiledStagePairTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.root = fixture.root
        self.review = self.root / "review"
        imported = self.root / "import"
        shutil.copytree(fixture.workspace / "items-a", imported)
        from revision_tools import open_review

        open_review(Namespace(review_dir=self.review, baseline_dir=imported, source=fixture.source))
        self.records = fixture.items["a"]["records"]
        self.focus = self.records[1]
        self.other = self.records[2]
        (self.root / "controls.json").write_text('{"steering":[]}')
        self.host = loops._FocusedReviewToolHost(
            task_root=self.root, focus_ids=[self.focus["source_record_id"]],
            workspace=self.review, plugin_root=fixture.host.plugin_root, project_root=fixture.host.project_root,
        )

    def test_review_packet_selects_focus_and_other_sources_can_still_be_read(self):
        request = {"operation": "review-packet", "arguments": {}}
        returned = self.host.invoke("reqpilot_run", request)
        self.assertTrue(returned["success"])
        value = json.loads(returned["content_items"][0]["text"])
        self.assertEqual([r["source_record_id"] for r in value["records"]], [self.focus["source_record_id"]])
        request["arguments"]["source_item_id"] = [self.other["source_record_id"]]
        returned = self.host.invoke("reqpilot_run", request)
        self.assertTrue(returned["success"])
        value = json.loads(returned["content_items"][0]["text"])
        self.assertEqual([r["source_record_id"] for r in value["records"]], [self.other["source_record_id"]])

    def test_outside_candidate_is_refused_and_compiler_reports_actual_affected_scope(self):
        path = self.review / "candidate.json"
        request = {"operation": "review-revise", "arguments": {"input": path.name, "output_dir": "candidate"}}
        packet = json.loads((self.review / "workspace-manifest.json").read_bytes())
        choice = {"source_record_id": self.other["source_record_id"], "requirement_kinds": ["QUALITY"],
                  "confidence": 0.9, "decision_summary": "Synthetic local judgment.", "reason_codes": ["feedback_review"]}
        contents = {"schema_version": "reqpilot-review-revision/v1", "expected_review_sha256": packet["review_sha256"],
                    "expected_baseline_sha256": packet["current"]["baseline_sha256"],
                    "model_id": "synthetic-model", "decisions": [choice]}
        path.write_text(json.dumps(contents))
        rejected = self.host.invoke("reqpilot_run", request)
        self.assertFalse(rejected["success"])
        self.assertFalse((self.review / "candidate").exists())

        choice["source_record_id"] = self.focus["source_record_id"]
        path.write_text(json.dumps(contents))
        accepted = self.host.invoke("reqpilot_run", request)
        self.assertTrue(accepted["success"], accepted)
        successor = loops.SourceRequirementBaselineArtifactV1.model_validate(
            json.loads((self.review / "candidate/source-requirement-baseline.json").read_bytes()))
        diff = json.loads((self.review / "candidate/revision-diff.json").read_bytes())
        self.assertEqual(loops._revision_scope_ids(self.host.original, successor, diff), (f"text:{self.focus['node_id']}",))
        before, after = self.host.original.records[2], successor.records[2]
        self.assertEqual(before, after)

    def test_addressed_feedback_can_be_consumed_without_reissuing_baseline(self):
        basis = SimpleNamespace(source_sha256="a" * 64, artifact_id="baseline", document_map_artifact_sha256="b" * 64)
        payload = reference.SourceRequirementFeedbackRequestV1(
            command_id="feedback", expected_source_sha256=basis.source_sha256,
            expected_document_map_artifact_sha256=basis.document_map_artifact_sha256,
            expected_baseline_artifact_id="source-requirement-baseline-" + "a" * 32,
            source_record_id=self.focus["source_record_id"], message="Verify the source.",
        )
        with patch.object(reference, "_feedback_path", return_value=self.root / "feedback.jsonl"):
            saved = reference._append_feedback(project_id="project", document_id="document",
                source_sha256=basis.source_sha256, document_map_artifact_sha256=basis.document_map_artifact_sha256,
                baseline_artifact_id=basis.artifact_id, payload=payload)
            fid = saved["feedback_id"]
            head = {"feedback": [{"status": "ADDRESSED", "rationale": "Existing source-bound feedback " + fid}]}
            addressed = loops._addressed_application_feedback({"feedback_ids": [fid]}, head)
            for _ in range(2):
                _carry_review_feedback("project", "document", basis, basis, addressed)
            current = reference._read_feedbacks(source_sha256=basis.source_sha256, baseline_artifact_id=basis.artifact_id)
            self.assertEqual([(item["feedback_id"], item["status"]) for item in current], [(fid, "CONSUMED")])
            self.assertEqual(len((self.root / "feedback.jsonl").read_text().splitlines()), 2)
