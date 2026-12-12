"""Regression cases for layout evidence, using only synthetic text."""

import unittest

from reqpilotx.application.extraction.program_items import native_lines, _page_records
from reqpilotx.application.extraction.program_list_context import bind_list_context
from reqpilotx.application.extraction.program_text import paragraphs
from reqpilotx.application.extraction.program_sections import Outline
from reqpilotx.application.extraction.program_clause_links import bind_clause_navigation


def row(text, n, x=40, page=1):
    return dict(
        id=f"S{n}",
        text=text,
        page=page,
        box=[x, n * 15, 280, n * 15 + 12],
        method="PDF",
        kind="正文",
        section="2.1",
        refs=[str(n)],
    )


class NativeContext(unittest.TestCase):
    def test_contents_leaders_stop_at_the_first_body_paragraph(self):
        def parse(title):
            nodes = [
                dict(
                    source_node_id=str(i),
                    native_locator=dict(bbox=[10, i * 15, 300, i * 15 + 12]),
                    raw_text=t,
                    kind="paragraph",
                )
                for i, t in enumerate(
                    [
                        title,
                        "Contents",
                        "2.1  记录 Records .......... 3",
                        "2.2  设计 Design ............... 4",
                        "2.1  记录应保存。",
                    ]
                )
            ]
            return [line["toc"] for line in native_lines(nodes, {}, set())]

        self.assertEqual(parse("目  次"), [True, True, True, True, False])
        self.assertFalse(any(parse("不相关标题")[:1]))

    def test_dotted_term_number_is_an_anchor_under_glossary_only(self):
        def parse(heading):
            outline = Outline()
            outline.assign(dict(kind="章节", label="2", text=heading))
            return list(
                _page_records(
                    [
                        row("2.1", 1),
                        row("电流  current\n电荷的流动。", 2),
                        row("2.2", 3),
                        row("电压  voltage\n两点间的电势差。", 4),
                        row("2.3", 5),
                        row("mA", 6),
                    ],
                    outline,
                    None,
                    display_layout=False,
                )
            )

        data = parse("2 术语和定义")
        self.assertEqual(data[0]["kind"], "章节")
        self.assertEqual(data[1]["section_path"][-1], "2.1")
        self.assertEqual(data[3]["section_path"][-1], "2.2")
        self.assertIsNone(data[4].get("label"))
        self.assertTrue(all(not r.get("label") for r in parse("2 试验")))

    def test_indented_term_code_and_definition_are_separate_source_anchors(self):
        outline = Outline()
        outline.assign(dict(kind="章节", label="3", text="3 术语和定义"))
        parts = [
            row("3.1", 1),
            row("ABC (Automatic Brake Control)", 2, 61),
            row("自动控制单元。", 3, 61),
            row("3.2", 4),
            row("DI（Diagnostic Input）", 5, 61),
            row("诊断输入。", 6, 61),
            dict(row("4 其他", 7), kind="章节", label="4"),
        ]
        originals = [(r["text"], r["box"], r["id"]) for r in parts]
        rows = list(_page_records(parts, outline, None, display_layout=False))
        self.assertEqual([(r["text"], r["box"], r["id"]) for r in rows], originals)
        self.assertEqual(
            [r["kind"] for r in rows], ["章节", "正文", "正文"] * 2 + ["章节"]
        )
        for index, title in [(0, "3.1 ABC"), (3, "3.2 DI")]:
            self.assertTrue(
                all(
                    r["section_path"] == ["3 术语和定义", title]
                    for r in rows[index : index + 3]
                )
            )
        self.assertEqual(rows[-1]["section_path"], ["4 其他"])

    def test_term_candidate_must_have_a_local_aligned_definition(self):
        for heading, term, definition in [
            ("3 供电", row("ABC (Alpha Beta Code)", 2, 60), row("缩写含义。", 3, 60)),
            ("3 术语和定义", row("mV", 2, 60), row("单位。", 3, 60)),
            ("3 术语和定义", row("ABC (Alpha Beta Code)", 2, 60), row("3.2", 3)),
            (
                "3 术语和定义",
                row("ABC (Alpha Beta Code)", 2, 60),
                row("单元应断电。", 3, 60),
            ),
            (
                "3 术语和定义",
                row("ABC (Alpha Beta Code)", 2, 60),
                row("内容。", 3, 60, page=2),
            ),
            (
                "3 术语和定义",
                row("ABC (Alpha Beta Code)", 2, 160),
                row("内容。", 3, 160),
            ),
            ("3 术语和定义", row("ABC (Alpha Beta Code)", 2, 60), row("内容。", 8, 60)),
        ]:
            outline = Outline()
            outline.assign(dict(kind="章节", label="3", text=heading))
            data = list(
                _page_records(
                    [row("3.1", 1), term, definition],
                    outline,
                    None,
                    display_layout=False,
                )
            )
            self.assertEqual(data[0]["kind"], "正文")

    def test_bullets_and_bilingual_leads_do_not_lose_their_scope(self):
        lead = row(
            "下列部件应进行验证：\n"
            + "Verification of the component " * 6
            + "is required:",
            1,
        )
        items = [
            lead,
            row("——检测器；", 2, 60),
            row("——端子。", 3, 60),
            row("注意接线。", 4, 60),
        ]
        bind_list_context(items)
        self.assertIn(lead["text"], items[1]["context"])
        self.assertIn(lead["text"], items[2]["context"])
        self.assertNotIn("context", items[3])
        group = [lead, row("a) 通讯模块；", 2, 60), row("b) 外壳。", 3, 60, 2)]
        bind_list_context(group)
        self.assertIn(lead["text"], group[2]["context"])

    def test_only_matching_quoted_translation_is_paired(self):
        def pair(code):
            return paragraphs(
                [
                    dict(text=t, box=[20, y, 320, y + 10], ref=str(y))
                    for t, y in [
                        ("a) “XD”：用于选定零件；", 0),
                        (f"“{code}”: used for selected parts;", 13),
                    ]
                ],
                400,
            )

        self.assertEqual(len(pair("XD")), 1)
        self.assertEqual(len(pair("XX")), 2)

    def test_state_row_links_are_scoped_unique_and_navigation_only(self):
        state = row("b） Idle Mode 空闲模式", 1)
        data = row("Idle Mode | normal", 2)
        data.update(kind="表", row_key="Idle Mode", table="T1")
        group = [state, data]
        bind_clause_navigation(group)
        self.assertEqual(state["references"][0]["id"], data["id"])
        self.assertTrue(data["references"][0]["navigation_only"])
        for item in group:
            item.pop("references", None)
        bind_clause_navigation([*group, dict(data, id="S3")])
        self.assertFalse(state.get("references"))

    def test_named_trigger_with_immediate_action_in_an_aside_has_own_span(self):
        from reqpilotx.application.extraction.program_obligations import _nested_action

        first = "c） 控制器策略参照规范。"
        nested = "（事件包括A和B；事件B：模块检测到输入异常后立即进入保护状态。）"
        self.assertEqual(_nested_action(first + nested), len(first))
        self.assertIsNone(
            _nested_action(first + "（例如：模块检测到输入异常后立即进入保护状态。）")
        )
        self.assertIsNone(
            _nested_action(first + "（事件包括A和B；B：模块稳定后可关闭。）")
        )
        self.assertIsNone(_nested_action(first + nested + "，仅作示例。"))

    def test_bilingual_scope_and_note_even_when_review_is_required(self):
        lead = row("列出适用项：\nThe following parts:", 1)
        child = row("a) 开关；\nSwitches;", 2, 60)
        child["review_reason"] = "复合义务的边界或条件适用范围待核对"
        note = row("注：型号按清单填写。", 3, 60)
        bind_list_context([lead, child, note])
        self.assertIn(lead["text"], child["context"])
        self.assertTrue(child["review_reason"])
        self.assertTrue(
            any(
                ref["id"] == note["id"] and ref["navigation_only"]
                for ref in lead["references"]
            )
        )
