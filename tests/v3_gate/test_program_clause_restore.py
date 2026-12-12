"""Decorated PDF paragraphs and exact-number navigation, using generated PDFs."""

from copy import deepcopy
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import openpyxl
import pymupdf

from reqpilotx.application.extraction.program_clause_links import bind_clause_navigation
from reqpilotx.application.extraction.program_text import bind_media_references
from reqpilotx.services.program_matrix import write_matrix

from reqpilotx.application.fast_source_capture import capture_fast_source
from reqpilotx.application.extraction.program_items import compile_program


def extract(pdf):
    with TemporaryDirectory() as temporary:
        capture = Path(temporary) / "capture"
        capture_fast_source(pdf, output_dir=capture)
        return compile_program(capture, ocr=False)


def highlighted(text, *, side="left", caption=False, ruled=False):
    with TemporaryDirectory() as temporary:
        pdf = Path(temporary) / "sample.pdf"
        with pymupdf.open() as doc:
            page = doc.new_page(width=510, height=400)
            page.insert_text((42, 65), "7.  Verification")
            if caption:
                page.insert_text((42, 92), "Table 2 Notes")
            box = (40, 100, 465, 145)
            stripe = (40, 100, 45, 145) if side == "left" else (460, 100, 465, 145)
            page.draw_rect(box, color=None, fill=(0.8, 0.9, 1))
            page.draw_rect(stripe, color=None, fill=(0.3, 0.3, 1))
            if ruled:
                page.draw_rect(box)
                page.draw_line((45, 100), (45, 145))
            page.insert_text((60, 125), text)
            page.insert_text((42, 164), "7.2  The controller shall restart.")
            doc.save(pdf)
        return extract(pdf)


class Callouts(unittest.TestCase):
    def test_single_box_works_without_another_table_on_the_page(self):
        text = "7.1  The controller shall record all samples."
        for side in ("left", "right"):
            with self.subTest(side=side):
                compiled = highlighted(text, side=side)
                self.assertFalse(compiled["tables"])
                chapter, first, next_item = compiled["items"]
                self.assertEqual(first["text"], text)
                self.assertEqual(first["kind"], "正文")
                self.assertEqual(first["section_path"], [chapter["text"], "7.1"])
                self.assertEqual(first["label"], "7.1")
                self.assertEqual(len(first["refs"]), 2)
                self.assertEqual(next_item["section_path"], [chapter["text"], "7.2"])

    def test_caption_or_inked_rules_keep_a_real_grid(self):
        for opts in ({"caption": True}, {"ruled": True}):
            with self.subTest(opts=opts):
                result = highlighted("7.1  The limit shall remain unchanged.", **opts)
                self.assertEqual(len(result["tables"]), 1)
                self.assertEqual(
                    [r["kind"] for r in result["items"] if "7.1" in r["text"]], ["表"]
                )

    def test_early_sparse_grids_are_independent_of_the_last_grid_on_a_page(self):
        with TemporaryDirectory() as temp:
            pdf = Path(temp) / "readings.pdf"
            with pymupdf.open() as doc:
                page = doc.new_page(width=500, height=480)
                for top in (96, 196, 296):
                    page.draw_rect((40, top, 440, top + 60))
                    page.draw_line((40, top + 30), (440, top + 30))
                    page.draw_line((240, top), (240, top + 60))
                    page.insert_text((55, top + 20), "Reading")
                    page.insert_text((255, top + 20), "Status")
                doc.save(pdf)
            result = extract(pdf)
        self.assertEqual([r["kind"] for r in result["items"]], ["表"] * 3)
        grids = list(result["tables"].values())
        self.assertEqual([round(g["box"][1]) for g in grids], [96, 196, 296])
        self.assertTrue(all((g["rows"], g["cols"]) == (2, 2) for g in grids))

    def test_restored_text_allows_compact_numbering_but_not_units_or_contents(self):
        from reqpilotx.application.extraction.program_text import paragraphs

        for text, toc, expected in (
            ("7.1样件应通电。", False, "7.1"),
            ("7．1 样件应通电。", False, "7.1"),
            ("7.1毫秒内完成。", False, None),
            ("7.1 样件要求……12", True, None),
        ):
            with self.subTest(text=text):
                line = dict(
                    text=text,
                    ref="source",
                    box=[20, 40, 240, 50],
                    overlay_refs=["paint"],
                    toc=toc,
                )
                (item,) = paragraphs([line], 500)
                self.assertEqual(item["label"], expected)
                self.assertEqual(item["text"], text)

    def test_a_dimension_is_not_a_chapter(self):
        for text in (
            "7.1 V is the nominal voltage.",
            "7.1 ms per cycle.",
            "7.1 %RH is required.",
        ):
            with self.subTest(text=text):
                first, value, _ = highlighted(text)["items"]
                self.assertEqual(value["kind"], "正文")
                self.assertIsNone(value.get("label"))
                self.assertEqual(value["section_path"], [first["text"]])


