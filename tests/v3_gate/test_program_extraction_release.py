"""Independent synthetic source evidence for table boundaries and OCR fallback."""

import hashlib
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pymupdf
from reqpilotx.application.extraction import program_ocr
from reqpilotx.application.extraction.program_items import compile_program, paragraphs
from reqpilotx.application.extraction.program_rows import table_records


def grid(rows, page=1):
    return {
        "rows": len(rows),
        "cols": len(rows[0]),
        "box": [0, 0, 60 * len(rows[0]), 20 * len(rows)],
        "ref": f"grid-{page}",
        "page": page,
        "continues": f"grid-{page - 1}" if page > 1 else None,
        "cells": [
            dict(
                row=i,
                col=j,
                box=[60 * j, 20 * i, 60 * j + 60, 20 * i + 20],
                text=value,
                rs=1,
                cs=1,
            )
            for i, row in enumerate(rows)
            for j, value in enumerate(row)
        ],
    }


class TableBoundaries(unittest.TestCase):
    def setUp(self):
        self.head = ["编号", "对象", "条件"]
        self.first = ["8", "A", "20 °C"]
        self.next = ["9", "B", "5 V"]
        self.warnings = []

    def continued(self, first, second):
        table_records(first, "T1", {}, self.warnings)
        first["last_record"] = "source-8"
        return table_records(second, "T2", {"T1": first}, self.warnings)

    def test_unresolved_tail_does_not_capture_new_page(self):
        old = grid([self.head, self.first, ["", "", "60 s"], ["", "X", "2 V"]])
        old["cells"][3]["rs"] = 2
        fragment, fresh = self.continued(old, grid([["", "", "±1 V"], self.next], 2))
        self.assertTrue(fragment.get("pending_binding"))
        self.assertNotIn("continuation_of", fragment)
        self.assertEqual(fragment["text"], "±1 V")
        self.assertEqual(fragment["rows"], [1, 1])
        self.assertEqual(fresh["row_key"], "9")
        self.assertNotIn("±1 V", fresh["context"])

    def test_no_new_key_or_reset_cannot_silently_inherit(self):
        for rows in ([["", "", "150 ms"]], [["1", "C", "12 V"]]):
            with self.subTest(rows=rows):
                (record,) = self.continued(grid([self.head, self.first]), grid(rows, 2))
                self.assertTrue(record.get("pending_binding"))
                self.assertNotIn("continuation_of", record)
                self.assertIn(rows[0][-1], record["text"])

    def test_blank_key_with_distinct_subject_is_not_a_proven_continuation(self):
        fragment, fresh = self.continued(
            grid([self.head, self.first]), grid([["", "C", "4 V"], self.next], 2)
        )
        self.assertTrue(fragment.get("pending_binding"))
        self.assertNotIn("continuation_of", fragment)
        self.assertEqual(fresh["row_key"], "9")

    def test_stop_at_merged_key_before_another_key(self):
        g = grid([self.head, self.first, ["", "", "5 s"], ["", "C", "2 V"], self.next])
        g["cells"][3]["rs"] = 2
        first, fragment, last = table_records(g, "T1", {}, self.warnings)
        self.assertEqual(
            [r["rows"] for r in (first, fragment, last)], [[2, 3], [4, 4], [5, 5]]
        )
        self.assertTrue(fragment.get("pending_binding"))
        self.assertNotIn("2 V", first["text"])
        self.assertEqual(last["row_key"], "9")

    def test_supported_continuation_still_carries_one_condition(self):
        fragment, fresh = self.continued(
            grid([self.head, self.first]), grid([["", "", "150 ms"], self.next], 2)
        )
        self.assertEqual(fragment["continuation_of"], "source-8")
        self.assertNotIn("pending_binding", fresh)
        self.assertEqual(fresh["refs"], ["grid-2", "grid-1"])

    def test_repeat_header_does_not_spread_an_unkeyed_condition(self):
        fragment, fresh = self.continued(
            grid([self.head, self.first]),
            grid([self.head, ["", "Unknown", "12 V"], self.next], 2),
        )
        self.assertTrue(fragment.get("pending_binding"))
        self.assertEqual(fragment["rows"], [2, 2])
        self.assertIn("12 V", fragment["text"])
        self.assertNotIn("12 V", fresh["context"])
        self.assertEqual(fresh["header_from"], "T2")

    def test_left_border_alone_does_not_validate_column_geometry(self):
        second = grid([self.next], 2)
        for c in second["cells"][1:]:
            c["box"] = None
        (record,) = self.continued(grid([self.head, self.first]), second)
        self.assertTrue(record.get("pending_binding"))
        self.assertNotIn("header_from", record)

    def test_sparse_parameter_and_note_do_not_prove_a_label_continues(self):
        first = grid([["参数", "最小值", "最大值", "备注"], ["频率", "1", "5", ""]])
        second = grid([["温度", "", "", "参考附图。"], ["湿度", "", "85%", ""]], 2)
        suspect, fresh = self.continued(first, second)
        self.assertNotIn("continuation_of", suspect)
        self.assertTrue(suspect.get("pending_binding"))
        self.assertIn("温度", suspect["text"])
        self.assertEqual(fresh["row_key"], "湿度")


