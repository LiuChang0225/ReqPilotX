"""Synthetic regression cases. Customer-specific references stay outside this suite."""

import csv
import json
from pathlib import Path
import runpy
from tempfile import TemporaryDirectory
from unittest import TestCase

CHECK = runpy.run_path(
    str(Path(__file__).resolve().parents[2] / "scripts/check_program_accuracy.py")
)
metrics = CHECK["metrics"]
align = CHECK["align"]


def card(index, status="complete", kind="requirement"):
    return {
        "id": f"R{index}",
        "type": kind,
        "page": 1,
        "section": "2",
        "source_ids": [f"source-{index}"] if status != "missing" else [],
        "status": status,
        "tags": [],
        "reason": "accepted",
    }


def fixture():
    box = [2, 4, 10, 8]
    item = dict(
        id="source-0", page=1, box=box, text="Report interval 6 min.", references=[]
    )
    program = dict(sha256="pdf-hash", pages=1, version="test/v1", items=[item])
    refs = [
        dict(
            id="R0",
            page=1,
            sha256="pdf-hash",
            verdict="应提",
            anchors=[dict(page=1, box=box)],
        )
    ]
    review = dict(
        key="D01",
        sha256="pdf-hash",
        pages=1,
        version="test/v1",
        snapshot=CHECK["fingerprint"](program),
        checks=[card(0)],
    )
    return program, refs, review


def annotated(count=1):
    program, refs, review = fixture()
    doc = program["items"][0]
    program["items"] = [dict(doc, id=f"source-{i}") for i in range(count)]
    review["snapshot"] = CHECK["fingerprint"](program)
    reference = dict(
        sha256="pdf-hash",
        pages=1,
        scope="full",
        units=[
            dict(
                id=f"S{i}", kind="正文", section="2", page=1, anchors=refs[0]["anchors"]
            )
            for i in range(count)
        ],
    )
    review["source_checks"] = [
        dict(
            id=f"S{i}",
            restored=True,
            segmented=True,
            source_ids=[f"source-{i}"],
            reason="ok",
        )
        for i in range(count)
    ]
    return program, refs, review, reference


class SourceAuditTest(TestCase):
    def test_legacy_requirements_and_model_outputs_cannot_decide_either_threshold(self):
        data, refs, review, ref = annotated()
        review["checks"][0].update(status="partial", tags=["误合"])
        for predicted in (None, [], ["source-0"]):
            review["predictions"] = predicted
            s = align(data, refs, review, ref)["summary"]
            self.assertEqual(s["gate"], "met")
            self.assertEqual(s["recall"], 0)
            self.assertEqual(s["source"]["restoration"], 1)
        review["source_checks"][0]["restored"] = False
        review["checks"] = [card(0)]
        s = align(data, refs, review, ref)["summary"]
        self.assertEqual(s["gate"], "below_target")
        self.assertEqual(s["source"]["split_recall"], 1)
        self.assertEqual(s["source"]["restoration"], 0)

    def test_full_source_only_gate_at_threshold_and_extra_output(self):
        data, _, review, ref = annotated(20)
        review["checks"] = []
        review["source_checks"][0]["segmented"] = False
        s = align(data, [], review, ref)["summary"]
        self.assertEqual(s["gate"], "met")
        self.assertEqual(s["source"]["split_precision"], 0.95)
        data["items"].append(dict(data["items"][0], id="duplicate"))
        review["snapshot"] = CHECK["fingerprint"](data)
        result = align(data, [], review, ref)
        self.assertEqual(result["summary"]["gate"], "below_target")
        self.assertEqual(result["summary"]["source"]["split_precision"], 19 / 21)
        self.assertEqual(result["checks"][-1]["tags"], ["多提"])

    def test_incomplete_changed_and_missing_references_cannot_reuse_scores(self):
        data, refs, review, ref = annotated()
        review["source_checks"][0]["restored"] = None
        result = align(data, refs, review, ref)
        self.assertEqual(result["summary"]["gate"], "pending_review")
        self.assertIsNone(result["summary"]["source"]["restoration"])
        with self.assertRaises(ValueError):
            align(data, refs, review)
        for bad in [
            dict(ref, units=[]),
            dict(ref, pages=2),
            dict(ref, scope="sample"),
            dict(ref, sha256="other"),
        ]:
            with self.assertRaises(ValueError):
                align(data, refs, review, bad)
        data["items"][0]["text"] = "changed"
        result = align(data, refs, review, ref)
        self.assertNotIn("source", result["summary"])
        self.assertFalse(result["checked"])

    def test_merged_and_over_split_items_may_retain_their_text(self):
        data, refs, review, ref = annotated(3)
        records = review["source_checks"]
        records[1]["source_ids"] = ["source-0"]
        records[2]["source_ids"] = ["source-1", "source-2"]
        with self.assertRaises(ValueError):
            align(data, refs, review, ref)
        for r in records:
            r["segmented"] = False
        s = align(data, refs, review, ref)["summary"]
        self.assertEqual(s["gate"], "below_target")
        self.assertEqual(s["source"]["restoration"], 1)
        self.assertEqual(s["source"]["split_recall"], 0)
        ref["units"][0]["anchors"] = [dict(page=1, box=[100, 200, 300, 400])]
        with self.assertRaises(ValueError):
            align(data, refs, review, ref)


