"""Mixed roles and conditions are checked on invented tables and clauses."""

import unittest

from reqpilotx.application.extraction.program_rows import (
    table_records,
    bind_table_context,
)
from reqpilotx.application.extraction.program_list_context import bind_list_context
from test_program_table_fidelity import make_grid


def paragraph(i, text, x, page=1, section="Test area"):
    return dict(
        id=f"A{i}",
        kind="正文",
        text=text,
        page=page,
        method="PDF",
        box=[x, 30, x + 75, 45],
        section=section,
    )


class ListScope(unittest.TestCase):
    def test_complementary_branches_across_pages(self):
        a, b, c, d, e = [
            paragraph(1, "a) Sleep mode\n若缺少电池：", 30),
            paragraph(2, "1) 电源关闭；", 45),
            paragraph(3, "2) 设备立即断开。", 45, 2),
            paragraph(4, "若已接通电池：", 30, 2),
            paragraph(5, "3) 设备保持工作。", 45, 2),
        ]
        bind_list_context([a, b, c, d, e])
        self.assertEqual([r["id"] for r in c["references"]], ["A1", "A2"])
        self.assertIn("电源关闭", c["context"])
        self.assertNotIn("缺少", e["context"])
        self.assertIn("已接通", e["context"])
        self.assertEqual(e["text"], "3) 设备保持工作。")

    def test_different_numbers_margins_sections_and_pages_stop_scope(self):
        for fragment in [
            paragraph(3, "3) 重置", 48),
            paragraph(3, "2) 重置", 29),
            paragraph(3, "2) 重置", 48, 2, "Next"),
            paragraph(3, "2) 重置", 48, 3),
        ]:
            with self.subTest(fragment=fragment):
                bind_list_context(
                    [
                        paragraph(1, "仅限测试：", 30),
                        paragraph(2, "1) 保持；", 48),
                        fragment,
                    ]
                )
                self.assertNotIn("context", fragment)

    def test_unconfirmed_reading_never_supplies_condition(self):
        a = paragraph(1, "仅限环路：", 30)
        b = paragraph(2, "a) 待检", 46)
        a["review_reason"] = "难辨"
        bind_list_context([a, b])
        self.assertNotIn("references", b)


class ProtocolTables(unittest.TestCase):
    def setUp(self):
        self.grids = {}
        self.items = []
        self.warnings = []

    def rows(self, g, title=""):
        key = g["ref"]
        if title:
            self.items.append(
                dict(
                    kind="表题",
                    text=title,
                    id=key + "cap",
                    page=g["page"],
                    box=[0, 60, 100, 85],
                )
            )
        records = table_records(g, key, self.grids, self.warnings)
        self.grids[key] = g
        for j, r in enumerate(records):
            r.update(page=g["page"], id=f"{key}-{j}")
        self.items.extend(records)
        return records

    def bind(self):
        bind_table_context(self.items, self.grids, self.warnings)

    def test_tx_and_rx_preserve_opposite_directions_and_reject_unknown_terms(self):
        data = [
            ["工作状态", "Tx", "Rx", "描述"],
            ["A", "禁止", "使能", "只接收"],
            ["B", "使能", "禁止", "只发送"],
        ]
        a, b = self.rows(make_grid(1, data))
        self.assertEqual(a["row_key"], "A")
        self.assertIn("禁止 | 使能", a["text"])
        self.assertIn("使能 | 禁止", b["text"])
        data[-1][2] = "等待"
        self.assertEqual(len(self.rows(make_grid(2, data))), 1)

    def test_timeout_and_performance_are_not_interchangeable(self):
        a, b = self.rows(
            make_grid(
                1,
                [
                    ["参数", "增强型诊断", ""],
                    ["", "超时值", "性能要求"],
                    ["x_run", "25 ms", "—"],
                    ["y_init", "—", "<10 ms"],
                ],
                merges=[(0, 0, 2, 1), (0, 1, 1, 2)],
            )
        )
        self.assertEqual([a["header_rows"], b["header_rows"]], [[1, 2], [1, 2]])
        self.assertEqual(b["text"], "y_init | — | <10 ms")
        self.assertNotIn("25", b["context"])

    def test_conditional_note_targets_only_its_marked_code(self):
        g = make_grid(
            1,
            [
                ["Hex", "Cvt", "Error Text"],
                ["A1", "M", "如果异常则返回对应码。"],
                ["B2", "C1", "如果超时则发送状态。"],
                ["C1：仅限北区。", "", ""],
            ],
            merges=[(3, 0, 1, 3)],
        )
        a, b, n = self.rows(g)
        self.bind()
        self.assertNotIn("shared_notes", a)
        self.assertNotIn("北区", a["context"])
        self.assertEqual(n["shared_with"], [b["id"]])
        self.assertEqual(n["kind"], "表注")
        self.assertIn("北区", b["context"])

    def test_registry_description_or_unexplained_tag_stays_together(self):
        for data in [
            [["Hex", "Description", "Cvt"], ["A1", "名称", "M"], ["A2", "代号", "M"]],
            [["Hex", "Cvt", "Error Text"], ["A1", "M", "温度"], ["A2", "U", "电流"]],
            [
                ["Hex", "Cvt", "Error Text"],
                ["A1", "?", "如果异常则返回"],
                ["A2", "M", "如果超时则返回"],
            ],
        ]:
            self.assertEqual(len(self.rows(make_grid(1, data))), 1)

    def test_repeated_continuation_mismatched_numbers_are_not_relabelled(self):
        data = [
            ["Hex", "Cvt", "Error Text"],
            ["A1", "M", "如果异常则返回"],
            ["B2", "U", "如果超时则发送。"],
        ]
        old = self.rows(make_grid(1, data), "表 74 转换条件")
        new = self.rows(make_grid(2, data), "表 75 转换条件（续）")
        self.bind()
        for row in old + new:
            self.assertIn("同题异号", row["review_reason"])
        self.assertNotEqual(old[0]["logical_table"], new[0]["logical_table"])

    def test_service_suppression_is_not_a_generic_boolean_grid(self):
        data = [
            ["诊断服务列表", "", "禁止肯定响应"],
            ["SID(HEX)", "服务名称", ""],
            ["1A", "发送", "Y"],
            ["20", "拉取", "N"],
        ]
        merges = [(0, 0, 1, 2), (0, 2, 2, 1)]
        a, b = self.rows(make_grid(1, data, merges=merges))
        self.assertIn("禁止肯定响应", b["context"])
        self.assertEqual(b["row_key"], "20")
        data[2][2] = "optional"
        self.assertEqual(len(self.rows(make_grid(2, data, merges=merges))), 1)
