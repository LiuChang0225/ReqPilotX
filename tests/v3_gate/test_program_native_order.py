"""Native table order, using only synthetic, in-memory PDF pages."""

import unittest

import pymupdf

from reqpilotx.application.extraction.program_native_order import restore_dense_cells


def cell(text, **fields):
    return dict(text=text, box=[20, 20, 250, 95], **fields)


class NativeOrder(unittest.TestCase):
    def test_raised_star_needs_an_adjacent_native_separator(self):
        for gap in (0, 9):
            with self.subTest(gap=gap), pymupdf.open() as pdf:
                page = pdf.new_page()
                page.insert_text((26, 56), "J7", fontsize=10)
                x = 26 + pymupdf.get_text_length("J7", fontsize=10)
                page.insert_text((x, 51), "*", fontsize=5)
                page.insert_text((x + 2 + gap, 56), "_ref", fontsize=10)
                source = cell("J7* ref\n_")
                restore_dense_cells(page, {"cells": [source]})
                if gap:
                    self.assertEqual(source, cell("J7* ref\n_"))
                else:
                    self.assertEqual(source["text"], "J7*_ref")
                    self.assertEqual(
                        source["script"], dict(kind="superscript", start=2, end=3)
                    )

    def test_enumeration_keeps_codes_and_underscores_on_their_own_line(self):
        with pymupdf.open() as pdf:
            page = pdf.new_page()
            for y, line in [
                (40, "1: Ready_To_Run"),
                (57, "2: Delay_On"),
                (74, "3: Stop"),
            ]:
                page.insert_text((28, y), line)
            source = "1: Ready To Run\n_ _\n2: Delay On\n_\n3: Stop"
            fixed = cell(source)
            mixed = cell("1: Ready To Run\n_\n2: Delay On\n_ _\n3: Stop")
            wrong = cell(source.replace("3:", "4:"))
            grid = {"cells": [fixed, mixed, wrong]}
            restore_dense_cells(page, grid)
            self.assertEqual(fixed["text"], "1: Ready_To_Run\n2: Delay_On\n3: Stop")
            self.assertEqual(fixed["source_text"], source)
            self.assertNotIn("source_text", mixed)
            self.assertNotIn("source_text", wrong)
            snapshot = fixed.copy()
            restore_dense_cells(page, grid)
            self.assertEqual(fixed, snapshot)

    def test_fragments_share_a_baseline_without_fusing_words(self):
        with pymupdf.open() as pdf:
            page = pdf.new_page()
            page.insert_text((28, 40), "SA:")
            page.insert_text((74, 40), "Mode_Select()")
            revised = cell("SA: Mode Select()\n_", source_text="first pass")
            restore_dense_cells(page, {"cells": [revised]})
            self.assertEqual(revised["text"], "SA: Mode_Select()")
            self.assertEqual(revised["source_text"], "first pass")

    def test_adjacent_lines_require_exact_left_to_right_weave_not_a_bag_of_glyphs(self):
        with pymupdf.open() as pdf:
            page = pdf.new_page()
            page.insert_text((27, 40), "AB12ms", fontname="cour", fontsize=9)
            page.insert_text((28, 51), "CD34Hz", fontname="cour", fontsize=9)
            source = "A C B D 1 3 2 4 m H s z"
            fixed = cell(source)
            swapped = cell(source.replace("1 3", "3 1"))
            missing = cell(source[:-1])
            restore_dense_cells(page, {"cells": [fixed, swapped, missing]})
            self.assertEqual(fixed["text"], "AB12ms\nCD34Hz")
            self.assertEqual(fixed["source_text"], source)
            self.assertNotIn("source_text", swapped)
            self.assertNotIn("source_text", missing)

    def test_rotation_tight_stack_and_true_blank_are_not_read_as_identifiers(self):
        for angle, dy, label in [(90, 16, "S_A"), (0, 4, "S_A"), (0, 16, "S A")]:
            with self.subTest(angle=angle, dy=dy, label=label), pymupdf.open() as pdf:
                page = pdf.new_page()
                page.insert_text((28, 40), label)
                if label == "S A":
                    page.insert_text((28, 48), "_")
                page.insert_text((28, 40 + dy), "5")
                page.set_rotation(angle)
                source = "S A\n_\n5"
                candidate = cell(source)
                restore_dense_cells(page, {"cells": [candidate]})
                self.assertEqual(candidate, cell(source))

    def test_independent_note_marks_do_not_become_digits_of_the_limit(self):
        with pymupdf.open() as pdf:
            page = pdf.new_page()
            cells = []
            for idx in range(1, 4):
                y = 40 + 22 * idx
                label = f"PER_ID<{idx * 7}"
                edge = 28 + pymupdf.get_text_length(label, fontsize=10)
                page.insert_text((28, y), label, fontsize=10)
                page.insert_text((edge, y - 6), str(idx), fontsize=5)
                cells.append(
                    dict(
                        text=label.replace("_", " ") + str(idx) + "\n_",
                        row=idx,
                        col=0,
                        box=[20, y - 14, 165, y + 5],
                    )
                )
            # No evidence in a table note, so a small exponent must remain ambiguous.
            original = [c.copy() for c in cells]
            restore_dense_cells(page, {"cells": cells})
            self.assertEqual(cells, original)
            cells.append(dict(text="Note 1: short\nNote 2: long", row=4, col=0))
            restore_dense_cells(page, {"cells": cells})
            for idx, c in enumerate(cells[:3], 1):
                self.assertEqual(c["text"], f"PER_ID<{idx * 7} {idx}")
                self.assertEqual(c["source_text"], original[idx - 1]["text"])
                mark = c["script"]
                self.assertEqual(mark["kind"], "superscript")
                self.assertEqual(c["text"][mark["start"] : mark["end"]], str(idx))