class VisualSources(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        with pymupdf.open() as doc:
            doc.new_page().insert_text((50, 70), "Visible page")
            doc.new_page().insert_text((50, 70), "Native sentence")
            content = doc.tobytes()
        (self.root / "source.pdf").write_bytes(content)
        sha = hashlib.sha256(content).hexdigest()
        native = {
            "kind": "paragraph",
            "source_node_id": "n2",
            "raw_text": "Native sentence",
            "native_locator": {"page_number": 2, "bbox": [50, 55, 200, 73]},
            "table_payload": None,
        }
        for file, value in {
            "manifest": {
                "source": {"sha256": sha, "page_count": 2},
                "gaps": [{"code": "image_only", "pages": [1]}],
            },
            "structure": {"source_ir_id": "ir", "nodes": [], "relations": []},
            "source_ir": {
                "source_ir_id": "ir",
                "nodes": [native],
                "source_sha256": sha,
            },
        }.items():
            (self.root / f"{file}.json").write_text(json.dumps(value), encoding="utf-8")
        self.line = {"text": "12.5 V", "box": [50, 55, 100, 73], "score": 0.98}

    def test_no_ocr_no_false_read_or_cached_failure(self):
        with patch.object(program_ocr, "read_page", side_effect=ImportError("missing")):
            program = compile_program(self.root)
        page, native = program["items"]
        self.assertEqual(
            (page["kind"], page["method"], page["text"]), ("原页", "原页", "")
        )
        self.assertTrue(page.get("review_reason"))
        self.assertEqual(native["text"], "Native sentence")
        self.assertNotIn("review_reason", native)
        self.assertFalse((self.root / "ocr-1.json").exists())

    def test_optional_ocr_pass_failure_keeps_first_read_and_next_page(self):
        for method in ("refine_lines", "ocr_grids"):
            with (
                self.subTest(method=method),
                patch.object(program_ocr, "read_page", return_value=[self.line]),
                patch.object(program_ocr, method, side_effect=RuntimeError("private")),
            ):
                program = compile_program(self.root)
                first, native = program["items"]
                self.assertEqual(first["text"], "12.5 V")
                self.assertTrue(first.get("review_reason"))
                self.assertNotIn("private", str(program["warnings"]))
                self.assertEqual(native["method"], "PDF")
                self.assertNotIn("review_reason", native)

    def test_broken_cache_can_be_read_again(self):
        (self.root / "ocr-1.json").write_text("[", encoding="utf-8")
        with (
            patch.object(program_ocr, "read_page", return_value=[self.line]),
            patch.object(program_ocr, "ocr_grids", return_value=[]),
        ):
            program = compile_program(self.root)
        self.assertEqual(program["items"][0]["text"], "12.5 V")
        self.assertNotIn("review_reason", program["items"][0])

    def test_uncertain_unit_stays_local_to_the_affected_observation(self):
        readings = [
            dict(self.line, text="12°℃"),
            dict(self.line, text="Nominal value", box=[50, 100, 190, 118]),
        ]
        with (
            patch.object(program_ocr, "read_page", return_value=readings),
            patch.object(program_ocr, "reread_crop", return_value=("-12℃", 0.99)),
            patch.object(program_ocr, "ocr_grids", return_value=[]),
        ):
            program = compile_program(self.root)
        ambiguous, clean, native = program["items"]
        self.assertEqual(ambiguous["text"], "12°℃")
        self.assertTrue(ambiguous.get("review_reason"))
        self.assertNotIn("review_reason", clean)
        self.assertNotIn("review_reason", native)
        self.assertEqual([r["page"] for r in program["items"]], [1, 1, 2])

    def test_decimal_measurements_do_not_become_section_numbers(self):
        for value in ("12.5 V", "0.25ms", "45.2 kPa"):
            self.assertEqual(
                paragraphs([dict(self.line, text=value, ref="ocr-1")], 500)[0]["kind"],
                "正文",
            )
        self.assertEqual(
            paragraphs([dict(self.line, text="4.2 Voltage", ref="ocr-1")], 500)[0][
                "kind"
            ],
            "章节",
        )
        native = dict(self.line, text="24.3 ms", ref="native", label="24.3")
        self.assertEqual(paragraphs([native], 500)[0]["kind"], "正文")

    def test_degree_recheck_rejects_longer_number_or_changed_sign(self):
        for other in ("112℃", "-12℃"):
            line = dict(self.line, text="12°℃")
            with patch.object(program_ocr, "reread_crop", return_value=(other, 0.99)):
                program_ocr.corroborate_degree(None, line)
            self.assertEqual(line["text"], "12°℃")
            self.assertTrue(line.get("ambiguous_glyph"))
