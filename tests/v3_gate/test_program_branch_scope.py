"""Invented state branches and physical parameter anchors for the program draft."""

import unittest
from copy import deepcopy

from reqpilotx.application.extraction.program_clause_links import bind_clause_links
from reqpilotx.application.extraction.program_list_context import bind_list_context
from test_program_grounding import classify, grid, source
from test_program_text_fidelity import compile_synthetic, line


def body(key, text, page=1, x=30, section_path=("调度", "测试"), **fields):
    return source(
        key,
        "正文",
        text,
        page,
        "测试",
        section_path=list(section_path),
        box=[x, 30, x + 110, 44],
        method="PDF",
        refs=[f"native-{key}"],
        **fields,
    )


def parameter(table, page=1, key="tPrime", condition="", **fields):
    labels = ["参数", "最小值", "单位", "适用条件"]
    values = [key, "30", "ms", condition]
    g = grid(page, labels, values, header_rows=[1, 1])
    g["schema"].update(mode="parameter", col=0)
    row = source(
        f"row-{table}",
        "表",
        " | ".join(values),
        page,
        "测试",
        section_path=["调度", "测试"],
        table=table,
        rows=[2, 2],
        row_key=key,
        header_rows=[1, 1],
        refs=[f"native-{table}"],
        box=[35, 100, 190, 116],
        context=" | ".join(labels),
        **fields,
    )
    return g, row


def cited(row):
    return [(ref["id"], ref["page"]) for ref in row.get("references", [])]


class BranchScope(unittest.TestCase):
    def test_first_action_after_page_break_links_back_to_definition(self):
        result = compile_synthetic(
            [
                [
                    line("4.2 Relay monitoring", 150, label="4.2"),
                    line("a) Standby mode:", 650, x=30),
                ],
                [
                    line("1) The indicator shall blink.", 65, x=50),
                    line("2) The relay shall remain open.", 90, x=50),
                ],
            ]
        )
        definition, first, second = [r for r in result["items"] if r["kind"] == "正文"]
        self.assertEqual(cited(first), [(definition["id"], 1)])
        self.assertEqual(cited(second), [(definition["id"], 1)])
        self.assertEqual(cited(definition), [(first["id"], 2), (second["id"], 2)])
        self.assertEqual(first["text"], "1) The indicator shall blink.")
        self.assertEqual(first["box"][0], 50)

    def test_start_condition_is_bidirectional_and_rebinding_is_idempotent(self):
        parent = body("A", "若诊断插头未插入：")
        child = body("B", "1) 指示灯必须熄灭。", 2, 50)
        child["references"] = [dict(id="A", kind="正文", page=1, label="清单引文")]
        items = [parent, child]
        bind_list_context(items)
        self.assertEqual(cited(child), [("A", 1)])
        self.assertEqual(cited(parent), [("B", 2)])
        self.assertTrue(parent["references"][0]["navigation_only"])
        self.assertIn(parent["text"], child["context"])
        self.assertNotIn("context", parent)
        original = deepcopy(items)
        bind_list_context(items)
        self.assertEqual(items, original)

    def test_unnumbered_cross_page_action_needs_an_explicit_introduction(self):
        for intro, expected in [
            ("a) Guard mode:", [("A", 1)]),
            ("启动条件：", [("A", 1)]),
            ("a) Guard mode", []),
        ]:
            with self.subTest(intro=intro):
                parent = body("A", intro)
                action = body("B", "The panel shall flash.", 2, 50)
                bind_list_context([parent, action])
                self.assertEqual(cited(action), expected)
                self.assertEqual(cited(parent), [("B", 2)] if expected else [])

    def test_parent_scope_stops_at_chapter_or_unproven_page_seam(self):
        for page, x, path in [
            (2, 50, ("维护", "测试")),
            (3, 50, ("调度", "测试")),
            (2, 30, ("调度", "测试")),
        ]:
            with self.subTest(page=page, x=x, path=path):
                parent = body("A", "a) Standby mode:")
                child = body("B", "1) Switch off.", page, x, path)
                bind_list_context([parent, child])
                self.assertEqual(cited(child), [])
                self.assertEqual(cited(parent), [])

    def test_new_guard_and_exception_do_not_receive_previous_branch_text(self):
        for alternative in (
            "2) 若辅助线路接通，红灯须亮起。",
            "2) 辅助线路接通时，红灯须亮起。",
            "2) 除非使用回路测试器，否则应打开反馈。",
        ):
            with self.subTest(alternative=alternative):
                state = body("A", "a) 巡检模式\n若使用维护电源：")
                broad = body("B", "1) 启用自检；", x=50)
                branch = body("C", alternative, 2, 50)
                bind_list_context([state, broad, branch])
                self.assertEqual(cited(broad), [("A", 1)])
                self.assertEqual(cited(branch), [])
                self.assertNotIn("context", branch)


