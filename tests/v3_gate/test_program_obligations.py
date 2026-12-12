"""Compound obligations from self-authored PDF glyphs and source evidence."""

import hashlib
import json
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

import pymupdf

from reqpilotx.application.extraction.program_clause_links import bind_clause_links
from reqpilotx.application.extraction.program_items import compile_program
from reqpilotx.application.extraction.program_text import bind_media_references
from reqpilotx_server.application.program_analysis import analysis_records


def compile_text(text, *, observed=None, rotation=0):
    with pymupdf.open() as doc:
        page = doc.new_page(
            width=720 if rotation else 580, height=580 if rotation else 720
        )
        page.set_rotation(rotation)
        title = pymupdf.Point(52, 90) * page.derotation_matrix
        text_origin = pymupdf.Point(52, 150) * page.derotation_matrix
        page.insert_text(title, "5 Test fixture", fontsize=11, rotate=rotation)
        font = "china-s" if any(ord(c) > 127 for c in text) else "helv"
        page.insert_text(text_origin, text, fontsize=10, fontname=font, rotate=rotation)
        blocks = page.get_text("rawdict")["blocks"]
        projection = page.rotation_matrix
        pdf = doc.tobytes()
    sha = hashlib.sha256(pdf).hexdigest()
    nodes = []
    for i, block in enumerate(blocks):
        lines, geometry, start = [], [], 0
        for line in block["lines"]:
            value = "".join(c["c"] for s in line["spans"] for c in s["chars"])
            if observed:
                value = observed(value)
            end = start + len(value)
            geometry.append(
                dict(
                    bbox=list(pymupdf.Rect(line["bbox"]) * projection),
                    start_offset=start,
                    end_offset=end,
                )
            )
            lines.append(value)
            start = end + 1
        nodes.append(
            dict(
                kind="paragraph",
                raw_text="\n".join(lines),
                pdf_text_lines=geometry,
                source_node_id=f"block-{i}",
                table_payload=None,
                native_locator=dict(
                    page_number=1, bbox=list(pymupdf.Rect(block["bbox"]) * projection)
                ),
            )
        )
    sections = [
        dict(
            kind="section",
            explicit_label=label,
            source_refs=[dict(kind="source_node", source_id=n["source_node_id"])],
            boundary_basis="explicit_number",
        )
        for n, label in zip(nodes, ("5", "5.3"))
        if n["raw_text"].startswith(label + " ")
    ]
    with TemporaryDirectory() as directory:
        root = Path(directory)
        (root / "source.pdf").write_bytes(pdf)
        for name, data in {
            "manifest": dict(source=dict(sha256=sha, page_count=1), gaps=[]),
            "source_ir": dict(
                source_sha256=sha,
                source_ir_id="ir",
                nodes=nodes,
                adapter_id="native-pdf-rawdict",
            ),
            "structure": dict(source_ir_id="ir", nodes=sections, relations=[]),
        }.items():
            (root / (name + ".json")).write_text(json.dumps(data), encoding="utf-8")
        return compile_program(root, ocr=False), pdf


def body(program):
    return [r for r in program["items"] if r["kind"] == "正文"]


