"""Synthetic checks of native glyph positions, shared notes and repeated headers."""

import unittest

import pymupdf
from reqpilotx.application.extraction import program_rows
from reqpilotx.application.extraction.program_layout import grid


def make_grid(page, values, previous=None, merges=()):
    cols = len(values[0])
    cells = []
    hidden = set()
    for i, row in enumerate(values):
        for j, value in enumerate(row):
            if (i, j) in hidden:
                continue
            rs, cs = next(((h, w) for a, b, h, w in merges if (a, b) == (i, j)), (1, 1))
            cells.append(
                dict(
                    row=i,
                    col=j,
                    rs=rs,
                    cs=cs,
                    text=value,
                    box=[j * 60, 90 + i * 20, (j + cs) * 60, 90 + (i + rs) * 20],
                )
            )
            hidden.update((y, x) for y in range(i, i + rs) for x in range(j, j + cs))
    g = grid(
        [0, 90, 60 * cols, 90 + len(values) * 20], cells, f"g{page}", len(values), cols
    )
    g.update(page=page, continues=previous)
    return g


class TableFidelity(unittest.TestCase):
    def setUp(self):
        self.grids = {}
        self.items = []
        self.warnings = []

    def append(self, g, caption=""):
        key = f"T{g['page']}"
        if caption:
            self.items.append(
                dict(
                    kind="表题",
                    text=caption,
                    page=g["page"],
                    id="cap" + key,
                    box=[15, 62, 130, 78],
                )
            )
        records = program_rows.table_records(g, key, self.grids, self.warnings)
        self.grids[key] = g
        for i, r in enumerate(records):
            r.update(page=g["page"], id=f"{key}-{i}")
            self.items.append(r)
            if r.get("row_key"):
                g["last_record"] = r["id"]
        return records

    def bind(self):
        program_rows.bind_table_context(self.items, self.grids, self.warnings)

    def test_repeated_header_uses_one_source_and_note_is_never_a_data_value(self):
        header = ["编号", "通道", "验收依据"]
        (a,) = self.append(
            make_grid(1, [header, ["41", "A", "2 mA"]]), "表 19 通道分配"
        )
        self.items.append(
            dict(
                kind="表题",
                text="表 19（续）",
                page=1,
                id="tail",
                box=[20, 690, 130, 710],
            )
        )
        second = make_grid(
            2,
            [header, ["42", "B", "3 mA"], ["注：仅用于校准。", "", ""]],
            "g1",
            [(2, 0, 1, 3)],
        )
        rows = self.append(second, "Table 19 (Continued)")
        self.assertEqual(len(rows), 2)
        b, note = rows
        self.bind()
        self.assertEqual(b["rows"], [2, 2])
        self.assertNotIn("校准", b["text"])
        self.assertEqual(note["kind"], "表注")
        self.assertEqual(note["rows"], [3, 3])
        self.assertEqual(second["caption_ids"], ["tail", "capT2"])
        self.assertEqual(second["previous_table"], "T1")
        self.assertEqual(second["header_from"], "T1")
        self.assertEqual(second["header_rows"], [1, 1])
        for r in (a, b):
            self.assertEqual(r["logical_table"], "T1")
            self.assertEqual(r["shared_notes"][0]["id"], note["id"])
            self.assertEqual(r["context"].count("仅用于校准"), 1)
            self.assertNotIn("校准", r.get("shared_context", ""))
            self.assertNotIn("review_reason", r)

    def test_reference_conflict_never_overwrites_either_heading(self):
        for p, ref in enumerate(("49", "95"), 1):
            self.append(
                make_grid(
                    p,
                    [["No.", "项目", f"方法（见表{ref}）"], [str(p), "X", "4 s"]],
                    "g1" if p == 2 else None,
                ),
                "表 26（续）" if p == 2 else "表 26 校验",
            )
        self.bind()
        a, b = [r for r in self.items if r["kind"] == "表"]
        self.assertEqual(b["logical_table"], "T1")
        self.assertEqual(b["header_from"], "T2")
        for row, ref in ((a, "49"), (b, "95")):
            self.assertIn("见表" + ref, row["context"])
            self.assertIn("表头", row["review_reason"])
        self.assertEqual(len(self.warnings), 1)

    def test_new_caption_starts_fresh_even_if_source_link_is_wrong(self):
        header = ["序号", "参数", "取值"]
        self.append(make_grid(1, [header, ["31", "A", "8 g"]]), "表 51 分组甲")
        (b,) = self.append(
            make_grid(2, [header, ["32", "B", "4 g"]], "g1"), "表 52 分组乙"
        )
        self.bind()
        self.assertEqual(b["logical_table"], "T2")
        self.assertNotIn("previous_table", b)

    def test_same_key_covers_two_rows_with_shared_criterion(self):
        g = make_grid(
            1,
            [["编号", "工况", "阈值"], ["A1", "低压", "8 mA"], ["", "高压", ""]],
            merges=[(1, 0, 2, 1), (1, 2, 2, 1)],
        )
        (item,) = self.append(g)
        self.bind()
        self.assertEqual(item["rows"], [2, 3])
        self.assertIn("第3列", item["shared_context"])
        self.assertIn("第2至3行", item["shared_context"])
        self.assertIn("8 mA", item["shared_context"])

    def test_compound_parameter_matrix_is_kept_with_column_positions(self):
        g = make_grid(
            1,
            [
                ["项目", "要求", ""],
                ["模式", "轻载", "重载"],
                ["x1", "8 V", "9 V"],
                ["x2", "12 s", "16 s"],
                ["x3", "/", "20 A"],
            ],
            merges=[(0, 1, 1, 2)],
        )
        (row,) = self.append(g)
        self.bind()
        self.assertEqual(self.warnings, [])
        self.assertEqual(row["rows"], [1, 5])
        self.assertIn("第2至3列", row["context"])
        self.assertIn("x3 | / | 20 A", row["text"])

    def test_two_tier_headers_keep_row_and_column_spans(self):
        g = make_grid(
            1,
            [
                ["工况", "负载（W）", "", "描述"],
                ["", "Lmin", "Lmax", ""],
                ["A", "1.5", "8", "正常"],
                ["A", "3.2", "9", "极限"],
            ],
            merges=[(0, 0, 2, 1), (0, 1, 1, 2), (0, 3, 2, 1)],
        )
        (row,) = self.append(g)
        self.bind()
        self.assertEqual(g["header_rows"], [1, 2])
        self.assertIn("第2至3列", row["context"])
        self.assertIn("第1至2行", row["context"])
        self.assertEqual(row["text"].count("A |"), 2)

    def test_native_script_requires_same_glyphs_and_baseline_evidence(self):
        from reqpilotx.application.extraction.program_cells import restore_cell_scripts

        with pymupdf.open() as doc:
            page = doc.new_page()
            page.insert_text((30, 50), "P", fontsize=12)
            page.insert_text((38, 52), "lo", fontsize=8)
            page.insert_text((30, 75), "Q", fontsize=12)
            page.insert_text((30, 90), "2", fontsize=8)
            ok = dict(text="P\nlo", box=[25, 33, 80, 57])
            mismatch = dict(ok, text="P\nhi")
            multiline = dict(text="Q\n2", box=[25, 60, 80, 97])
            restore_cell_scripts(page, {"cells": [ok, mismatch, multiline]})
            self.assertEqual(ok["text"], "Plo")
            self.assertEqual(ok["script"], dict(kind="subscript", start=1, end=3))
            self.assertEqual(ok["source_text"], "P\nlo")
            self.assertEqual(mismatch["text"], "P\nhi")
            self.assertEqual(multiline["text"], "Q\n2")

    def test_detach_only_shared_outer_edges_confirmed_by_distinct_full_rules(self):
        from reqpilotx.application.extraction.program_cells import restore_grid_edges

        top = make_grid(1, [["A", "B"], ["3", "5"]])
        bottom = make_grid(1, [["C", "D"], ["7", "8"]])
        for g, delta_y in [(top, 0), (bottom, 90)]:
            for obj in [g, *g["cells"]]:
                x, y, r, b = obj["box"]
                obj["box"] = [x + 40, y + delta_y, r + 40, b + delta_y]
        with pymupdf.open() as doc:
            page = doc.new_page()
            for x, y in ((39, 90), (161, 90), (41, 180), (159, 180)):
                page.draw_line((x, y), (x, y + 40))
            rules = page.get_drawings()
            restore_grid_edges(bottom, rules, [bottom])
            self.assertEqual(bottom["box"], [40, 180, 160, 220])
            for part in (top, bottom):
                restore_grid_edges(part, rules, [top, bottom])
            self.assertEqual(top["box"], [39, 90, 161, 130])
            self.assertEqual(bottom["box"], [41, 180, 159, 220])
            self.assertEqual(bottom["cells"][0]["box"], [41, 180, 100, 200])
            self.assertEqual(bottom["cells"][0]["source_box"], [40, 180, 100, 200])
            self.assertEqual(bottom["cells"][1]["box"], [100, 180, 159, 200])
            self.assertEqual(bottom["source_box"], [40, 180, 160, 220])

    def test_competing_vertical_rules_are_not_a_proven_boundary(self):
        from reqpilotx.application.extraction.program_cells import restore_grid_edges

        part = make_grid(1, [["X", "Y"], ["1", "2"]])
        part["box"] = [40, 90, 160, 130]
        other = {"box": [40, 200, 160, 240]}
        with pymupdf.open() as doc:
            page = doc.new_page()
            for x in (39, 41):
                page.draw_line((x, 90), (x, 130))
            restore_grid_edges(part, page.get_drawings(), [other, part])
        self.assertEqual(part["box"], [40, 90, 160, 130])
        self.assertNotIn("source_box", part)

    def test_wrong_implicit_link_cannot_send_a_fragment_to_a_different_caption(self):
        self.append(
            make_grid(1, [["序号", "项目", "范围"], ["11", "P", "1 g"]]), "表 52 初测"
        )
        frag, other = self.append(
            make_grid(2, [["", "", "8 g"], ["12", "Q", "3 g"]], "g1"), "表 53 复测"
        )
        self.bind()
        for record in (frag, other):
            self.assertNotIn("continuation_of", record)
            self.assertNotIn("previous_table", record)
            self.assertNotIn("header_from", record)
            self.assertEqual(record["logical_table"], "T2")
            self.assertTrue(record.get("pending_binding"))
        self.assertNotIn("previous_table", self.grids["T2"])
        self.assertEqual(frag["text"], "8 g")

    def test_terminal_note_keeps_line_breaks_and_shared_scope(self):
        source = "注：仅用于预检。\n附注：样件须先预热。"
        g = make_grid(
            1, [["No.", "项目"], ["33", "X"], [source, ""]], merges=[(2, 0, 1, 2)]
        )
        main, note = self.append(g)
        self.bind()
        self.assertEqual(note["text"], source)
        self.assertEqual(note["shared_with"], [main["id"]])
        self.assertEqual(main["shared_notes"][0]["text"], source)

    def test_tolerance_grid_keeps_units_with_its_one_header(self):
        g = make_grid(
            1, [["测量值", "容差/Tolerance"], ["质量", "±0.001 g"], ["周期", "±0.05 s"]]
        )
        (row,) = self.append(g)
        self.bind()
        self.assertEqual(g["header_rows"], [1, 1])
        self.assertEqual(row["rows"], [1, 3])
        self.assertIn("±0.001 g", row["text"])