class ParameterScope(unittest.TestCase):
    def test_exact_cross_page_parameter_repairs_reverse_link_once(self):
        g, row = parameter("G", page=2)
        text = body("A", "⌛记录 tPrime，然后等待 tPrime。")
        start = text["text"].rindex("tPrime")
        span = [start, start + len("tPrime")]
        text["references"] = [
            dict(
                kind="表",
                id=row["id"],
                page=2,
                label="既有参数",
                parameter="tPrime",
                span=span,
            )
        ]
        items = [text, row]
        bind_clause_links(items, {"G": g})
        self.assertEqual(cited(text), [(row["id"], 2)])
        self.assertEqual(cited(row), [("A", 1)])
        self.assertEqual(row["references"][0]["span"], span)
        self.assertEqual(text["text"][slice(*span)], row["row_key"])
        original = deepcopy(items)
        bind_clause_links(items, {"G": g})
        self.assertEqual(items, original)

    def test_near_tokens_and_equal_titles_in_other_sections_do_not_link(self):
        g, row = parameter("G")
        near = body(
            "A", "读取 tPrimeMax、pre_tPrime、tPrime-2、test.tPrime 或 TPrime。"
        )
        other = body("B", "等待 tPrime。", section_path=("维护", "测试"))
        bind_clause_links([near, other, row], {"G": g})
        self.assertTrue(all(not cited(x) for x in (near, other, row)))

    def test_duplicate_on_two_pages_of_same_named_table_is_unresolved(self):
        g, near = parameter("G", logical_table="G")
        h, far = parameter("H", page=2, logical_table="G")
        text = body("A", "按表 6 的 tPrime 保持。")
        text["references"] = [dict(kind="表", id=near["id"], page=1, label="表6")]
        items = [text, near, far]
        bind_clause_links(items, {"G": g, "H": h})
        self.assertEqual(cited(text), [(near["id"], 1), ("", None)])
        self.assertEqual(cited(near), [])
        self.assertEqual(cited(far), [])
        self.assertIn("待核", text["review_reason"])

    def test_different_body_figure_and_grid_conditions_remain_local(self):
        g, row = parameter("G", page=2, condition="任一外部电源接通")
        figure = source("F", "图", "接线示意\n仅在应急电源接通时", 2)
        text = body("A", "仅在维护电源接通时，等待 tPrime 后执行，见图 4。")
        text["references"] = [dict(kind="图", id="F", page=2, label="图4")]
        agreeing = body("B", "仅在任一外部电源接通时，等待 tPrime。")
        items = [text, agreeing, figure, row]
        originals = deepcopy(items)
        bind_clause_links(items, {"G": g})
        self.assertIn("适用条件", text["review_reason"])
        self.assertNotIn("review_reason", agreeing)
        self.assertNotIn("review_reason", row)
        self.assertEqual(cited(figure), [("A", 1)])
        self.assertEqual(cited(row), [("A", 1), ("B", 1)])
        self.assertEqual(cited(text), [("F", 2), (row["id"], 2)])
        self.assertTrue(text["references"][1]["navigation_only"])
        self.assertFalse(agreeing["references"][0].get("navigation_only"))
        for item, original in zip(items, originals):
            for field in ("text", "page", "box", "refs", "rows", "context"):
                self.assertEqual(item.get(field), original.get(field))
        results, sent = classify({"items": items, "tables": {"G": g}})
        self.assertEqual(results["A"]["category"], "待判定")
        self.assertIn("B", [item["id"] for item in sent])
        self.assertNotIn("A", [item["id"] for item in sent])

    def test_confirmed_table_fragment_condition_keeps_separate_page_anchor(self):
        g, row = parameter("G", logical_table="G")
        h = grid(
            2, ["参数", "最小值", "单位", "适用条件"], ["", "", "", "仅限独立电源"]
        )
        tail = source(
            "row-tail",
            "表",
            "仅限独立电源",
            2,
            "测试",
            table="H",
            rows=[2, 2],
            logical_table="G",
            continuation_of=row["id"],
        )
        text = body("A", "仅在主电源接通时，等待 tPrime。")
        items = [text, row, tail]
        tables = {"G": g, "H": h}
        bind_clause_links(items, tables)
        self.assertEqual(cited(text), [(row["id"], 1)])
        self.assertEqual(cited(row), [("A", 1)])
        self.assertEqual((tail["continuation_of"], tail["page"]), (row["id"], 2))
        self.assertIn("适用条件", text["review_reason"])
        results, sent = classify({"items": items, "tables": tables})
        self.assertEqual(results["A"]["category"], "待判定")
        self.assertNotIn("A", [item["id"] for item in sent])

    def test_separate_printed_branches_do_not_borrow_a_neighboring_guard(self):
        g, row = parameter("G", condition="主回路接通")
        text = body(
            "A",
            "当主回路接通时，等待 tPrime。When the alternate loop is on, log the event.",
        )
        bind_clause_links([text, row], {"G": g})
        self.assertEqual(cited(text), [(row["id"], 1)])
        self.assertNotIn("review_reason", text)

    def test_only_a_source_bound_table_note_can_raise_a_condition_difference(self):
        for shared_with in (["row-G"], ["another-row"]):
            with self.subTest(shared_with=shared_with):
                g, row = parameter("G")
                note = source(
                    "N",
                    "表注",
                    "注：仅限机柜电源",
                    table="G",
                    rows=[3, 3],
                    shared_with=shared_with,
                )
                row["shared_notes"] = [
                    {
                        name: note[name]
                        for name in ("id", "page", "text", "table", "rows")
                    }
                ]
                text = body("A", "在手持电源接通时，等待 tPrime。")
                bind_clause_links([text, row, note], {"G": g})
                self.assertEqual(cited(text), [(row["id"], 1)])
                self.assertEqual("review_reason" in text, row["id"] in shared_with)
                self.assertNotIn("context", text)


if __name__ == "__main__":
    unittest.main()