class CompoundObligations(unittest.TestCase):
    def test_constraint_and_process_decision_use_separate_original_boxes(self):
        parts = ["5.3 检验装置应保持 24 V，", "放行由负责人决定。"]
        program, pdf = compile_text("".join(parts))
        rows = body(program)
        self.assertEqual([r["text"] for r in rows], parts)
        self.assertEqual([r["label"] for r in rows], ["5.3", None])
        self.assertEqual(
            [r["section_path"] for r in rows], [["5 Test fixture", "5.3"]] * 2
        )
        self.assertEqual([r["refs"] for r in rows], [["block-1"], ["block-1"]])
        self.assertLessEqual(rows[0]["box"][2], rows[1]["box"][0] + 0.01)
        with pymupdf.open(stream=pdf) as doc:
            for row, part in zip(rows, parts):
                hits = doc[0].search_for(part)
                self.assertEqual(len(hits), 1)
                for actual, expected in zip(row["box"], hits[0]):
                    self.assertAlmostEqual(actual, expected, places=2)

    def test_deadline_and_prohibition_inherit_only_the_printed_actor(self):
        parts = ["承运方必须在两天内回执，", "不得转交原件。"]
        rows = body(compile_text("".join(parts))[0])
        self.assertEqual([r["text"] for r in rows], parts)
        self.assertEqual(rows[1]["context"], "承运方")
        self.assertNotIn("两天", rows[1]["context"])

    def test_independent_decision_with_a_trailing_object(self):
        parts = ["夹钳张开间隙不大于 4 mm，", "由班长决定是否安排复测。"]
        self.assertEqual(
            [r["text"] for r in body(compile_text("".join(parts))[0])], parts
        )

    def test_two_technical_predicates_can_share_a_subject(self):
        parts = [
            "The module shall weigh at most 12 kg",
            "and the module shall produce at least 30 W.",
        ]
        self.assertEqual(
            [r["text"] for r in body(compile_text(" ".join(parts))[0])], parts
        )

    def test_declarative_deadline_and_independent_prohibition(self):
        parts = [
            "The draft is due by Friday;",
            "the technician must not change the setup.",
        ]
        self.assertEqual(
            [r["text"] for r in body(compile_text(" ".join(parts))[0])], parts
        )

    def test_rotated_page_has_independent_native_anchors_in_source_order(self):
        parts = [
            "The fixture must remain upright;",
            "the operator shall preserve the log.",
        ]
        program, pdf = compile_text(" ".join(parts), rotation=90)
        rows = body(program)
        self.assertEqual([r["text"] for r in rows], parts)
        self.assertLess(rows[0]["display_box"][0], rows[1]["display_box"][0])
        with pymupdf.open(stream=pdf) as doc:
            for r, part in zip(rows, parts):
                self.assertEqual(
                    r["box"], [round(x, 2) for x in doc[0].search_for(part)[0]]
                )

    def test_wrapped_clause_keeps_original_line_boxes(self):
        parts = [
            "The bench shall cycle continuously at 24 V for the\n"
            "full validation period;",
            "and the inspector must seal the enclosure.",
        ]
        program, pdf = compile_text(" ".join(parts))
        rows = body(program)
        self.assertEqual([r["text"] for r in rows], parts)
        self.assertEqual(len(rows[0]["parts"]), 2)
        with pymupdf.open(stream=pdf) as doc:
            for box, line in zip(
                [*rows[0]["parts"], rows[1]["box"]],
                [
                    *parts[0].splitlines(),
                    parts[1],
                ],
            ):
                self.assertEqual(
                    [round(x, 2) for x in box],
                    [round(x, 2) for x in doc[0].search_for(line)[0]],
                )

    def test_trailing_parenthesis_has_its_own_action_and_condition(self):
        parts = ["控制柜必须保持断电", "（复位完成后，值班员须记录结果）。"]
        rows = body(compile_text("".join(parts))[0])
        self.assertEqual([r["text"] for r in rows], parts)
        self.assertFalse(any(r.get("context") for r in rows))
        self.assertLessEqual(rows[0]["box"][2], rows[1]["box"][0] + 0.01)

    def test_own_conditions_remain_in_their_own_clauses(self):
        parts = [
            "在低温环境下，检验台必须预热；",
            "在常温环境下，值班员不得修改量程。",
        ]
        rows = body(compile_text("".join(parts))[0])
        self.assertEqual([r["text"] for r in rows], parts)
        self.assertFalse(any(r.get("context") for r in rows))

    def test_explicit_shared_condition_is_carried_as_source_context(self):
        prefix = "在干燥状态下执行以下要求："
        parts = [prefix + "检验台必须预热；", "值班员不得调整位置。"]
        rows = body(compile_text("".join(parts))[0])
        self.assertEqual([r["text"] for r in rows], parts)
        self.assertEqual(rows[1]["context"], prefix)

    def test_unclear_condition_scope_and_unverified_glyphs_stay_whole(self):
        for text, override in (
            (
                "If power is interrupted, the latch shall reset; the supervisor must log the event.",
                None,
            ),
            (
                "Under test conditions, the relay shall remain on; the inspector must sign the sheet.",
                None,
            ),
            ("在低功耗模式下，样品必须静置；值班员不得打开舱门。", None),
            (
                "The latch shall reset, when power is interrupted, the supervisor must log the event.",
                None,
            ),
            ("外包方（仅甲组）须在一日内报告，不得带离样品。", None),
            ("1) The latch shall reset; the supervisor must seal the log.", None),
            (
                "The tray must remain flat; the operator shall follow the setup instructions for both requirements.",
                None,
            ),
            (
                "控制柜必须保持断电（复位完成后，值班员须记录结果），直至当班结束。",
                None,
            ),
            (
                "The latch shall release in 8 ms; the operator must retain the log.",
                lambda line: line.replace("8 ms", "9 ms"),
            ),
        ):
            with self.subTest(text=text):
                rows = body(compile_text(text, observed=override)[0])
                expected = override(text) if override else text
                self.assertEqual([r["text"] for r in rows], [expected])
                self.assertTrue(rows[0].get("review_reason"))

    def test_commas_units_quotes_and_multiple_conditions_do_not_make_new_rows(self):
        for text in (
            "夹具应容纳垫片、螺丝，并留出 2 mm 间隙。",
            "The clamp shall withstand 1,500 N and 2,000 N at the stated angles.",
            "标签必须印有“先断电，操作者不得拆盖”的警示文字。",
            "控制器应采样（仅在设备正常、试块干燥时）。",
            "若样件必须保持静止且平台不得振动，则仪器应在低温、湿润时取样。",
            "The rack shall weigh at least 5 kg and shall not exceed 8 kg.",
            "夹具应至少重 5 kg，且不得超过 8 kg。",
            "The operator must record pressure when dry, when hot, and when cold.",
        ):
            with self.subTest(text=text):
                rows = body(compile_text(text)[0])
                self.assertEqual([r["text"] for r in rows], [text])
                self.assertFalse(rows[0].get("review_reason"))

    def test_relative_clauses_never_become_independent_obligations(self):
        for text in (
            "The unit must be placed outdoors, where the cover shall be sheltered.",
            "器件应装在通风处，位于人员不得触碰的区域。",
            "记录应注明，零件不得重复使用。",
        ):
            with self.subTest(text=text):
                rows = body(compile_text(text)[0])
                self.assertEqual([r["text"] for r in rows], [text])
                self.assertTrue(rows[0].get("review_reason"))

    def test_parameter_and_footnote_follow_only_the_citing_clause(self):
        parts = [
            "The fixture shall use tLatch from Table 6 before startup,",
            "and the guard shall remain closed.",
        ]
        program, _ = compile_text(" ".join(parts))
        source_rows = body(program)
        self.assertEqual([r["text"] for r in source_rows], parts)
        first, second = source_rows
        labels = ["Parameter", "Maximum", "Unit"]
        values = ["tLatch", "30", "ms"]
        grid = dict(
            schema=dict(mode="parameter", col=0),
            cols=len(labels),
            header_rows=[1, 1],
            cells=[
                dict(row=i, col=j, cs=1, rs=1, text=value)
                for i, row in enumerate([labels, values])
                for j, value in enumerate(row)
            ],
        )
        scope = dict(page=1, section_path=first["section_path"], table="parameters")
        note = dict(
            id="note",
            kind="表注",
            rows=[3, 3],
            text="For a dry fixture only.",
            table_role="note",
            shared_with=["parameter"],
            **scope,
        )
        parameter = dict(
            id="parameter",
            kind="表",
            rows=[2, 2],
            text=" | ".join(values),
            row_key=values[0],
            context=" | ".join(labels),
            table_caption="Table 6  Fixture parameters",
            shared_notes=[
                {k: note[k] for k in ("id", "page", "table", "rows", "text")}
            ],
            **scope,
        )
        program["items"].extend([parameter, note])
        program["tables"]["parameters"] = grid
        bind_media_references(program["items"])
        bind_clause_links(program["items"], program["tables"])
        table_link, link = first["references"]
        self.assertEqual(table_link["id"], parameter["id"])
        self.assertEqual(table_link["label"], "表6")
        self.assertEqual(first["text"][slice(*link["span"])], "tLatch")
        self.assertEqual(link["id"], parameter["id"])
        self.assertEqual([r["id"] for r in parameter["references"]], [first["id"]])
        self.assertNotIn("references", second)
        viewed = {r["id"]: r for r in analysis_records(program)}
        self.assertIn(note["text"], viewed[first["id"]]["context"])
        self.assertNotIn("analysis_gap", viewed[first["id"]])
        self.assertNotIn(note["text"], viewed[second["id"]].get("context", ""))
        combined = deepcopy(program)
        combined["items"] = [r for r in combined["items"] if r["id"] != second["id"]]
        original = next(r for r in combined["items"] if r["id"] == first["id"])
        original["text"] = " ".join(parts)
        mixed = next(r for r in analysis_records(combined) if r["id"] == first["id"])
        self.assertIn("analysis_gap", mixed)
        self.assertNotIn(note["text"], mixed.get("context", ""))


if __name__ == "__main__":
    unittest.main()