class SensorDocument(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pdf = (
            Path(__file__).resolve().parents[2] / "examples/program-v3/Demo-Sensor.pdf"
        )
        cls.program = extract(cls.pdf)
        cls.items = cls.program["items"]

    def test_all_printed_labels_and_highlighted_clause(self):
        expected = []
        for chapter, count in enumerate((2, 4, 3, 2, 2), 1):
            expected.append(str(chapter))
            expected.extend(f"{chapter}.{n}" for n in range(1, count + 1))
        self.assertEqual([r["label"] for r in self.items if r.get("label")], expected)
        parent, first, second = [r for r in self.items if r["text"].startswith("4.")]
        self.assertEqual(first["section_path"], [parent["text"], "4.1"])
        self.assertEqual(second["section_path"], [parent["text"], "4.2"])
        self.assertEqual(first["kind"], "正文")
        with pymupdf.open(self.pdf) as original:
            page = original[first["page"] - 1]
            line = next(b for b in page.get_text("blocks") if b[4].startswith("4.1"))
            self.assertEqual(first["text"], line[4].strip())
            self.assertEqual(first["box"], [round(x, 2) for x in line[:4]])
        self.assertEqual(len(self.program["tables"]), 2)
        self.assertEqual(len([r for r in self.items if r["kind"] == "表"]), 8)

    def test_references_lead_to_the_printed_exception_and_exact_row(self):
        from reqpilotx.services.program_matrix import _Navigation
        from reqpilotx_server.application.program_analysis import analysis_records

        by_number = {r.get("label"): r for r in self.items}
        rows = {r.get("row_key"): r for r in self.items}
        for label, key in (("4.1", "T04"), ("3.3", "T05")):
            first, row = by_number[label], rows[key]
            for source, target in ((first, row), (row, first)):
                (reference,) = [
                    r for r in source["references"] if r["id"] == target["id"]
                ]
                self.assertTrue(reference["navigation_only"])
                self.assertEqual(reference["page"], target["page"])
        (explicit,) = by_number["4.2"]["references"]
        self.assertEqual(explicit["id"], rows["T04"]["id"])
        self.assertIn("T04", explicit["label"])
        view = {r["id"]: r for r in analysis_records(self.program)}
        self.assertNotIn("500 ± 25", view[rows["T04"]["id"]]["context"])
        nav = _Navigation(self.items, self.program["tables"])
        for label in ("4.1", "4.2"):
            ((_, target),) = nav.references[by_number[label]["id"]]
            self.assertEqual(target.sheet, "原文定位")
            self.assertEqual(target.row, nav.anchors[rows["T04"]["id"]])

    def test_split_quantitative_limit_keeps_the_numbered_source_and_its_own_box(self):
        first, last = self.items[-2:]
        self.assertEqual([first["label"], last["label"]], ["5.2", None])
        self.assertEqual(first["section_path"], last["section_path"])
        self.assertEqual(last["section_path"][-1], "5.2")
        self.assertIn("T05 的原始时间序列", last["context"])
        self.assertNotIn("CSV", last["context"])
        self.assertEqual(last["text"], "采样间隔不大于 50 ms。")
        self.assertEqual(first["refs"], last["refs"])
        self.assertLessEqual(first["box"][2], last["box"][0])
        with pymupdf.open(self.pdf) as doc:
            (hit,) = doc[last["page"] - 1].search_for(last["text"])
            self.assertEqual(last["box"], [round(x, 2) for x in hit])
        for source, target in ((first, last), (last, first)):
            (link,) = source["references"]
            self.assertEqual(link["id"], target["id"])
            self.assertIn("5.2", link["label"])
            self.assertTrue(link["navigation_only"])

    def test_non_delivery_and_unrelated_limits_do_not_inherit_a_prior_threshold(self):
        from reqpilotx.application.extraction.program_obligations import _boundaries

        for text in (
            "7.1 设备应通电，输出电流不大于 3 A。",
            "7.1 供应商应提供 12 件样品，允许偏差不大于 5 %。",
            "7.1 供应商应提交清单；输出电流不大于 3 A。",
        ):
            with self.subTest(text=text):
                cuts = _boundaries(text, "7.1")
                self.assertTrue(cuts)
                self.assertFalse(any(cuts.values()))

    def test_original_workbook_resolves_source_ids_in_both_directions(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "matrix.xlsx"
            write_matrix(path, self.program, self.pdf, self.pdf.name)
            book = openpyxl.load_workbook(path)
            self.addCleanup(book.close)
            matrix = {
                cells[0].value: cells for cells in book["原文台账"].iter_rows(min_row=5)
            }
            locations = {cell.value: cell.coordinate for cell in book["原文定位"]["A"]}
            for row in self.items:
                cells = matrix[row["id"]]
                self.assertEqual(cells[3].value or "", row["section"])
                self.assertEqual(cells[4].value, row["text"])
                for ref in row.get("references", ()):
                    if ref["kind"] == "图":
                        continue
                    (link,) = [
                        cell.hyperlink
                        for cell in cells
                        if str(cell.value).startswith(ref["label"] + " · P")
                    ]
                    self.assertEqual(
                        link.location, f"'原文定位'!{locations[ref['id']]}"
                    )


class AmbiguousReferences(unittest.TestCase):
    @staticmethod
    def row(key="K70", text="见 8.2。", **others):
        return dict(
            kind="表",
            id=others.pop("id", "a"),
            page=1,
            table="grid",
            table_caption="表 8 记录",
            row_key=key,
            text=f"{key} | {text}",
            **others,
        )

    @staticmethod
    def clause(text="8.2 K70 测量时应断电。", token="b"):
        return dict(kind="正文", id=token, page=2, text=text, label="8.2")

    def test_a_similar_key_duplicate_number_or_dimension_does_not_link(self):
        for items in (
            [self.row(), self.clause("8.2 K700 测量时应断电。")],
            [self.row(), self.clause(), self.clause(token="c")],
            [self.row(text="按 8.2 V 设置"), self.clause()],
            [self.row(text="按 8.2 %RH 设置"), self.clause()],
            [self.row(text="按 8.2.1 执行"), self.clause()],
            [self.row(), self.row(id="c"), self.clause()],
        ):
            with self.subTest(text=items[0]["text"]):
                bind_clause_navigation(items)
                self.assertFalse(any(r.get("references") for r in items))

    def test_unknown_and_duplicate_rows_do_not_default_to_the_first_row(self):
        for extra in ([], [self.row("K30", id="y"), self.row("K30", id="z")]):
            body = self.clause("8.2 应符合表 8 中 K30 的规定。")
            items = [self.row(text="首行"), *extra, body]
            bind_media_references(items)
            bind_clause_navigation(items)
            (link,) = body["references"]
            self.assertEqual(link["id"], "")
            self.assertIsNone(link["page"])
            self.assertIn("K30", link["label"])

    def test_two_distinct_explicit_row_references_are_stable_and_scoped(self):
        body = self.clause("8.2 应符合表 8 中 K30 和表 8 中 K32 的规定。")
        items = [
            self.row(text="首行"),
            self.row("K30", id="y"),
            self.row("K32", id="z"),
            body,
        ]
        bind_media_references(items)
        bind_clause_navigation(items)
        self.assertEqual([r["id"] for r in body["references"]], ["y", "z"])
        expected = deepcopy(items)
        bind_clause_navigation(items)
        self.assertEqual(items, expected)
