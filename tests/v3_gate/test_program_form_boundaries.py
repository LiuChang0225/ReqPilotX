"""All source layouts in this file are invented, including the row keys."""

import unittest
import pymupdf

from reqpilotx.application.extraction.program_rows import (
    table_records,
    bind_table_context,
)
from reqpilotx.application.extraction.program_seams import record_open_edges
from test_program_table_fidelity import make_grid


class MixedForm(unittest.TestCase):
    def setUp(self):
        self.items = []
        self.grids = {}
        self.warnings = []

    def add(self, g, drawings=(), page=None):
        key = g["ref"]
        records = table_records(g, key, self.grids, self.warnings, page=page)
        record_open_edges(g, drawings)
        self.grids[key] = g
        for i, r in enumerate(records):
            r.update(id=key + "-" + str(i), page=g["page"], method="PDF")
            if r.get("row_key"):
                g["last_record"] = r["id"]
            self.items.append(r)
        return records

    def bind(self):
        bind_table_context(self.items, self.grids, self.warnings)

    def test_own_condition_does_not_enter_the_header_of_every_subject(self):
        head = ["序号", "通道", "值"]
        g = make_grid(
            1,
            [
                ["2）前置要求\n不得短接信号。", "", ""],
                head,
                ["1", "A", "2 V"],
                ["2", "B", "3 V"],
                ["3）校验", "", ""],
                ["序号", "灯", "频率"],
                ["1", "黄", "5 Hz"],
            ],
            merges=[(0, 0, 1, 3), (4, 0, 1, 3)],
        )
        clause, a, b, title, c = self.add(g)
        self.assertEqual(clause["table_role"], "section_content")
        self.assertIn("短接", clause["text"])
        self.assertEqual(title["table_role"], "section")
        self.assertEqual(
            [r["header_rows"] for r in (a, b, c)], [[2, 2], [2, 2], [6, 6]]
        )
        self.assertNotIn("短接", a["context"] + b["context"] + c["context"])
        self.assertNotIn("通道", c["context"])
        self.assertIn("校验", c["context"])
        self.assertEqual(c["rows"], [7, 7])
        self.assertFalse(self.warnings)

    def test_separate_subclauses_only_if_second_reading_matches_physical_lines(self):
        with pymupdf.open() as doc:
            page = doc.new_page()
            s = ["2) Channels", "2.1 Alpha", "2.2 Beta"]
            for j, t in enumerate(s):
                page.insert_text((8, 95.5 + j * 6.4), t, fontsize=5)
            g = make_grid(
                1,
                [["\n".join(s), "", ""], ["序号", "接口", "值"], ["1", "A", "2 V"]],
                merges=[(0, 0, 1, 3)],
            )
            items = self.add(g, page=page)
            self.assertEqual([r["text"] for r in items[:3]], s)
            self.assertTrue(all(r["rows"] == [1, 1] for r in items[:3]))
            self.assertLess(items[0]["box"][3], items[2]["box"][1])

    def test_unreadable_same_cell_heading_does_not_force_a_split(self):
        g = make_grid(
            1,
            [
                ["1）电压\n附带条件\n2）电流", "", ""],
                ["编号", "接口", "值"],
                ["2", "B", "2 A"],
            ],
            merges=[(0, 0, 1, 3)],
        )
        a, b = self.add(g)
        self.bind()
        self.assertIn("段落分界", a["review_reason"])
        self.assertIn("2）", a["text"])
        self.assertNotIn("review_reason", b)

    def test_blank_full_width_figure_has_anchor_and_not_an_invented_value(self):
        g = make_grid(
            1,
            [
                ["序号", "输入", "输出"],
                ["1", "低", "高"],
                ["4）方框图", "", ""],
                ["", "", ""],
            ],
            merges=[(2, 0, 1, 3), (3, 0, 1, 3)],
        )
        g["embedded"] = [dict(owner=[3, 0, 1, 3], box=[4, 151, 57, 168])]
        a, t, f = self.add(g)
        self.assertEqual(
            (t["table_role"], f["table_role"]), ("section", "section_figure")
        )
        self.assertEqual(f["text"], "")
        self.assertEqual(f["rows"], [4, 4])
        self.assertEqual(f["context"], t["text"])
        self.assertNotIn(t["text"], a["text"])

    def test_header_at_page_foot_requires_matching_edges_and_contiguous_keys(self):
        first = make_grid(
            1, [["1）定义", "", ""], ["序号", "标识", "说明"]], merges=[(0, 0, 1, 3)]
        )
        first["box"][3] = 745
        title, head = self.add(first)
        self.assertEqual(head["table_role"], "header")
        second = make_grid(
            2,
            [
                ["1", "x", "low"],
                ["2", "y", "high"],
                ["2）校验", "", ""],
                ["序号", "阈值", "信号"],
                ["1", "5 V", "off"],
            ],
            merges=[(2, 0, 1, 3)],
        )
        a, b, title, c = self.add(second)
        self.assertEqual((a["header_from"], a["header_rows"]), ("g1", [2, 2]))
        self.assertEqual(c["header_rows"], [4, 4])
        self.assertNotIn("校验", b["context"])
        second["cells"][1]["box"][0] += 12
        suspect = table_records(second, "other", {"g1": first}, [])[0]
        self.assertTrue(suspect.get("pending_binding"))
        self.assertNotIn("header_from", suspect)

    def test_disputed_header_and_shared_body_block_only_affected_items(self):
        g = make_grid(
            1,
            [
                ["编号", "接口", "时限"],
                ["1", "A", ""],
                ["2", "B", ""],
                ["3）电压", "", ""],
                ["编号", "通道", "上限"],
                ["1", "D", "4"],
            ],
            merges=[(3, 0, 1, 3)],
        )
        g["cells"][2]["review_reason"] = "偏差不清"
        g["children"] = [
            dict(owner=[5, 1, 1, 1], cells=[dict(row=1, col=0, rs=3, cs=1, text="x")])
        ]
        a, b, title, c = self.add(g)
        self.bind()
        self.assertIn("偏差不清", a["review_reason"])
        self.assertIn("偏差不清", b["review_reason"])
        self.assertNotIn("review_reason", title)
        self.assertIn("第2至4行", c["review_reason"])
        self.assertNotIn("偏差", c["review_reason"])

    @staticmethod
    def rule(y, x):
        return {
            "rect": pymupdf.Rect(x, y, 240, y + 0.25),
            "type": "f",
            "fill": (0, 0, 0),
        }

    def forward(self, closed=False, interrupted=False):
        g = make_grid(
            1,
            [
                ["编号", "对象", "步骤", "限值"],
                ["4", "A", "准备", "1"],
                ["", "", "读取", "5"],
                ["", "", "清洁", "2"],
            ],
            merges=[(1, 0, 2, 1), (1, 1, 2, 1)],
        )
        _main, tail = self.add(
            g, [self.rule(150, 0), self.rule(170, 0 if closed else 120)]
        )
        if interrupted:
            self.items.append(dict(kind="正文", page=1, text="独立段落"))
        h = make_grid(
            2,
            [["6", "B", "校准", "2"], ["", "", "恢复", "5"], ["7", "C", "存储", "6"]],
            "g1",
            [(0, 0, 2, 1), (0, 1, 2, 1)],
        )
        owner, _next = self.add(h, [self.rule(90, 120), self.rule(130, 0)])
        self.bind()
        return tail, owner

    def test_open_identity_columns_allow_preceding_steps_despite_skipped_number(self):
        tail, owner = self.forward()
        self.assertEqual(tail["continuation_of"], owner["id"])
        self.assertEqual(tail["continuation_side"], "before")
        self.assertNotIn("pending_binding", tail)
        self.assertNotIn("归属待核", tail["context"])
        self.assertEqual(owner["row_key"], "6")
        self.assertEqual(len(self.warnings), 1)
        self.assertIn("4 → 6", self.warnings[0][1])

    def test_subhead_inside_a_merged_number_does_not_escape_its_parent(self):
        g = make_grid(
            1,
            [
                ["序号", "通道", "要求", "备注"],
                ["1", "滤波", "模式", ""],
                ["", "项目", "考核值", "单位"],
                ["", "低频", "12", "Hz"],
                ["", "高频", "30", "Hz"],
                ["2", "电源", "5 V", "工作"],
            ],
            merges=[(1, 0, 4, 1)],
        )
        a, b = self.add(g)
        self.bind()
        self.assertEqual(a["rows"], [2, 5])
        self.assertIn("组内", a["review_reason"])
        self.assertIn("低频", a["text"])
        self.assertIn("通道", b["context"])
        self.assertNotIn("考核值", b["context"])
        self.assertNotIn("高频", b["context"])

    def test_closed_rule_is_not_a_continuation(self):
        tail, owner = self.forward(closed=True)
        self.assertTrue(tail.get("pending_binding"))
        self.assertNotIn("continuation_of", tail)

    def test_intervening_paragraph_prevents_link(self):
        tail, owner = self.forward(interrupted=True)
        self.assertTrue(tail.get("pending_binding"))
        self.assertNotIn("continuation_of", tail)

    def test_terminal_steps_belong_to_preceding_key(self):
        g = make_grid(
            1,
            [
                ["编号", "对象", "步骤", "限值"],
                ["8", "A", "准备", "1"],
                ["", "", "读取", "5"],
            ],
            merges=[(1, 0, 2, 1), (1, 1, 2, 1)],
        )
        (a,) = self.add(g, [self.rule(110, 0), self.rule(150, 120)])
        h = make_grid(2, [["", "", "恢复", "4"], ["9", "B", "读取", "7"]], "g1")
        piece, _next = self.add(h, [self.rule(90, 120), self.rule(110, 0)])
        self.bind()
        self.assertEqual(piece["continuation_of"], a["id"])
        self.assertEqual(piece["continuation_side"], "after")
        self.assertFalse(self.warnings)
