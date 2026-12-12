"""Paired native paragraphs must keep distinct, non-overlapping source evidence."""

from unittest import TestCase

import pymupdf

from reqpilotx.application.extraction.program_list_context import bind_list_context
from reqpilotx.application.extraction.program_obligations import (
    _boundaries,
    split_obligations,
)
from reqpilotx.application.extraction.program_parallel import (
    bind_parallel_lists,
    parallel_cuts,
)


def row(text, i):
    return dict(
        text=text,
        id=str(i),
        page=1,
        box=[20, 12 * i, 230, 12 * i + 11],
        method="PDF",
        section="2.1",
        kind="正文",
    )


class ParallelParagraphs(TestCase):
    def test_opposing_language_does_not_imply_a_boundary(self):
        for text in [
            "3.2 触点应隔离；若断电，则控制器应停止。\nThe contacts shall be isolated.",
            "a) 设备应有电池和工具；\nBatteries must be provided. Tools must be provided.",
            "a) 设备应有档案和符合规范要求的编号；\nRecords must include the reference.",
            "3.2 模块应连接。\nThe module must be attached. It must be green.",
            "3.2 示例：模块应连接；若故障，则灯应亮。\nIt shall connect; if faulty it must light up.",
        ]:
            self.assertIsNone(parallel_cuts(text, _boundaries))

    def test_forward_and_reverse_require_an_explicit_reciprocal_key(self):
        text = (
            "3.2 盒号应与产品ID对应，通过盒号可以找到ID。反之，通过ID可以查询盒号。\n"
            "The ID shall map to the box and vice versa."
        )
        self.assertEqual(len(parallel_cuts(text, _boundaries)), 3)
        self.assertIsNone(
            parallel_cuts(text.replace("通过ID", "通过GUID"), _boundaries)
        )
        self.assertIsNone(
            parallel_cuts(text.replace("vice versa", "another box"), _boundaries)
        )

    def test_document_and_performance_actions_require_a_cited_standard(self):
        text = (
            "4.3 技术文件应明确测量要求，按照ABC 1234 进行测量。\n"
            "The documents shall specify measurements in accordance with ABC 1234."
        )
        self.assertEqual(len(parallel_cuts(text, _boundaries)), 2)
        self.assertIsNone(parallel_cuts(text.replace("ABC 1234", "流程"), _boundaries))

    def test_bilingual_cut_with_oblique_overprint_preserves_reading_order(self):
        first = "3.2 设备应保留记录；若更换，则工厂应登记。"
        second = "The unit shall retain records; if replaced, the plant must log it."
        with pymupdf.open() as pdf:
            page = pdf.new_page()
            page.insert_text((50, 100), first, fontsize=10, fontname="china-s")
            page.insert_text((50, 130), second, fontsize=10)
            lines = [
                dict(text=t, refs=[str(i)], box=list(b["bbox"]))
                for i, (t, b) in enumerate(
                    zip((first, second), page.get_text("dict")["blocks"], strict=True)
                )
            ]
            p = pymupdf.Point(95, 110)
            page.insert_text(p, "SAMPLE", morph=(p, pymupdf.Matrix(37)), fontsize=20)
            original = dict(
                row(first + "\n" + second, 1),
                label="3.2",
                _paired=True,
                _source_lines=lines,
            )
            items = split_obligations(page, original.copy())
            self.assertEqual(len(items), 3)
            self.assertEqual(items[0]["text"] + items[1]["text"], first)
            self.assertEqual(items[2]["text"], second)
            self.assertEqual(items[2]["kind"], "对照原文")
            self.assertTrue(items[2]["review_reason"])
            self.assertIn("保留记录", items[1]["context"])
            self.assertLessEqual(items[0]["box"][2], items[1]["box"][0])
            for i, r in enumerate(items):
                r["id"] = str(i)
            bind_parallel_lists(items)
            self.assertEqual([ref["id"] for ref in items[2]["references"]], ["0", "1"])
            self.assertTrue(all(r["references"][0]["navigation_only"] for r in items))
            page.insert_text((50, 100), first, fontsize=10, fontname="china-s")
            self.assertEqual(len(split_obligations(page, original.copy())), 1)

    def test_only_explicit_local_choices_inherit_matching_qualifiers(self):
        def group(last="XX", note="室外设备选择“ZZ”，其余设备选用“XX”。"):
            rows = [
                row("按地区选择：\nSelect by region:", 1),
                row("a) “ZZ”：外部；", 2),
                row("b) “YY”：特殊；", 3),
                row(f"c) {last}：其他。", 4),
                row("注：" + note, 5),
            ]
            bind_list_context(rows)
            return [r.get("context", "") for r in rows]

        fields = group()
        self.assertIn("室外设备", fields[1])
        self.assertNotIn("其余设备", fields[1])
        self.assertNotIn("适用注释", fields[2])
        self.assertIn("其余设备", fields[3])
        for fields in (group("ZZ"), group("VV"), group(note="某些设备不得选择“ZZ”。")):
            self.assertNotIn("适用注释", "".join(fields))

    def test_parallel_rows_resolve_in_excel_for_navigation_only(self):
        from reqpilotx.services.program_matrix import _Navigation

        action, translation = row("设备须定期检查。", 1), row("Check regularly.", 2)
        translation.update(kind="对照原文")
        ref = dict(
            id="2", kind="对照原文", page=1, label="同段对照原文", navigation_only=True
        )
        action["references"] = [ref]
        targets = _Navigation([action, translation], {})
        self.assertEqual(targets.references["1"][0][1].row, targets.anchors["2"])
        ref.pop("navigation_only")
        self.assertIsNone(_Navigation([action, translation], {}).references["1"][0][1])
