"""Workbook-only navigation checks with an independently authored synthetic source."""

import copy
import hashlib
import re
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import openpyxl
import pymupdf

from reqpilotx.services.program_matrix import write_matrix


def item(rid, page, kind, text, **extra):
    return dict(
        id=rid,
        page=page,
        kind=kind,
        section="单层",
        method="原生",
        text=text,
        box=[20, 25, 280, 130],
        refs=["ref-" + rid],
        **extra,
    )


def grid(page, rows, **extra):
    cells = [
        dict(
            row=i,
            col=j,
            rs=1,
            cs=1,
            text=text,
            box=[20 + 65 * j, 25 + 20 * i, 85 + 65 * j, 45 + 20 * i],
        )
        for i, row in enumerate(rows)
        for j, text in enumerate(row)
        if text is not None
    ]
    return dict(
        page=page,
        rows=len(rows),
        cols=len(rows[0]),
        cells=cells,
        children=[],
        embedded=[],
        box=[20, 25, 280, 130],
        continues=None,
        **extra,
    )


class MatrixNavigation(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.pdf = Path(temp.name) / "synthetic.pdf"
        with pymupdf.open() as doc:
            for page in range(3):
                p = doc.new_page()
                p.insert_text((25, 55), f"Synthetic fixture page {page + 1}")
            doc.save(self.pdf)
        title = "表A · 读数"
        note = {
            "id": "N",
            "text": "注：仅看蓝色列。",
            "page": 3,
            "table": "T2",
            "rows": [2, 2],
        }
        first = grid(
            2,
            [["编号", "代号", "上限"], ["甲", "Q2", ""], ["乙", "R3", "=2+4"]],
            caption=title,
            caption_ids=["C"],
            header_rows=[1, 1],
            logical_table="T1",
            shared_notes=[note],
        )
        first["cells"][4].update(
            source_text="Q 2", script={"kind": "subscript", "start": 1, "end": 2}
        )
        first["cells"][7].update(script={"kind": "superscript", "start": 1, "end": 2})
        second = grid(
            3,
            [["丙", "C", "001"], [note["text"], None, None]],
            caption="表A（续）",
            previous_table="T1",
            logical_table="T1",
            header_from="T1",
            shared_notes=[note],
        )
        second["cells"][-1]["cs"] = 3
        self.program = {
            "sha256": hashlib.sha256(self.pdf.read_bytes()).hexdigest(),
            "pages": 3,
            "warnings": [],
            "tables": {"T1": first, "T2": second},
            "items": [
                item(
                    "S",
                    1,
                    "正文",
                    "参见图甲、表A。" + "x" * 550,
                    section_path=["2 方法", "2.1 核对"],
                    references=[
                        {"kind": "图", "label": "图甲", "id": "I", "page": 2},
                        {"kind": "表", "label": "表A", "id": "A", "page": 2},
                        {"kind": "表", "label": "表B", "id": "", "page": None},
                    ],
                ),
                item("I", 2, "图", "图内文字", caption="图甲 · 结构"),
                item("C", 2, "表题", title),
                item(
                    "A",
                    2,
                    "表",
                    "甲 | Q2",
                    table="T1",
                    rows=[2, 2],
                    context="编号 | 代号 | 上限",
                    row_key="甲",
                    shared_notes=[note],
                ),
                item(
                    "B",
                    2,
                    "表",
                    "乙 | R3 | =2+4",
                    table="T1",
                    rows=[3, 3],
                    row_key="乙",
                ),
                item(
                    "D",
                    3,
                    "表",
                    "丙 | C | 001",
                    table="T2",
                    rows=[1, 1],
                    header_from="T1",
                    logical_table="T1",
                    previous_table="T1",
                    table_caption=title,
                ),
                item(
                    "N",
                    3,
                    "表注",
                    note["text"],
                    table="T2",
                    rows=[2, 2],
                    table_role="note",
                ),
            ],
        }

    def export(self, decisions=None, reviews=None):
        dest = self.pdf.with_suffix(".xlsx")
        before = copy.deepcopy(self.program)
        write_matrix(
            dest, self.program, self.pdf, self.pdf.name, decisions, reviews=reviews
        )
        self.assertEqual(before, self.program)
        self.book = openpyxl.load_workbook(dest)
        self.addCleanup(self.book.close)
        self.matrix = self.book["原文台账"]
        self.data = self.book["原表数据"]
        self.images = self.book["图表原件"]
        self.rows = {r[0].value: r[0].row for r in self.matrix.iter_rows(min_row=5)}

    def target(self, cell):
        link = cell.hyperlink
        self.assertIsNotNone(link, f"{cell.parent.title} {cell.coordinate}")
        self.assertIsNone(link.target)
        match = re.fullmatch(r"'([^']+)'!([A-Z]+[1-9]\d*)", link.location)
        self.assertTrue(match, link.location)
        dest = self.book[match[1]][match[2]]
        self.assertIsNotNone(dest.value, link.location)
        return dest

    def test_forward_and_reverse_links_survive_wrapping_and_missing_targets(self):
        self.export()
        self.assertEqual(len(self.book.sheetnames), 7)
        self.assertEqual(len(self.images._images), 3)
        self.assertEqual(self.target(self.matrix["C5"]).value, "I")
        self.assertEqual(self.matrix["D5"].value, "2 方法 / 2.1 核对")
        self.assertEqual(
            self.matrix["E5"].value + self.matrix["E6"].value,
            self.program["items"][0]["text"],
        )
        self.assertEqual(
            [
                self.target(self.matrix[f"C{self.rows[k]}"]).value
                for k in ["I", "C", "A", "B", "D", "N"]
            ],
            ["I", "T1", "T1", "T1", "T2", "T2"],
        )
        refs = [
            c for c in self.matrix[5] if str(c.value).startswith(("图甲", "表A", "表B"))
        ]
        self.assertEqual([self.target(c).value for c in refs[:2]], ["I", "T1"])
        self.assertIsNone(refs[2].hyperlink)
        self.assertIn("待定位", refs[2].value)
        self.assertTrue(
            any(
                "表B" in str(row[2].value)
                for row in self.book["复核清单"].iter_rows(min_row=5)
            )
        )
        self.assertEqual(
            [self.target(c).value for c in self.images["D"][4:] if c.hyperlink],
            ["I", "A", "B", "D", "N"],
        )
        self.assertGreaterEqual(
            sum(
                self.target(c).value == "S"
                for row in self.images.iter_rows(min_row=5)
                for c in row
                if c.hyperlink
            ),
            2,
        )
        for sheet in self.book:
            for row in sheet.iter_rows():
                for c in row:
                    if c.hyperlink:
                        self.target(c)

    def test_disputed_headers_link_to_both_grids_once_without_replacing_either(self):
        reason = "两页列名不一致，请回查。"
        self.program["warnings"] = [[3, "T2 · " + reason]]
        for r in self.program["items"]:
            if r["kind"] == "表":
                r["review_reason"] = reason
        self.export()
        risks = self.book["复核清单"]
        self.assertEqual(sum(reason in str(c.value) for c in risks["C"]), 1)
        self.assertEqual([self.target(c).value for c in risks[5][4:]], ["T1", "T2"])
        for rid in ("A", "B", "D"):
            issue = self.target(self.matrix[f"G{self.rows[rid]}"])
            self.assertEqual((issue.parent.title, issue.row), ("复核清单", 5))
        first = self.target(self.matrix[f"C{self.rows['A']}"])
        following = self.target(self.images[f"L{first.row}"])
        self.assertEqual(following.value, "T2")
        self.assertEqual(self.target(self.images[f"K{following.row}"]).value, "T1")
        self.assertEqual(self.target(self.images[f"H{first.row}"]).value, "C")

    def test_inconsistent_references_remain_unlinked(self):
        links = self.program["items"][0]["references"]
        links[0]["page"] = 1
        links[1]["id"] = "I"
        self.export()
        self.assertIsNone(self.matrix["C5"].hyperlink)
        for ref in self.matrix[5][20:23]:
            self.assertIsNone(ref.hyperlink)
            self.assertIn("待定位", ref.value)

    def parameter_pair(self):
        body, row = self.program["items"][0], self.program["items"][4]
        body["text"] += " 读数 tProbe 应复核。"
        start = body["text"].index("tProbe")
        token = dict(parameter="tProbe", span=[start, start + 6])
        body["references"] = [
            dict(kind="正文", label="上文", id="P", page=1),
            dict(kind="表", label="参数 tProbe", id="B", page=2, **token),
        ]
        self.program["items"].insert(0, item("P", 1, "正文", "核对条件"))
        row.update(
            row_key="tProbe",
            text="tProbe | R3",
            references=[
                dict(kind="正文", label="正文 tProbe", id="S", page=1, **token)
            ],
        )
        self.program["tables"]["T1"]["cells"][6]["text"] = "tProbe"
        return body, row

    def test_exact_parameter_links_and_context_return_to_the_correct_paragraph(self):
        body, _ = self.parameter_pair()
        self.export()
        first = self.matrix[self.rows["S"]]
        self.assertEqual(self.target(first[20]), self.book["原文定位"]["A5"])
        # A context edge does not obscure the exact parameter in the type column.
        for cell in (first[2], first[21]):
            self.assertEqual(self.target(cell), self.matrix[f"A{self.rows['B']}"])
        raw = self.target(self.matrix[f"R{self.rows['B']}"])
        self.assertEqual(self.data.cell(raw.row, 7).value, "tProbe")
        reverse = self.matrix[f"U{self.rows['B']}"]
        self.assertEqual(self.target(reverse), self.book["原文定位"]["A6"])
        start = body["text"].index("tProbe")
        self.assertIn(f"第{start + 1}–{start + 6}字", reverse.value)
        self.assertEqual(self.book["复核清单"].max_row, 4)

    def test_only_a_validated_parameter_can_supply_the_engineering_condition(self):
        body, row = self.parameter_pair()
        row.update(text="tProbe | 150 | ms", context="参数 | 最大值 | 单位")
        self.export({"S": {"category": "质量"}})
        self.assertIn("最大值　150", self.book.active["C5"].value)
        self.assertIn("单位　ms", self.book.active["C5"].value)
        body["references"][1]["span"] = [0, 6]
        self.export({"S": {"category": "质量"}})
        self.assertNotIn("150", self.book.active["C5"].value or "")

    def test_stale_parameter_span_or_physical_key_is_not_a_table_shortcut(self):
        body, _ = self.parameter_pair()
        body["references"][1]["span"] = [0, 6]
        self.export()
        self.assertIsNone(self.matrix[f"V{self.rows['S']}"].hyperlink)
        self.assertEqual(self.target(self.matrix[f"C{self.rows['S']}"]).value, "P")
        self.program["tables"]["T1"]["cells"][6]["text"] = "tDifferent"
        self.export()
        self.assertIsNone(self.matrix[f"U{self.rows['B']}"].hyperlink)
        self.assertIn("待定位", self.matrix[f"U{self.rows['B']}"].value)

    def test_nested_cell_keeps_its_own_row_and_the_enclosing_image(self):
        self.program["tables"]["T1"]["children"].append(grid(2, [["inner"]]))
        self.export()
        child = next(
            row for row in self.data.iter_rows(min_row=5) if row[0].value == "T1.1"
        )
        self.assertEqual(child[6].value, "inner")
        self.assertEqual(self.target(child[0]).value, "T1")
        self.assertEqual(self.target(self.matrix[f"R{self.rows['D']}"]).row, 15)

    def test_nested_grids_keep_one_copy_and_link_both_ways_to_the_exact_owner(self):
        parent = self.program["tables"]["T1"]
        first = grid(2, [["shared", "a"], [None, "b"]], owner=[1, 1, 1, 1])
        first["cells"][0]["rs"] = 2
        second = grid(2, [["child two"]], owner=[1, 1, 1, 1])
        second["children"].append(grid(2, [["deeper"]], owner=[0, 0, 1, 1]))
        parent["children"] = [first, second]
        self.export()
        self.assertEqual(self.data.max_row - 4, 18)
        self.assertEqual(self.target(self.data["O9"]).value, "T1.1")
        self.assertEqual(self.target(self.data["P9"]).value, "T1.2")
        self.assertEqual(self.data["E14"].value, 2)
        for index in (14, 15, 16, 17):
            self.assertEqual(self.target(self.data[f"N{index}"]).row, 9)
        self.assertEqual(self.target(self.data["N18"]).row, 17)
        self.assertEqual(self.target(self.data["O17"]).row, 18)
        self.assertEqual(self.target(self.data["A18"]).value, "T1")

    def test_reject_stale_parent_span_without_inventing_a_link(self):
        self.program["tables"]["T1"]["children"] = [
            grid(2, [["x"]], owner=[1, 1, 1, 5])
        ]
        self.export()
        self.assertIsNone(self.data["N14"].hyperlink)
        self.assertIsNone(self.data["O9"].hyperlink)
        self.assertEqual(self.data["G14"].value, "x")

    def test_physical_cell_spans_header_and_shared_notes_round_trip(self):
        self.export()
        self.assertEqual(self.data.max_row - 4, 13)
        self.assertEqual(
            [r[6].value or "" for r in self.data.iter_rows(min_row=5)],
            [c["text"] for g in self.program["tables"].values() for c in g["cells"]],
        )
        self.assertEqual(self.data["G13"].data_type, "s")
        self.assertEqual(self.data["F17"].value, 3)
        self.assertEqual(self.data["G16"].value, "001")
        self.assertIn("Q 2", [c.value for c in self.data[9]])
        for rid, excel_row in (("A", 8), ("B", 11), ("D", 14), ("N", 17)):
            matrix_row = self.rows[rid]
            anchor = self.target(self.matrix[f"A{matrix_row}"])
            self.assertEqual(self.target(anchor).row, matrix_row)
            raw = self.target(anchor.parent[f"E{anchor.row}"])
            self.assertEqual(raw.row, excel_row)
            self.assertEqual(self.target(self.data[f"I{raw.row}"]).value, rid)
            self.assertEqual(self.target(self.data[f"A{raw.row}"]).value, raw.value)
        self.assertEqual(self.target(self.matrix[f"S{self.rows['D']}"]).row, 5)
        self.assertEqual(self.target(self.matrix[f"R{self.rows['D']}"]).row, 14)
        self.assertIn(
            "N",
            [self.target(c).value for c in self.matrix[self.rows["A"]] if c.hyperlink],
        )
        rich = openpyxl.load_workbook(self.pdf.with_suffix(".xlsx"), rich_text=True)
        self.addCleanup(rich.close)
        for pos, script in [("G9", "subscript"), ("G12", "superscript")]:
            value = rich["原表数据"][pos].value
            self.assertEqual(value[1].font.vertAlign, script)

    def test_item_header_band_beats_the_grid_default_even_on_another_page(self):
        grid1 = self.program["tables"]["T1"]
        grid1["header_bands"] = [[1, 1], [3, 3]]
        self.program["items"] = [r for r in self.program["items"] if r["id"] != "B"]
        next(r for r in self.program["items"] if r["id"] == "D")["header_rows"] = [3, 3]
        self.export()
        self.assertEqual(self.target(self.matrix[f"S{self.rows['A']}"]).row, 5)
        self.assertEqual(self.target(self.matrix[f"S{self.rows['D']}"]).row, 11)
        self.assertEqual(self.data["I11"].value, "共享表头")
        self.assertEqual(self.data["L11"].value, "3–3")
        self.assertEqual(self.data["L5"].value, "1–1")
        self.assertIsNone(self.data["L8"].value)
        destination = self.target(self.matrix[f"A{self.rows['D']}"])
        self.assertEqual(self.target(destination.parent[f"I{destination.row}"]).row, 11)

    def test_shared_physical_row_reaches_all_items_without_borrowing_other_headers(
        self,
    ):
        items = self.program["items"]
        first = next(i for i, r in enumerate(items) if r["id"] == "A")
        items[first]["table_role"] = "section_content"
        items.insert(
            first + 1,
            item(
                "A2",
                2,
                "表",
                "同格第二项",
                table="T1",
                rows=[2, 2],
                table_role="section",
            ),
        )
        self.export()
        self.assertEqual(self.target(self.data["I8"]).value, "A")
        directory = self.target(self.data["M8"])
        self.assertEqual(directory.parent.title, "图表原件")
        self.assertEqual(self.target(directory).value, "A")
        self.assertEqual(self.target(self.images[f"D{directory.row + 1}"]).value, "A2")
        for rid in ("A", "A2"):
            self.assertIsNone(self.matrix[f"S{self.rows[rid]}"].value)
            self.assertEqual(self.target(self.matrix[f"R{self.rows[rid]}"]).row, 8)

    def test_fragment_before_main_item_links_forward_and_never_duplicates_review(self):
        first = next(r for r in self.program["items"] if r["id"] == "B")
        first.update(continuation_of="D", continuation_side="before")
        self.export(
            {"D": {"category": "功能"}}, {"D": {"decision": "已核对", "note": "保留"}}
        )
        early, main = self.rows["B"], self.rows["D"]
        self.assertLess(early, main)
        self.assertEqual(self.target(self.matrix[f"P{early}"]).row, main)
        self.assertEqual(self.matrix[f"Q{early}"].value, "跨页前段")
        self.assertEqual(self.matrix[f"F{early}"].value, "功能")
        self.assertIsNone(self.matrix[f"L{early}"].value)
        self.assertIsNone(self.matrix[f"M{early}"].value)
        self.assertEqual(self.matrix[f"M{main}"].value, "保留")
        self.assertEqual(self.book["交付概览"]["B15"].value, 1)

    def test_multiple_script_runs_keep_text_and_superscript_subscript_order(self):
        cell = self.program["tables"]["T1"]["cells"][4]
        cell.update(
            text="A12 + Z3 / X0",
            scripts=[
                {"kind": "subscript", "start": 1, "end": 3},
                {"kind": "superscript", "start": 7, "end": 8},
                {"kind": "subscript", "start": 12, "end": 13},
            ],
        )
        self.export()
        self.assertEqual(self.data["G9"].value, cell["text"])
        rich = openpyxl.load_workbook(self.pdf.with_suffix(".xlsx"), rich_text=True)
        self.addCleanup(rich.close)
        value = rich["原表数据"]["G9"].value
        self.assertEqual(str(value), cell["text"])
        self.assertEqual(
            [
                (x.text, x.font.vertAlign)
                for x in value
                if getattr(x, "font", None) and x.font.vertAlign
            ],
            [("12", "subscript"), ("3", "superscript"), ("0", "subscript")],
        )

    def test_no_requirement_inferred_by_shape_and_manual_notes_remain_separate(self):
        self.export(
            {
                "B": {"category": "质量"},
                "S": {"category": "非需求"},
                "D": {"category": "待判定"},
            },
            {"D": {"decision": "待澄清", "note": "=A5"}},
        )
        self.assertEqual(
            [self.matrix[f"Q{self.rows[k]}"].value for k in ("B", "S", "D", "A")],
            ["需求", "非需求", "待判定", "未分类"],
        )
        self.assertEqual(self.book["交付概览"]["B15"].value, 1)
        self.assertEqual(self.matrix[f"L{self.rows['D']}"].value, "待澄清")
        self.assertEqual(self.matrix[f"M{self.rows['D']}"].data_type, "s")
        self.assertEqual(self.matrix["Q6"].value, "续行")


if __name__ == "__main__":
    unittest.main()
