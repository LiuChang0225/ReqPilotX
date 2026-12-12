"""Synthetic checks for review unit boundaries. No customer files or providers."""

import unittest
from unittest.mock import patch

import pymupdf
from reqpilotx.application.extraction.program_items import (
    align_identifiers,
    extract_formulae,
    mark_running_headers,
    native_grid_coordinates,
    restore_cell_lines,
)
from reqpilotx.application.extraction.program_ocr import (
    corroborate_degree,
    verify_homoglyphs,
)
from reqpilotx.application.extraction.program_rows import table_records
from reqpilotx_server.application import program_analysis as ai


def grid(data, page=1, link=None):
    n = len(data[0])
    return {
        "page": page,
        "ref": f"p{page}",
        "continues": link,
        "rows": len(data),
        "cols": n,
        "box": [0, 0, n * 55, len(data) * 20],
        "cells": [
            {
                "row": i,
                "col": j,
                "rs": 1,
                "cs": 1,
                "text": s,
                "box": [j * 55, i * 20, j * 55 + 55, i * 20 + 20],
            }
            for i, row in enumerate(data)
            for j, s in enumerate(row)
        ],
    }


class TableRoles(unittest.TestCase):
    def setUp(self):
        self.warn = []
        self.grids = {}

    def split(self, g):
        key = "T" + str(g["page"])
        output = table_records(g, key, self.grids, self.warn)
        self.grids[key] = g
        for i, r in enumerate(output):
            r.update(page=g["page"], id=f"{key}-{i}", section="")
            if r.get("row_key"):
                g["last_record"] = r["id"]
        return output

    def test_inherit_header_but_never_guess_missing_numbers(self):
        h = self.split(
            grid([["序号", "项目", "方法"], ["1", "A", "a"], ["2", "B", "b"]])
        )
        b = self.split(
            grid(
                [
                    ["", "", "b2"],
                    ["3", "C", "c"],
                    ["4（可选）", "D", "d"],
                    ["5", "E", "e"],
                ],
                2,
                "p1",
            )
        )
        c = self.split(grid([["7", "G", "g"], ["8", "H", "h"]], 3, "p2"))
        self.assertEqual(b[0]["continuation_of"], h[-1]["id"])
        self.assertEqual([r["row_key"] for r in b[1:]], ["3", "4（可选）", "5"])
        self.assertEqual(c[0]["header_from"], "T1")
        self.assertEqual(c[0]["refs"], ["p3", "p1"])
        self.assertIn("5 → 7", self.warn[0][1])
        projected = ai.analysis_records({"items": h + b + c})
        self.assertEqual(len(projected), 7)
        self.assertEqual(projected[1]["text"], "2 | B | b\nb2")
        self.assertNotIn("b2", h[-1]["text"])
        self.assertNotIn("b2", projected[2]["text"])

    def test_reject_unlinked_fragment(self):
        with self.assertRaises(ValueError):
            ai.analysis_records({"items": [{"continuation_of": "absent"}]})

    def test_layout_and_reset_break_implicit_inheritance(self):
        for change in ("reset", "columns", "spacing", "missing"):
            with self.subTest(change=change):
                self.setUp()
                self.split(grid([["No", "Name", "Unit"], ["2", "A", "V"]]))
                g = grid([["3", "B", "V"], ["4", "C", "V"]], 2, "p1")
                if change == "reset":
                    g["cells"][0]["text"] = "1"
                if change == "columns":
                    g = grid([["3", "B"], ["4", "C"]], 2, "p1")
                if change == "spacing":
                    for c in g["cells"]:
                        if c["col"] == 1:
                            c["box"][0] += 17
                if change == "missing":
                    g["continues"] = None
                out = self.split(g)
                self.assertEqual(len(out), 1)
                self.assertNotIn("row_key", out[0])

    def test_header_only_then_explicit_new_header(self):
        self.split(grid([["序号", "名称"]]))
        self.assertEqual(
            self.split(grid([["6", "A"], ["7", "B"]], 2, "p1"))[0]["row_key"], "6"
        )
        new = self.split(grid([["序号", "名称"], ["1", "new"]], 3, "p2"))
        self.assertEqual(new[0]["header_from"], "T3")
        self.assertEqual(new[0]["row_key"], "1")

    def test_semantics_over_numbers(self):
        for h in (
            ["Hex", "定义"],
            ["位序号", "定义"],
            ["序号", "物料清单"],
            ["序号", "零件号"],
            ["序号", "官方网站"],
            ["量级", "范围"],
        ):
            out = self.split(grid([h, ["1", "A"], ["2", "B"], ["3", "C"], ["4", "D"]]))
            self.assertEqual(len(out), 1, h)
            self.assertNotIn("row_key", out[0])
        actions = self.split(
            grid([["Value", "Required Action"], ["0x01", "return"], ["0x02", "stop"]])
        )
        self.assertEqual(len(actions), 2)

    def test_sparse_parameters_keep_column_positions(self):
        r = self.split(
            grid(
                [
                    ["参数", "最小值", "最大值", "单位"],
                    ["a", "", "30", "ms"],
                    ["b", "1", "", "V"],
                ]
            )
        )
        a, b = ai.analysis_records({"items": r, "tables": self.grids})
        self.assertIn("列3=30", a["context"])
        self.assertIn("列2=1", b["context"])
        self.assertNotIn("列3=30", r[0]["context"])
        self.assertEqual(a["text"], "a | 30 | ms")
        q = self.split(
            grid([["项目", "判据", "频率"], ["a", ">95%", "每批"], ["b", "<3", "每天"]])
        )
        self.assertEqual(q[1]["text"], "b | <3 | 每天")

    def test_shared_note_and_separate_combined_limit(self):
        g = grid(
            [
                ["序号", "对象", "限值"],
                ["1", "A", "2"],
                ["2", "B", "4"],
                ["上述两种物质之和≤5", "", ""],
            ]
        )
        g["cells"][-3]["cs"] = 1
        a, b, limit = self.split(g)
        self.assertNotIn("≤5", b["text"])
        for r in [a, b]:
            self.assertIn("≤5", r["context"])
        self.assertIn("≤5", limit["text"])
        self.assertIn("第1至1列", limit["context"])
        self.assertNotIn("row_key", limit)
        s = self.split(
            grid([["编号", "描述"], ["1", "A"], ["2", "B"], ["注：仅限湿区", ""]])
        )
        self.assertIn("仅限湿区", s[0]["context"])

    def test_stop_at_merged_boundary(self):
        g = grid(
            [["编号", "名称", "条件"], ["7", "A", "1"], ["", "", "2"], ["", "B", "3"]]
        )
        g["cells"][3]["rs"] = 2
        a, tail = self.split(g)
        self.assertEqual(a["rows"], [2, 3])
        self.assertTrue(tail["pending_binding"])
        self.assertIn("归属", self.warn[0][1])
        self.assertNotIn("B", a["text"])
        with patch.object(ai, "invoke", side_effect=AssertionError):
            result = {}
            ai.run_analysis(
                {"items": [tail]}, None, [], result, lambda x: None, lambda *x: None
            )
            self.assertEqual(result[tail["id"]]["category"], "待判定")

    @patch("reqpilotx.application.extraction.program_ocr.reread_crop")
    def test_glyph_correction_requires_whole_line_agreement(self, read):
        line = {"text": "输人电压 12 V", "box": [10, 20, 160, 30]}
        read.return_value = ("输入电压 24 V", 0.998)
        verify_homoglyphs(None, line)
        self.assertTrue(line["ambiguous_glyph"])
        self.assertEqual(line["text"], "输人电压 12 V")
        read.return_value = ("输入电压 12 V", 0.98)
        new = {"text": line["text"], "box": line["box"]}
        verify_homoglyphs(None, new)
        self.assertEqual(new["text"], "输入电压 12 V")
        self.assertEqual(new["first_read"], line["text"])

    @patch("reqpilotx_server.application.program_analysis.invoke")
    def test_wrong_edition_cannot_prove_compliance(self, invoke):
        quote = "按本条执行 12 V 测试"
        ev = {"file": "Q-EX J55.2-2021.pdf", "loc": "P1", "text": quote}
        item = {"id": "one", "text": "按 Q/EX J55.2—2024 测试", "evidence": {"K1": ev}}
        invoke.return_value = {
            "rows": [
                {
                    "id": "one",
                    "status": "符合",
                    "reason": "test",
                    "ref": "K1",
                    "quote": quote,
                }
            ]
        }
        result = ai.decision(None, [item], True)["one"]
        self.assertEqual(result["status"], "证据不足")
        self.assertIn("2021", result["analysis"])
        ev["file"] = "Q-EX J55.2-2024.pdf"
        self.assertEqual(ai.decision(None, [item], True)["one"]["status"], "符合")
        item["text"] = "ISO 12345-2:2022"
        ev["file"] = "ISO 12345-3:2020.pdf"
        self.assertFalse(ai.citation_conflict(item, ev, quote))
        ev["file"] = "ISO 12345-2:2020.pdf"
        self.assertTrue(ai.citation_conflict(item, ev, quote))
        self.assertFalse(ai.citation_conflict(item, ev, "ISO 12345-2:2022"))

    @patch("reqpilotx.application.extraction.program_ocr.reread_crop")
    def test_duplicate_degree_needs_the_same_value(self, read):
        line = {"text": "（环境温度40°℃时测试", "box": [10, 20, 160, 30]}
        read.return_value = ("(环境温度 80 ℃ 时测试", 0.99)
        corroborate_degree(None, line)
        self.assertEqual(line["text"], "（环境温度40°℃时测试")
        read.return_value = ("(环境温度 40 ℃ 时测试", 0.99)
        corroborate_degree(None, line)
        self.assertEqual(line["text"], "（环境温度40℃时测试")

    @patch("reqpilotx.application.extraction.program_ocr.reread_crop")
    def test_temperature_tolerance_keeps_its_sign_and_brackets(self, read):
        line = {"text": "环境（35±2）°℃下", "box": [10, 20, 160, 30]}
        read.return_value = ("环境(35±2) ℃下", 0.97)
        corroborate_degree(None, line)
        self.assertEqual(line["text"], "环境（35±2）℃下")
        ambiguous = {"text": "环境（35±2）°℃下", "box": line["box"]}
        read.return_value = ("环境(35+2) ℃下", 0.97)
        corroborate_degree(None, ambiguous)
        self.assertTrue(ambiguous["ambiguous_glyph"])

    def test_interleaved_rows_need_equal_glyphs_and_ordered_baselines(self):
        with pymupdf.open() as doc:
            page = doc.new_page()
            page.insert_text((50, 61), "工作温度范围", fontname="china-s", fontsize=8)
            page.insert_text((50, 71), "环境条件限定", fontname="china-s", fontsize=8)
            broken = "工 环 作 境 温 条 度 件 范 限 围 定"
            cell = {"box": [45, 48, 135, 79], "text": broken}
            bad = {**cell, "text": broken + "9"}
            restore_cell_lines(page, {"cells": [cell, bad]})
            self.assertEqual(cell["text"], "工作温度范围\n环境条件限定")
            self.assertEqual(cell["source_text"], broken)
            self.assertNotIn("source_text", bad)

    def test_identifier_uses_same_glyphs_only(self):
        with pymupdf.open() as doc:
            page = doc.new_page()
            page.insert_text((55, 70), "A_Test_1")
            cell = {"box": [49, 52, 150, 80], "text": "A Test 1\n_ _"}
            grid = {"cells": [cell]}
            align_identifiers(page, grid)
            self.assertEqual(cell["text"], "A_Test_1")
            self.assertEqual(cell["source_text"], "A Test 1\n_ _")
            cell["text"] = "A Test 2 _ _"
            align_identifiers(page, grid)
            self.assertEqual(cell["text"], "A Test 2 _ _")

    def test_repeated_page_headers_stay_out_of_body(self):
        lines = [
            {
                "page": n,
                "method": "OCR",
                "kind": "正文",
                "box": [10, 45, 80, 55],
                "text": "Confidential",
            }
            for n in (1, 2, 3)
        ]
        lines.append({**lines[0], "box": [10, 95, 80, 105]})
        lines.append({**lines[0], "text": "Document title"})
        mark_running_headers(lines, {1: 800, 2: 800, 3: 800})
        self.assertEqual([r["kind"] for r in lines], ["页眉"] * 3 + ["正文"] * 2)

    def test_display_grid_rotation_exactly_once(self):
        with pymupdf.open() as doc:
            page = doc.new_page(width=440, height=680)
            page.set_rotation(90)
            g = {"box": [40, 70, 610, 260], "cells": [{"box": [40, 70, 90, 85]}]}
            item = {"box": list(g["box"])}
            native_grid_coordinates(page, g, [item])
            native_grid_coordinates(page, g, [item])
            self.assertEqual(
                list(pymupdf.Rect(item["box"]) * page.rotation_matrix),
                [40, 70, 610, 260],
            )
            self.assertEqual(item["box"], g["box"])
            self.assertEqual(
                list(pymupdf.Rect(g["cells"][0]["box"]) * page.rotation_matrix),
                [40, 70, 90, 85],
            )

    def test_numbered_fraction_needs_a_bar_and_both_levels(self):
        with pymupdf.open() as doc:
            page = doc.new_page()
            lines = [
                {"text": s, "box": box, "ref": str(i)}
                for i, (s, box) in enumerate(
                    [
                        ("Y =", [40, 45, 60, 54]),
                        ("a", [70, 40, 80, 49]),
                        ("b", [71, 52, 79, 59]),
                        ("公式（1）", [160, 44, 207, 56]),
                        ("next", [40, 80, 90, 90]),
                    ]
                )
            ]
            self.assertEqual(extract_formulae(page, lines), [])
            page.draw_line((65, 50), (85, 50))
            out = extract_formulae(page, lines)
            self.assertEqual(len(out), 1)
            self.assertEqual(out[0]["kind"], "公式")
            self.assertEqual(len(out[0]["refs"]), 4)
            self.assertEqual(lines[0]["text"], "next")


if __name__ == "__main__":
    unittest.main()
