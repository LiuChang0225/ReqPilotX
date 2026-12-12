"""Synthetic source-order, attribution and cross-reference regressions."""

import hashlib
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import pymupdf

from reqpilotx.application.extraction.program_items import compile_program, paragraphs


def line(text, y, ref="block", *, x=50, right=450, **fields):
    return dict(text=text, ref=ref, box=[x, y, right, y + 10], **fields)


class Paragraphs(unittest.TestCase):
    def test_split_caption_keeps_both_titles_and_all_anchors(self):
        rows = paragraphs(
            [
                line("表 12", 100, "a", x=190, right=218),
                line("按钮颜色", 100, "b", x=227, right=278),
                line("Table 12 Button colours", 116, "c", x=174, right=302),
                line("Table 13 Other colours", 132, "d", x=174, right=302),
            ],
            500,
        )
        self.assertEqual([r["kind"] for r in rows], ["表题", "表题"])
        self.assertEqual(rows[0]["text"], "表 12 按钮颜色\nTable 12 Button colours")
        self.assertEqual(rows[0]["refs"], ["a", "b", "c"])
        self.assertEqual(rows[0]["caption_number"], "12")
        self.assertEqual(rows[0]["box"], [174, 100, 302, 126])

    def test_cross_references_as_subjects_are_not_captions(self):
        rows = paragraphs(
            [
                line("图 13 中的标志必须清晰。", 100, "a"),
                line("Table 34 specifies the allowable offsets.", 123, "b"),
            ],
            500,
        )
        self.assertEqual([r["kind"] for r in rows], ["正文", "正文"])

    def test_numbered_statements_are_not_pure_headings(self):
        rows = paragraphs(
            [
                line("8.7.3  执行器", 100, label="8.7.3"),
                line("8.7.3.1  阀门应开启。", 119, label="8.7.3.1"),
                line("The valve shall open.", 135),
                line("8.7.3.2  关闭阀门。", 151, label="8.7.3.2"),
                line("Close the valve.", 167),
            ],
            500,
        )
        self.assertEqual([r["kind"] for r in rows], ["章节", "正文", "正文"])
        self.assertEqual(rows[1]["label"], "8.7.3.1")
        self.assertIn("shall open.", rows[1]["text"])
        self.assertNotIn("关闭", rows[1]["text"])

    def test_abbreviations_and_parallel_text_never_take_the_next_definition(self):
        rows = paragraphs(
            [
                line("量程 8.1：额定值为 24 V。", 100, "source", x=70),
                line("Range 8.1: nominal rating is 24 V d.c.", 115, "source", x=70),
                line("(RMS) at the output.", 130, "source"),
                line("量程 8.2：额定值为 36 V。", 145, "next", x=70),
            ],
            500,
        )
        self.assertEqual(len(rows), 2)
        self.assertIn("(RMS)", rows[0]["text"])
        self.assertNotIn("36 V", rows[0]["text"])
        self.assertEqual(rows[1]["refs"], ["next"])

    def test_full_width_reference_list_not_merged_by_previous_width(self):
        rows = paragraphs(
            [
                line("IEC 9000  通用分类 (General", 100, "n1", x=70),
                line("classification)", 116, "n1"),
                line("IEC 9001  具体分类 (Particular", 132, "n2", x=70),
                line("classification)", 148, "n2"),
            ],
            500,
        )
        self.assertEqual([r["refs"] for r in rows], [["n1"], ["n2"]])

    def test_unrelated_numbers_and_different_columns_do_not_pair(self):
        rows = paragraphs(
            [
                line("接线要求为 48 V。", 100, right=210),
                line("Set output to 30 V.", 115, right=190),
                line("单独测量。", 140, right=180),
                line("Separate note.", 155, x=290),
            ],
            500,
        )
        self.assertEqual(len(rows), 4)


