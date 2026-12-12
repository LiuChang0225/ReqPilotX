"""Synthetic PDF glyph positions. No document names or recovered observations."""

import re
import unittest
from unittest.mock import patch

import pymupdf

from reqpilotx.application.extraction.program_cells import restore_cell_scripts


def sample(text):
    return {"text": text, "box": [10, 18, 150, 75]}


def stacked(page, upper="+3", lower="-1.2", reverse=False):
    # The operator may paint the unit and digits before the base glyph.
    page.insert_text((46 + max(len(upper), len(lower)) * 4.1, 50), "mm", fontsize=12)
    page.insert_text((44, 43), upper, fontsize=8)
    chars = list(enumerate(lower))
    for i, ch in reversed(chars) if reverse else chars:
        page.insert_text((44 + i * 4.1, 53), ch, fontsize=8)
    page.insert_text((30, 50), "24", fontsize=12)


class NativeGeometry(unittest.TestCase):
    def test_two_nonzero_bounds_and_reverse_drawing_order(self):
        for reverse in (False, True):
            with self.subTest(reverse=reverse), pymupdf.open() as pdf:
                page = pdf.new_page()
                stacked(page, reverse=reverse)
                text = "24+3\nmm\n-1.2"
                cell = sample(text)
                restore_cell_scripts(page, {"cells": [cell]})
                self.assertEqual(cell["source_text"], text)
                d = cell["deviation"]
                self.assertEqual(
                    [d[k] for k in ("nominal", "unit", "upper", "lower")],
                    ["24", "mm", "+3", "-1.2"],
                )
                self.assertLess(d["boxes"]["upper"][1], d["boxes"]["lower"][1])
                self.assertIn("24 mm", cell["text"])
                self.assertIn("上偏差 +3", cell["text"])
                self.assertIn("下偏差 -1.2", cell["text"])

    def test_zero_offset_does_not_append_a_digit(self):
        with pymupdf.open() as pdf:
            page = pdf.new_page()
            stacked(page, upper="0", lower="-7")
            cell = sample("240 mm\n-7")
            restore_cell_scripts(page, {"cells": [cell]})
            self.assertEqual(cell["deviation"]["nominal"], "24")
            self.assertEqual(cell["deviation"]["upper"], "0")
            self.assertNotIn("240", cell["text"])

    def test_conflicting_glyphs_or_bounds_require_review(self):
        for top, low, source in [
            ("0", "-7", "240 mm\n-8"),
            ("-4", "-1", "24-4 mm\n-1"),
        ]:
            with self.subTest(source=source), pymupdf.open() as pdf:
                page = pdf.new_page()
                stacked(page, top, low)
                cell = sample(source)
                restore_cell_scripts(page, {"cells": [cell]})
                self.assertTrue(cell.get("review_reason"))
                self.assertNotIn("deviation", cell)
                self.assertEqual(cell["text"], source)

    def test_private_symbol_requires_visible_horizontal_stroke(self):
        for shape in ("-", "+"):
            with self.subTest(shape=shape), pymupdf.open() as pdf:
                page = pdf.new_page()
                stacked(page, upper="0", lower=shape + "7")
                source = "0\n24\uf02d7mm"
                cell = sample(source)
                original = page.get_text

                def read(*args, **kwargs):
                    payload = original(*args, **kwargs)
                    for block in payload["blocks"]:
                        for line in block["lines"]:
                            for span in line["spans"]:
                                for ch in span.get("chars", []):
                                    if ch["c"] == shape:
                                        ch["c"] = "\uf02d"
                                        span["font"] = "Symbol"
                    return payload

                with patch.object(page, "get_text", side_effect=read):
                    restore_cell_scripts(page, {"cells": [cell]})
                if shape == "-":
                    self.assertEqual(cell["deviation"]["lower"], "-7")
                    self.assertEqual(cell["source_text"], source)
                else:
                    self.assertTrue(cell.get("review_reason"))
                    self.assertNotIn("deviation", cell)

    def test_ordinary_inline_and_separate_values_stay_unchanged(self):
        with pymupdf.open() as pdf:
            page = pdf.new_page()
            page.insert_text((30, 35), "24 mm", fontsize=12)
            page.insert_text((30, 56), "-7 mm", fontsize=12)
            cell = sample("24 mm\n-7 mm")
            restore_cell_scripts(page, {"cells": [cell]})
            self.assertEqual(cell, sample("24 mm\n-7 mm"))

    def test_pair_of_suffixes_rejoins_only_native_matching_symbols(self):
        with pymupdf.open() as pdf:
            page = pdf.new_page()
            x = 22
            for text, size, y in [
                ("P", 12, 50),
                ("lo", 8, 52),
                ("/Q", 12, 50),
                ("hi", 8, 52),
                (".", 12, 50),
            ]:
                page.insert_text((x, y), text, fontsize=size)
                x += pymupdf.get_text_length(text, fontsize=size)
            source = "P /Q .\nlo hi"
            cell = sample(source)
            mismatch = sample("P /Q .\nhi lo")
            restore_cell_scripts(page, {"cells": [cell, mismatch]})
            self.assertEqual(re.sub(r"\s+", "", cell["text"]), "Plo/Qhi.")
            self.assertEqual(cell["source_text"], source)
            self.assertEqual(
                [cell["text"][s["start"] : s["end"]] for s in cell["scripts"]],
                ["lo", "hi"],
            )
            self.assertEqual(mismatch["text"], "P /Q .\nhi lo")

    def test_multiple_baselines_keep_their_own_suffix_and_unchanged_spaces(self):
        with pymupdf.open() as pdf:
            page = pdf.new_page()
            page.insert_text((25, 33), "Data", fontsize=10)
            for y, suffix, val in [(48, "i", "22 W"), (63, "o", "15 W")]:
                page.insert_text((25, y), "P", fontsize=12)
                page.insert_text((33, y + 2), suffix, fontsize=8)
                page.insert_text((70, y), "=", fontsize=12)
                page.insert_text((98, y), val, fontsize=12)
            raw = "Data\nP  = 22 W\ni\nP = 15 W\no"
            cell = sample(raw)
            restore_cell_scripts(page, {"cells": [cell]})
            self.assertEqual(cell["text"], "Data\nPi  = 22 W\nPo = 15 W")
            self.assertEqual(cell["source_text"], raw)
            self.assertEqual(
                [cell["text"][s["start"] : s["end"]] for s in cell["scripts"]],
                ["i", "o"],
            )

    def test_small_offset_requires_half_size_letters(self):
        with pymupdf.open() as pdf:
            page = pdf.new_page()
            page.insert_text((30, 50), "P", fontsize=12)
            page.insert_text((38, 50.6), "in", fontsize=6)
            page.insert_text((43, 50), "> 3 W", fontsize=12)
            cell = sample("P > 3 W\nin")
            restore_cell_scripts(page, {"cells": [cell]})
            self.assertEqual(cell["text"], "Pin > 3 W")
            self.assertEqual(cell["script"]["kind"], "subscript")

    def test_shallow_letter_after_a_variable_needs_an_aligned_equation(self):
        for extension, offset, gap, tail, expected in [
            (" = 37W", 0, 0, "R", True),
            (" = 37W", 1.5, 0, "R", False),
            (" = 37W", 0, 1.5, "R", False),
            (" = 37W", 0, 0, "K", False),
            (" and 37W", 0, 0, "R", False),
        ]:
            with (
                self.subTest(extension=extension, offset=offset, gap=gap, tail=tail),
                pymupdf.open() as pdf,
            ):
                page = pdf.new_page()
                page.insert_text((25, 32), "Rated power", fontsize=10)
                main = "Operate at P"
                page.insert_text((25, 49), main, fontsize=10)
                x = 25 + pymupdf.get_text_length(main, fontsize=10) + gap
                page.insert_text((x, 49.5), "R", fontsize=6.5)
                x += pymupdf.get_text_length("R", fontsize=6.5)
                page.insert_text((x, 49 + offset), extension, fontsize=10)
                source = "Rated power\n" + main + extension + "\n" + tail
                cell = sample(source)
                restore_cell_scripts(page, {"cells": [cell]})
                if expected:
                    self.assertEqual(cell["text"], "Rated power\nOperate at PR = 37W")
                    self.assertEqual(cell["source_text"], source)
                    pos = cell["text"].index("PR") + 1
                    self.assertEqual(
                        cell["script"],
                        {"kind": "subscript", "start": pos, "end": pos + 1},
                    )
                else:
                    self.assertEqual(cell, sample(source))
