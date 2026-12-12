"""Independent printed-rule checks for falsely merged cells."""

import copy
import unittest

import pymupdf
from reqpilotx.application.extraction.program_cells import restore_cell_scripts
from reqpilotx.application.extraction.program_layout import grid


def table(page, mode):
    values = [
        ["Port", "Label", "Band", "Code"],
        ["J4", "First", "Low", "F0"],
        ["J5", "Second", "High", "F1"],
    ]
    cells = []
    left = 106 if mode == "narrow" else 55
    edges = [left, 135, 215, 295, 375]
    for x in edges:
        page.draw_line((x, 80), (x, 152))
    for row in (0, 2, 3):
        page.draw_line((left, 80 + 24 * row), (375, 80 + 24 * row))
    page.draw_line((135, 104), (295, 104))
    for j in (0, 3):
        x = edges[j]
        if mode in {"full", "narrow"}:
            page.draw_rect(
                (x + 0.5, 103.5, edges[j + 1] - 0.5, 104.5), color=None, fill=(0, 0, 0)
            )
        if mode == "underline":
            page.draw_line((x + 10, 104), (x + 45, 104))
    if mode == "narrow":
        edges[0] -= 3  # Page-wide snap displaced the captured left border.
    for i, row in enumerate(values):
        for j, value in enumerate(row):
            x = edges[j]
            y = 80 + i * 24
            page.insert_text((x + 7, y + 15), value, fontsize=9)
            if i == 1 and j in (0, 3):
                continue
            combined = i == 0 and j in (0, 3)
            rs = 2 if combined else 1
            text = value + "\n" + values[1][j] if combined else value
            cells.append(
                dict(
                    row=i,
                    col=j,
                    rs=rs,
                    cs=1,
                    box=[x, y, edges[j + 1], y + 24 * rs],
                    text=text,
                )
            )
    return grid([edges[0], 80, 375, 152], cells, "synthetic", 3, 4)


def framed_key(page):
    # A page rule extends across an illustrated key. The first reading
    # mistakes the margins for columns and pools both outer content columns.
    page.draw_line((25, 78), (325, 78))
    for x in (55, 135, 215, 295):
        page.draw_line((x, 80), (x, 152))
    for y in (80, 104, 128, 152):
        page.draw_line((55, y), (295, y))
    cells = []
    for j, x, stop, value in (
        (0, 25, 55, ""),
        (1, 55, 135, "X"),
        (3, 215, 295, "Blue\nGreen\nRed"),
        (4, 295, 325, ""),
    ):
        cells.append(dict(row=0, col=j, rs=3, cs=1, text=value, box=[x, 80, stop, 152]))
    for i, word in enumerate(("Blue", "Green", "Red")):
        y = 80 + i * 24
        page.draw_circle((94, y + 12), 9)
        if i == 1:
            page.insert_text((91, y + 15), "X", fontsize=8)
        page.insert_text((146, y + 15), str(i), fontsize=9)
        page.insert_text((229, y + 15), word, fontsize=9)
        cells.append(
            dict(row=i, col=2, rs=1, cs=1, text=str(i), box=[135, y, 215, y + 24])
        )
    g = grid([25, 80, 325, 152], cells, "framed", 3, 5)
    g["embedded"] = [{"kind": "图形", "box": [55, 80, 135, 152], "owner": [0, 1, 3, 1]}]
    return g


class PrintedBoundaries(unittest.TestCase):
    def test_unruled_margins_are_excluded_and_each_symbol_keeps_its_anchor(self):
        with pymupdf.open() as pdf:
            page = pdf.new_page()
            g = framed_key(page)
            restore_cell_scripts(page, g)
            self.assertEqual((g["rows"], g["cols"], len(g["cells"])), (3, 3, 9))
            self.assertEqual(
                [c["text"] for c in g["cells"] if c["col"] == 2],
                ["Blue", "Green", "Red"],
            )
            self.assertEqual(
                [e["owner"] for e in g["embedded"]],
                [[0, 0, 1, 1], [1, 0, 1, 1], [2, 0, 1, 1]],
            )
            self.assertEqual(g["source_grid"]["cols"], 5)
            self.assertEqual(g["source_grid"]["embedded"][0]["owner"], [0, 1, 3, 1])

    def test_unassigned_image_or_disputed_label_blocks_frame_replacement(self):
        for conflict in ("image", "glyph", "border"):
            with self.subTest(conflict=conflict), pymupdf.open() as pdf:
                page = pdf.new_page()
                g = framed_key(page)
                if conflict == "image":
                    g["embedded"].append(
                        {
                            "kind": "图片",
                            "box": [70, 90, 110, 113],
                            "owner": [0, 1, 3, 1],
                        }
                    )
                elif conflict == "glyph":
                    g["cells"][2]["text"] = "Blue\nGreen\nWhite"
                else:
                    page.draw_line((25, 80), (25, 152))
                restore_cell_scripts(page, g)
                self.assertEqual(g["cols"], 5)
                self.assertNotIn("source_grid", g)
                self.assertIn("跨行", g["cells"][2]["review_reason"])

    def test_column_ends_split_only_against_an_existing_row_and_matching_text(self):
        with pymupdf.open() as pdf:
            page = pdf.new_page()
            g = table(page, "full")
            restore_cell_scripts(page, g)
            keyed = {(c["row"], c["col"]): c for c in g["cells"]}
            self.assertEqual(len(keyed), 12)
            self.assertEqual(keyed[0, 0]["text"], "Port")
            self.assertEqual(keyed[1, 0]["text"], "J4")
            self.assertEqual(keyed[0, 3]["text"], "Code")
            self.assertEqual(keyed[1, 3]["text"], "F0")
            self.assertEqual(keyed[1, 3]["box"][1], keyed[0, 3]["box"][3])
            self.assertEqual(
                [(c["rs"], c["text"]) for c in g["source_merged_cells"]],
                [(2, "Port\nJ4"), (2, "Code\nF0")],
            )
            before = copy.deepcopy(g)
            restore_cell_scripts(page, g)
            self.assertEqual(g, before)

    def test_multiline_header_or_partial_underline_is_not_a_separator(self):
        for mode in ("merged", "underline"):
            with self.subTest(mode=mode), pymupdf.open() as pdf:
                page = pdf.new_page()
                g = table(page, mode)
                before = copy.deepcopy(g)
                restore_cell_scripts(page, g)
                self.assertEqual(g, before)

    def test_offset_narrow_column_uses_the_printed_local_edge(self):
        with pymupdf.open() as pdf:
            page = pdf.new_page()
            g = table(page, "narrow")
            restore_cell_scripts(page, g)
            self.assertEqual(len(g["cells"]), 12)
            self.assertAlmostEqual(g["cells"][0]["box"][0], 106, delta=0.5)
            self.assertEqual(g["source_merged_cells"][0]["box"][0], 103)

    def test_disputed_glyph_does_not_replace_the_first_capture(self):
        with pymupdf.open() as pdf:
            page = pdf.new_page()
            g = table(page, "full")
            g["cells"][0]["text"] = "Port\nJ8"
            restore_cell_scripts(page, g)
            self.assertEqual(g["cells"][0]["text"], "Port\nJ8")
            self.assertEqual(g["cells"][0]["rs"], 2)
            self.assertIn("跨行", g["cells"][0]["review_reason"])
            self.assertNotIn("source_merged_cells", g)