def compile_synthetic(pages):
    nodes, structure = [], []
    with pymupdf.open() as doc:
        for page_no, rows in enumerate(pages, 1):
            doc.new_page(width=500, height=700)
            for i, row in enumerate(rows):
                ref = f"p{page_no}-row{i}"
                nodes.append(
                    dict(
                        kind=row.get("role", "paragraph"),
                        raw_text=row["text"],
                        source_node_id=ref,
                        table_payload=None,
                        native_locator=dict(page_number=page_no, bbox=row["box"]),
                    )
                )
                if "label" in row or row.get("toc"):
                    structure.append(
                        dict(
                            kind="section" if "label" in row else "other",
                            explicit_label=row.get("label"),
                            source_refs=[dict(kind="source_node", source_id=ref)],
                            boundary_basis="toc_block"
                            if row.get("toc")
                            else "explicit_number",
                        )
                    )
        pdf = doc.tobytes()
    sha = hashlib.sha256(pdf).hexdigest()
    with TemporaryDirectory() as directory:
        d = Path(directory)
        (d / "source.pdf").write_bytes(pdf)
        for name, data in {
            "manifest": dict(source=dict(sha256=sha, page_count=len(pages)), gaps=[]),
            "source_ir": dict(source_sha256=sha, source_ir_id="ir", nodes=nodes),
            "structure": dict(source_ir_id="ir", nodes=structure, relations=[]),
        }.items():
            (d / (name + ".json")).write_text(json.dumps(data), encoding="utf-8")
        return compile_program(d)


class Attribution(unittest.TestCase):
    def test_front_matter_and_page_break_with_missing_pages(self):
        def page_number(value, role="footer"):
            return line(value, 666, x=445, right=456, role=role)

        def code(kind="header"):
            return line("XYZ-4321", 32, x=365, right=450, role=kind)

        title = line("传感器检测规程", 76, x=180, right=320)
        result = compile_synthetic(
            [
                [
                    code("paragraph"),
                    title,
                    line("发布 2026-02-14", 410),
                    line("实施 2026-06-01", 450),
                    line("供应方必须保留记录。", 535),
                ],
                [
                    code(),
                    line("目录", 84, toc=True),
                    line("7  General ...... 4", 110, toc=True),
                    page_number("IV", "paragraph"),
                ],
                [
                    code(),
                    title,
                    line("7 General", 136, label="7"),
                    line("48", 285, x=260, right=282),
                    page_number("4", "paragraph"),
                ],
                [
                    code(),
                    line("and must be loaded.", 97),
                    line("9.1.2 Calibration", 140, label="9.1.2"),
                    page_number("10"),
                ],
                [code(), line("9.1.3 Timing", 90, label="9.1.3"), page_number("11")],
            ]
        )
        items = result["items"]
        self.assertEqual(
            [r["kind"] for r in items if r["page"] == 1], ["封面"] * 3 + ["正文"]
        )
        self.assertEqual([r["kind"] for r in items if r["page"] == 2], ["目录", "目录"])
        first, chapter, value = [r for r in items if r["page"] == 3]
        self.assertEqual(first["kind"], "文档标题")
        self.assertNotIn("目录", first["section"])
        self.assertEqual(value["text"], "48")
        self.assertEqual(value["section_path"], [chapter["text"]])
        continuation = next(r for r in items if r["page"] == 4)
        self.assertEqual(continuation["section_path"], [])
        self.assertTrue(continuation["review_reason"])
        self.assertEqual(
            {d["text"] for d in result["decorations"]}, {"IV", "4", "XYZ-4321"}
        )

    def test_consecutive_physical_pages_retain_real_ancestors(self):
        result = compile_synthetic(
            [
                [
                    line("7 Part", 80, label="7"),
                    line("7.2 Assembly", 120, label="7.2"),
                    line("7.2.4  保持通风。", 170, label="7.2.4"),
                ],
                [
                    line("During inspection only.", 100),
                    line("7.3 Storage", 140, label="7.3"),
                ],
            ]
        )
        items = result["items"]
        self.assertEqual(items[3]["section_path"], ["7 Part", "7.2 Assembly", "7.2.4"])
        self.assertEqual(items[-1]["section_path"], ["7 Part", "7.3 Storage"])


