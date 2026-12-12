"""Synthetic table borders, partial row captures and clipped text."""

from copy import deepcopy
import unittest

import pymupdf

from reqpilotx.application.extraction.program_cell_bounds import restore_clipped_cells


def grid(page, bottom=130, skip=None, *, missing_rule=None, closed=False):
    x, y = (30, 128, 230, 344), (30, 66, 98, 130)
    cells = []
    for col, xx in enumerate(x):
        if col != missing_rule:
            page.draw_line((xx, 30), (xx, 130))
    for yy in y[1:3]:
        page.draw_line((30, yy), (344, yy))
    if closed:
        page.draw_line((30, bottom), (344, bottom))
    for r in range(3):
        for c in range(3):
            if (r, c) != skip:
                cells.append(
                    dict(
                        row=r,
                        col=c,
                        rs=1,
                        cs=1,
                        text="",
                        box=[x[c], y[r], x[c + 1], min(y[r + 1], bottom)],
                    )
                )
            if r != 0 or skip != (r, c):
                page.draw_line((x[c], 30), (x[c + 1], 30))
            if r == 2 and skip != (r, c):
                page.draw_line((x[c], 130), (x[c + 1], 130))
    return dict(box=[30, 30, 344, bottom], cells=cells, rows=3, cols=3)


class CellBounds(unittest.TestCase):
    def test_disputed_first_read_is_never_extended_by_a_familiar_suffix(self):
        with pymupdf.open() as pdf:
            page = pdf.new_page()
            g = grid(page, 120)
            page.insert_text((132, 112), "Allowed: 13", fontsize=9)
            page.insert_text((132, 125), "samples", fontsize=9)
            c = g["cells"][-2]
            c["text"] = "Allowed: 31"
            restore_clipped_cells(page, g)
            self.assertEqual(c["text"], "Allowed: 31")
            self.assertTrue(c.get("review_reason"))
            self.assertEqual(c["review_box"], c["box"])

    def test_unsupported_vertical_text_in_a_missing_slot_carries_a_review_range(self):
        with pymupdf.open() as pdf:
            page = pdf.new_page()
            g = grid(page, skip=(0, 1))
            page.insert_text((154, 57), "D3", fontsize=9, rotate=90)
            restore_clipped_cells(page, g)
            c = g["cells"][1]
            self.assertEqual(c["text"], "")
            self.assertTrue(c.get("review_reason"))
            self.assertEqual(c["review_box"], c["box"])

    def test_cut_row_needs_both_rails_and_a_complete_physical_bottom(self):
        for closed in (False, True):
            with self.subTest(closed=closed), pymupdf.open() as pdf:
                page = pdf.new_page()
                g = grid(page, 120, closed=closed)
                page.insert_text((132, 112), "Warm mode", fontsize=9)
                page.insert_text((132, 125), "no drift allowed", fontsize=9)
                page.insert_text((132, 149), "Next section", fontsize=9)
                c = g["cells"][-2]
                c["text"] = "Warm mode"
                restore_clipped_cells(page, g)
                if closed:
                    self.assertEqual(c["text"], "Warm mode")
                    self.assertEqual(g["box"][3], 120)
                else:
                    self.assertEqual(c["text"], "Warm mode\nno drift allowed")
                    self.assertEqual(c["source_text"], "Warm mode")
                    self.assertEqual(c["source_box"][3], 120)
                    self.assertEqual(g["box"][3], 130)
                    self.assertEqual(
                        [row["box"][3] for row in g["cells"][-3:]], [130] * 3
                    )

    def test_row_holes_only_use_proven_column_intervals(self):
        for r in (0, 2):
            with self.subTest(row=r), pymupdf.open() as pdf:
                page = pdf.new_page()
                g = grid(page, skip=(r, 1))
                page.insert_text((132, 50 if not r else 122), "Aux flag", fontsize=9)
                restore_clipped_cells(page, g)
                c = g["cells"][r * 3 + 1]
                self.assertEqual((c["row"], c["col"], c["text"]), (r, 1, "Aux flag"))
                self.assertEqual(c["box"][::2], [128, 230])
                self.assertEqual(c["source_text"], "")
                snapshot = deepcopy(g)
                restore_clipped_cells(page, g)
                self.assertEqual(g, snapshot)

    def test_no_cell_guessed_over_an_existing_span_or_missing_rule(self):
        for merged in (False, True):
            with self.subTest(merged=merged), pymupdf.open() as pdf:
                page = pdf.new_page()
                g = grid(page, skip=(0, 1), missing_rule=1)
                page.insert_text((132, 50), "Other field", fontsize=9)
                if merged:
                    g["cells"][0].update(
                        cs=2, box=[30, 30, 230, 66], text="Other field"
                    )
                restore_clipped_cells(page, g)
                self.assertEqual(len(g["cells"]), 8)
                self.assertEqual(
                    any(c.get("review_reason") for c in g["cells"]), not merged
                )

    def test_blank_painted_region_never_supplies_a_hidden_limit(self):
        for hidden in (False, True):
            with self.subTest(hidden=hidden), pymupdf.open() as pdf:
                page = pdf.new_page()
                g = grid(page)
                c = g["cells"][0]
                first = "X P 6 units"
                page.insert_text((34, 43), first, fontsize=9)
                if hidden:
                    page.draw_rect((32, 32, 124, 47), color=None, fill=(1, 1, 1))
                page.insert_text((34, 59), "Visible row", fontsize=9)
                c["text"] = first + "\nVisible row"
                restore_clipped_cells(page, g)
                if hidden:
                    self.assertEqual(c["text"], "Visible row")
                    self.assertEqual(c["source_text"], first + "\nVisible row")
                    self.assertTrue(c["review_reason"])
                else:
                    self.assertEqual(c["text"], first + "\nVisible row")
                    self.assertNotIn("review_reason", c)