class AccuracyTest(TestCase):
    def test_held_out_documents_and_structure_have_distinct_scopes(self):
        program, refs, review = fixture()
        self.assertEqual(align(program, refs, review)["scope"], "development")
        review["scope"] = "holdout"
        self.assertEqual(align(program, refs, review)["scope"], "holdout")
        review["checks"] = []
        with self.assertRaises(ValueError):
            align(program, [], review)
        review["scope"] = "structure"
        self.assertEqual(align(program, [], review)["scope"], "structure")

    def test_different_denominators_for_precision_and_recall(self):
        cards = [card(i) for i in range(19)] + [
            card(19, "partial"),
            card(20, "excluded", "excluded"),
        ]
        result = metrics(cards)
        self.assertEqual(result["expected"], 20)
        self.assertEqual(result["recall"], 0.95)
        self.assertIsNone(result["precision"])
        self.assertEqual(result["gate"], "pending_review")
        predicted = [f"source-{i}" for i in range(20)]
        self.assertEqual(metrics(cards, predicted)["gate"], "pending_review")
        extra = metrics(cards, predicted + ["extra"])
        self.assertEqual(extra["precision"], 19 / 21)
        self.assertEqual(extra["gate"], "pending_review")
        dropped = metrics(cards, predicted[1:])
        self.assertEqual(dropped["hits"], 18)
        self.assertEqual(dropped["precision"], 18 / 19)
        self.assertEqual(dropped["recall"], 0.95)
        self.assertIsNone(metrics(cards, [])["precision"])

    def test_linked_checks_and_shared_items_do_not_grant_strict_credit(self):
        checks = (
            [card(0)]
            + [
                dict(card(i, "partial"), tags=["误合"], source_ids=["source-7"])
                for i in (1, 2)
            ]
            + [card(3, "missing"), card(4, "complete", "condition")]
        )
        stats = metrics(checks)
        self.assertEqual(
            (stats["linked"], stats["complete"], stats["expected"]), (3, 1, 4)
        )
        self.assertEqual((stats["shared_checks"], stats["shared_sources"]), (2, 1))
        self.assertEqual(stats["recall"], 0.25)

    def test_reference_object_is_a_review_hint_only_on_a_matching_snapshot(self):
        program, refs, review = fixture()
        refs[0]["object"] = "核对起始条件"
        row = align(program, refs, review)["checks"][0]
        self.assertEqual(row["review_point"], "核对起始条件")
        self.assertNotIn("review_point", review["checks"][0])
        self.assertNotIn("review_point", program["items"][0])
        program["items"][0]["text"] = "New"
        self.assertNotIn("review_point", align(program, refs, review)["checks"][0])

    def test_partial_missing_and_pending_never_disappear_from_denominator(self):
        cards = [card(i) for i in range(21)] + [
            card(21, "partial"),
            card(22, "missing"),
            card(23, "partial"),
        ]
        result = metrics(
            cards
            + [card(24, "complete", "condition"), card(25, "unchecked", "uncertain")]
        )
        self.assertEqual(
            (result["expected"], result["partial"], result["missing"]), (24, 2, 1)
        )
        self.assertNotIn("needed", result)
        self.assertEqual(result["gate"], "pending_review")
        pending = metrics(cards + [card(26, "unchecked")])
        self.assertIsNone(pending["recall"])
        self.assertEqual(pending["expected"], 25)
        self.assertEqual(metrics([card(1, kind="structure")])["gate"], "structure_only")
        self.assertIsNone(metrics([card(1, kind="structure")])["recall"])

    def test_duplicate_keys_collisions_and_excluded_obligations_are_invalid(self):
        for cards in (
            [card(0), card(0)],
            [card(0), dict(card(1), source_ids=["source-0"])],
            [card(0, "excluded")],
        ):
            with self.assertRaises(ValueError):
                metrics(cards)
        with self.assertRaises(ValueError):
            metrics([card(0)], ["source-0", "source-0"])

    def test_wrong_source_unmatched_cards_or_false_anchors_are_rejected(self):
        program, refs, review = fixture()
        self.assertEqual(align(program, refs, review)["summary"]["complete"], 1)
        for wrong in (
            dict(review, sha256="wrong"),
            dict(review, checks=[]),
            dict(review, checks=[dict(card(0), source_ids=["wrong"])]),
        ):
            with self.assertRaises(ValueError):
                align(program, refs, wrong)
        refs[0]["anchors"][0]["box"] = [20, 24, 40, 31]
        with self.assertRaises(ValueError):
            align(program, refs, review)

    def test_a_tiny_predicted_set_does_not_decide_extraction_quality(self):
        result = metrics([card(n) for n in range(20)], ["source-1"])
        self.assertEqual(
            (result["precision"], result["recall"], result["classified_recall"]),
            (1, 1, 0.05),
        )
        self.assertEqual(result["gate"], "pending_review")

    def test_change_tracking_requires_the_same_frozen_reference(self):
        program, refs, review = fixture()
        review["reference_sha256"] = "frozen"
        baseline = align(program, refs, review)
        review["checks"][0] = card(0, "partial")
        current = align(program, refs, review)
        CHECK["compare_previous"]({"documents": [current]}, {"documents": [baseline]})
        self.assertEqual(current["checks"][0]["previous_status"], "complete")
        self.assertEqual(current["previous"]["summary"]["recall"], 1.0)
        current["reference_sha256"] = "changed"
        with self.assertRaises(ValueError):
            CHECK["compare_previous"](
                {"documents": [current]}, {"documents": [baseline]}
            )

    def test_same_ids_do_not_carry_decisions_across_edits(self):
        for update in (
            {"text": "Report interval 60 min."},
            {"references": [{"id": "other"}]},
            {"box": [3, 4, 12, 8]},
        ):
            program, refs, review = fixture()
            program["items"][0].update(update)
            result = align(program, refs, review)
            self.assertFalse(result["checked"])
            self.assertEqual(result["checks"][0]["source_ids"], [])
            self.assertEqual(result["checks"][0]["status"], "unchecked")
            self.assertIsNone(result["summary"]["recall"])

    def test_manifest_pins_inputs_and_escapes_spreadsheet_formulas(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            program, refs, review = fixture()
            (root / "source.pdf").write_bytes(b"synthetic")
            sha = CHECK["digest"](root / "source.pdf")
            program["sha256"] = refs[0]["sha256"] = review["sha256"] = sha
            review["snapshot"] = CHECK["fingerprint"](program)
            review["checks"][0]["reason"] = " =1+1"
            (root / "D01.json").write_text(json.dumps(program))
            (root / "ref.json").write_text(json.dumps(refs))
            review["reference_sha256"] = CHECK["digest"](root / "ref.json")
            (root / "review.json").write_text(json.dumps(review))
            case = {
                "id": "D01",
                "pdf": "source.pdf",
                "reference": "ref.json",
                "review": "review.json",
            }
            for key in ("pdf", "reference", "review"):
                case[key + "_sha256"] = CHECK["digest"](root / case[key])
            suite = root / "suite.json"
            suite.write_text(json.dumps({"cases": [case]}))
            report = CHECK["load_cases"](suite, root)
            CHECK["write_report"](report, root / "out")
            with (root / "out/checklist.csv").open(encoding="utf-8-sig") as stream:
                row = list(csv.DictReader(stream))[0]
                self.assertEqual(row["说明"], "' =1+1")
                self.assertEqual(row["验收范围"], "development")
            (root / "ref.json").write_text("[]")
            with self.assertRaises(ValueError):
                CHECK["load_cases"](suite, root)