class References(unittest.TestCase):
    def test_only_unambiguous_targets_become_clickable(self):
        from reqpilotx.application.extraction.program_text import bind_media_references

        text = dict(
            kind="正文", text="见图 7、表 2 和表 45。\nSee Figure 7 and Table 2."
        )
        figure = dict(kind="图", id="F", page=3, caption="图 7 装配顺序")
        grid = dict(
            kind="表",
            id="A",
            page=4,
            table="A",
            logical_table="A",
            table_caption="Table 2 Limits",
        )
        continued = dict(grid, id="B", page=5, table="B")
        bind_media_references([text, figure, grid, continued])
        self.assertEqual(
            text["references"],
            [
                dict(kind="图", label="图7", id="F", page=3),
                dict(kind="表", label="表2", id="A", page=4),
                dict(kind="表", label="表45", id="", page=None),
            ],
        )
        other = dict(figure, id="F2", page=8)
        bind_media_references([text, figure, other, grid, continued])
        self.assertEqual(text["references"][0]["id"], "")
        self.assertIsNone(text["references"][0]["page"])


class RotatedPages(unittest.TestCase):
    def test_real_capture_returns_native_boxes_even_when_both_boxes_fit(self):
        from reqpilotx.application.fast_source_capture import capture_fast_source

        with TemporaryDirectory() as tmp:
            source = Path(tmp) / "angle.pdf"
            with pymupdf.open() as doc:
                for angle in (90, 180, 270):
                    page = doc.new_page(width=460, height=620)
                    page.insert_text((80, 245), "Indicator zone")
                    page.insert_text((80, 405), "Other line")
                    page.set_rotation(angle)
                doc.save(source)
            bundle = Path(tmp) / "bundle"
            capture_fast_source(source, output_dir=bundle)
            program = compile_program(bundle)
            with pymupdf.open(source) as doc:
                for page_num, page in enumerate(doc, 1):
                    rows = [r for r in program["items"] if r["page"] == page_num]
                    self.assertEqual(
                        [r["text"] for r in rows], ["Indicator zone", "Other line"]
                    )
                    for r in rows:
                        native = page.search_for(r["text"])[0]
                        for actual, expected in zip(r["box"], native):
                            self.assertAlmostEqual(actual, expected, places=1)

    def test_pre_normalized_ocr_keeps_its_native_box(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with pymupdf.open() as doc:
                page = doc.new_page(width=360, height=480)
                page.set_rotation(90)
                pdf = doc.tobytes()
            sha = hashlib.sha256(pdf).hexdigest()
            (root / "source.pdf").write_bytes(pdf)
            box = [35, 105, 220, 117]
            for name, body in {
                "manifest": dict(
                    source=dict(sha256=sha, page_count=1),
                    gaps=[dict(code="image_only", pages=[1])],
                ),
                "source_ir": dict(
                    source_sha256=sha,
                    source_ir_id="ir",
                    adapter_id="native-pdf-rawdict",
                    nodes=[],
                ),
                "structure": dict(source_ir_id="ir", nodes=[], relations=[]),
                "ocr-1": [dict(text="Native OCR text", score=0.98, box=box)],
            }.items():
                (root / (name + ".json")).write_text(json.dumps(body))
            (item,) = compile_program(root, ocr=False)["items"]
            self.assertEqual(item["method"], "OCR")
            self.assertEqual(item["box"], box)

    def test_rotated_tables_keep_physical_cell_intervals_and_caption(self):
        from reqpilotx.application.fast_source_capture import capture_fast_source

        with TemporaryDirectory() as tmp:
            source = Path(tmp) / "grids.pdf"
            with pymupdf.open() as doc:
                for counter_rotate in (False, True):
                    for angle in (90, 180, 270):
                        page = doc.new_page(width=475, height=610)
                        page.set_rotation(angle)
                        layout = (
                            page.derotation_matrix
                            if counter_rotate
                            else pymupdf.Identity
                        )
                        text_rotation = angle if counter_rotate else 0
                        page.insert_text(
                            pymupdf.Point(40, 110) * layout,
                            "Table 9 Samples",
                            rotate=text_rotation,
                        )
                        for y in (123, 159, 195, 231):
                            page.draw_line(
                                pymupdf.Point(40, y) * layout,
                                pymupdf.Point(360, y) * layout,
                            )
                        for x in (40, 130, 270, 360):
                            page.draw_line(
                                pymupdf.Point(x, 123) * layout,
                                pymupdf.Point(x, 231) * layout,
                            )
                        for i, row in enumerate(
                            [
                                ("No", "Property", "Value"),
                                ("4", "Speed", "15"),
                                ("5", "Torque", "18"),
                            ]
                        ):
                            for x, text in zip((45, 139, 282), row):
                                page.insert_text(
                                    pymupdf.Point(x, 148 + 36 * i) * layout,
                                    text,
                                    rotate=text_rotation,
                                )
                doc.save(source)
            bundle = Path(tmp) / "tables"
            capture_fast_source(source, output_dir=bundle)
            program = compile_program(bundle)
            with pymupdf.open(source) as doc:
                for n, page in enumerate(doc, 1):
                    with self.subTest(n=n):
                        title, first, last = [
                            r for r in program["items"] if r["page"] == n
                        ]
                        self.assertEqual(
                            [first["row_key"], last["row_key"]], ["4", "5"]
                        )
                        self.assertEqual(first["table_caption"], title["text"])
                        self.assertTrue(
                            pymupdf.Rect(first["box"]).contains(
                                page.search_for("Speed")[0]
                            )
                        )
                        self.assertTrue(
                            pymupdf.Rect(last["box"]).contains(
                                page.search_for("Torque")[0]
                            )
                        )
                        grid = program["tables"][first["table"]]
                        value = next(
                            c for c in grid["cells"] if c["row"] == 1 and c["col"] == 2
                        )
                        self.assertEqual(value["text"], "15")
                        self.assertTrue(
                            pymupdf.Rect(value["box"]).contains(
                                page.search_for("15")[0]
                            )
                        )


class FigureLegends(unittest.TestCase):
    def test_parallel_keys_resolve_to_one_figure_and_never_replace_real_headings(self):
        picture = dict(text="", box=[70, 100, 380, 215], role="image")
        chip = dict(text="", box=[68, 323, 85, 341], role="image")
        rows = [
            line("8 Controls", 55, label="8"),
            line("8.1  位置见图 7。", 79, label="8.1"),
            picture,
            line("图例：", 220, right=110),
            line("Legend:", 235, right=110),
            line("7、左键", 250, right=148),
            line("8、右键", 250, x=231, right=298),
            line("7.Left button", 265, right=142),
            line("8. Right button", 265, x=233, right=334, label="8"),
            line("9、开关", 280, right=136),
            line("9. Switch", 295, right=134),
            chip,
            line("黄色 Yellow", 328, x=88, right=154),
            line("图 7 控制面板", 350, x=180, right=300),
            line("Figure 7 Control panel", 365, x=165, right=325),
            line("表 1 规定范围", 389, x=172, right=306),
            line("Table 1 Specified range", 405, x=164, right=341),
        ]
        result = compile_synthetic([rows, [line("8.2 Audio", 94, label="8.2")]])
        heading, body, figure, title, following = result["items"]
        self.assertEqual(heading["kind"], "章节")
        self.assertEqual(body["references"][0]["id"], figure["id"])
        self.assertEqual(figure["kind"], "图")
        self.assertEqual(figure["parts"], [picture["box"], chip["box"]])
        self.assertEqual(figure["caption"], "图 7 控制面板\nFigure 7 Control panel")
        self.assertEqual(
            [entry["label"] for entry in figure["legend"]], ["7", "8", "9"]
        )
        self.assertEqual(figure["legend"][1]["box"], [231, 250, 334, 275])
        self.assertEqual(figure["legend"][1]["refs"], ["p1-row6", "p1-row8"])
        self.assertEqual(len(figure["refs"]), 13)
        self.assertIn("8、右键\n8. Right button", figure["text"])
        self.assertEqual(figure["text"].count("button"), 2)
        self.assertEqual(title["text"], "表 1 规定范围\nTable 1 Specified range")
        self.assertEqual(following["section_path"], ["8 Controls", "8.2 Audio"])

    def test_inline_bilingual_symbol_lists_do_not_detach_the_image(self):
        picture = dict(text="", box=[65, 100, 380, 215], role="image")
        rows = [
            picture,
            line("注：1：圆形开关；2：三角开关；3：旋钮", 225),
            line("Note: 1: circular switch; 2: triangular switch; 3: dial", 241),
            line("图 4 按键", 258, x=180, right=296),
            line("Figure 4 Buttons", 274, x=164, right=308),
        ]
        (figure,) = compile_synthetic([rows])["items"]
        self.assertEqual(figure["kind"], "图")
        self.assertEqual(figure["parts"], [picture["box"]])
        self.assertIn("circular switch", figure["text"])

    def test_intervening_section_is_not_absorbed_by_a_distant_image_caption(self):
        rows = [
            dict(text="", box=[65, 100, 380, 215], role="image"),
            line("注：", 225),
            line("1、左端", 241),
            line("1. Left", 257),
            line("2、右端", 273),
            line("2. Right", 289),
            line("3.1 Bracket", 305, label="3.1"),
            line("3.1.1  紧固件必须拧紧。", 321, label="3.1.1"),
            line("图 3 紧固件", 338, x=180, right=285),
        ]
        items = compile_synthetic([rows])["items"]
        self.assertEqual(
            [r["text"] for r in items if r["kind"] == "章节"], ["3.1 Bracket"]
        )
        clause = next(r for r in items if r.get("label") == "3.1.1")
        self.assertEqual(clause["section_path"], ["3.1 Bracket", "3.1.1"])
        self.assertFalse(any(r.get("legend") for r in items))

    def test_note_numbers_and_mid_sentence_values_do_not_overwrite_a_parent(self):
        rows = paragraphs(
            [
                line("先将旋钮调整至刻度", 105),
                line("3.8. 等待示数稳定，然后复位。", 121),
                line("Follow the steps in Table", 137),
                line("6) and", 153),
                line("Figure 12.", 169),
                line("1、取出按钮。", 205, "cn"),
                line("1. Remove the button.", 221, "en"),
                line("2、擦干按钮。", 237, "cn2"),
                line("2. Dry the button.", 253, "en2"),
                line("3.8. Interface", 286, label="3.8"),
            ],
            500,
        )
        self.assertEqual(
            [r.get("label") for r in rows], [None, None, None, None, "3.8"]
        )
        self.assertIn("3.8. 等待", rows[0]["text"])
        self.assertIn("Table\n6) and\nFigure 12.", rows[1]["text"])
        self.assertEqual(rows[2]["refs"], ["cn", "en"])
        self.assertEqual(rows[3]["refs"], ["cn2", "en2"])

    def test_translation_on_next_page_keeps_its_anchor_and_points_to_the_figure(self):
        items = compile_synthetic(
            [
                [
                    dict(text="", box=[110, 401, 390, 572], role="image"),
                    line("图 6 红灯", 589, x=185, right=315),
                ],
                [
                    line("Figure 6 Red light", 80, x=158, right=342),
                    line("Figure 7 Green light", 101, x=158, right=342),
                ],
            ]
        )["items"]
        figure, translation, other = items
        self.assertEqual(translation["page"], 2)
        self.assertEqual(translation["box"], [158, 80, 342, 90])
        self.assertEqual(
            translation["references"],
            [dict(kind="图", label="图6", id=figure["id"], page=1)],
        )
        self.assertNotIn("references", other)


class RestoredProse(unittest.TestCase):
    def test_hanging_item_keeps_short_tail_but_respects_next_item_and_independent_indents(
        self,
    ):
        rows = paragraphs(
            [
                line("a) 应开始旋转直至指示灯熄", 80, "a", x=64, right=455),
                line("灭。", 95, "b", x=84, right=104),
                line("b) 保持电流", 110, "b", x=64, right=452),
                line("c) 再次检查。", 125, "c", x=84, right=221),
                line("独立要求", 140, "c", x=64, right=456),
                line("下一项。", 155, "d", x=84, right=209),
                line("d) 基准条件。", 170, "e", x=64, right=452),
                line("附加说明。", 185, "f", x=84, right=224),
                line("e) 调节风门至关闭", 200, "g", x=64, right=452),
                line("单独说明。", 215, "h", x=175, right=264),
            ],
            500,
        )
        self.assertEqual(len(rows), 9)
        self.assertEqual(rows[0]["refs"], ["a", "b"])
        self.assertTrue(rows[0]["text"].endswith("熄\n灭。"))
        self.assertEqual(rows[3]["text"], "独立要求")
        self.assertEqual(rows[-1]["text"], "单独说明。")

    def test_explicit_chapter_and_contents_labels_keep_their_title(self):
        rows = paragraphs(
            [
                line("封装", 84, "title", x=104, right=212),
                line("7.3", 85, "title", x=66, right=94, label="7.3"),
                line("6.2", 102, "index", x=66, right=94, toc=True),
                line("接口定义 … 11", 101, "index", x=106, right=302, toc=True),
                line("8.2", 127, "body", x=66, right=94),
                line("V", 128, "body", x=102, right=112),
            ],
            500,
        )
        self.assertEqual(
            [r["text"] for r in rows], ["7.3 封装", "6.2 接口定义 … 11", "8.2", "V"]
        )
        self.assertEqual([r["kind"] for r in rows[:2]], ["章节", "目录"])

    def test_fill_overlays_require_native_prose_crossing_columns_without_visible_rules(
        self,
    ):
        from reqpilotx.application.extraction.program_layout import _is_prose_background

        cells = [
            dict(box=[60 + 45 * i, 120, 105 + 45 * i, 140], text=t)
            for i, t in enumerate(["First", "turn", "the", "dial,", "then", "wait."])
        ]
        grid = dict(
            cells=cells, cols=6, rows=1, box=[60, 120, 330, 140], ref="background"
        )
        white = [
            dict(type="f", rect=pymupdf.Rect(c["box"]), fill=(1, 1, 1)) for c in cells
        ]
        rule = dict(type="s", rect=pymupdf.Rect(150, 120, 150, 140), color=(0, 0, 0))
        raw = line("First turn the dial, then wait.", 125, right=348)
        self.assertFalse(_is_prose_background(grid, [raw], white + [rule]))
        self.assertFalse(_is_prose_background(grid, [raw], []))
        self.assertFalse(
            _is_prose_background(grid, [raw, line("Table 3 Notes", 101)], white)
        )
        table = [
            line(c["text"], 125, x=c["box"][0], right=c["box"][2] - 2) for c in cells
        ]
        self.assertFalse(_is_prose_background(grid, table, white))
        spaced = line("First    turn    the    dial,    then    wait.", 125, right=348)
        self.assertFalse(_is_prose_background(grid, [spaced], white))
        self.assertFalse(
            _is_prose_background(
                dict(grid, cells=[dict(c, text="") for c in cells]), [raw], white
            )
        )
        self.assertFalse(
            _is_prose_background(
                grid, [dict(raw, text="First turn the dial, then.")], white
            )
        )
        self.assertTrue(_is_prose_background(grid, [raw], white))
        (row,) = paragraphs([raw], 500)
        self.assertEqual(row["refs"], ["block", "background"])

    def test_numbered_prose_restores_children_and_cross_node_wraps(self):
        rows = paragraphs(
            [
                line("3、检查", 100, overlay_refs=["bg"]),
                line("3.1", 116, x=43, right=60, overlay_refs=["bg"]),
                line("清洁开关。", 116, x=67, right=232, overlay_refs=["bg"]),
                line("3.2", 132, x=43, right=60, overlay_refs=["bg"]),
                line(
                    "逐个检查所有接头、插座，记录每个接头的颜色及松动",
                    132,
                    x=67,
                    right=440,
                    overlay_refs=["bg"],
                ),
                line("情况。", 148, "tail", x=67, right=112, overlay_refs=["bg"]),
            ],
            500,
        )
        self.assertEqual([r["label"] for r in rows], ["3", "3.1", "3.2"])
        self.assertTrue(rows[-1]["text"].endswith("松动\n情况。"))
        self.assertEqual(rows[-1]["refs"], ["block", "bg", "tail"])

    def test_explicit_grid_sections_anchor_the_following_body(self):
        from reqpilotx.application.extraction.program_sections import Outline

        outline = Outline()
        parent = dict(kind="表", table_role="section", text="9、质量")
        clause = dict(
            kind="表", table_role="section_content", text="9.3 封装\n不得破损。"
        )
        body = dict(kind="正文", text="9.4 包装：外箱完整。")
        for row in [parent, clause, body]:
            outline.assign(row)
        self.assertEqual(clause["section_path"], ["9、质量", "9.3 封装"])
        self.assertEqual(body["section_path"], ["9、质量", "9.4"])
        mode = dict(kind="表", text="1.2 输入")
        outline.assign(mode)
        self.assertEqual(mode["section_path"], body["section_path"])
