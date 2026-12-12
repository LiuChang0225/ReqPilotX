"""Independent Mac integration cases. All source fixtures are synthetic."""

from copy import deepcopy
from io import BytesIO
import json
import runpy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import load_workbook
import pymupdf

from reqpilotx.application.extraction.program_clause_links import bind_clause_links
from reqpilotx.application.extraction.program_list_context import bind_list_context
from reqpilotx.application.extraction.program_text import bind_media_references
from reqpilotx_server.api.routers.program import build
from reqpilotx_server.application.program_analysis import analysis_records
from test_program_branch_scope import body, cited, parameter
from test_program_grounding import classify, source
from test_program_obligations import body as paragraphs, compile_text


class ObligationScope(TestCase):
    def test_exception_with_its_own_modal_stays_with_obligation(self):
        for text in (
            "The rack shall remain locked, except when the technician must remove it for service.",
            "The cover must remain closed, except if the operator shall inspect the meter.",
            "盖板必须保持关闭，除非技术员必须检查内部线路。",
        ):
            with self.subTest(text=text):
                rows = paragraphs(compile_text(text)[0])
                self.assertEqual([row["text"] for row in rows], [text])

    def test_qualifying_exceptions_and_additive_connectors_are_not_actors(self):
        for text in (
            "装置除应支持低速外，还必须支持高速。",
            "阀门应保持关闭，除检查以外，维修人员不得拆下外罩。",
            "The tray shall be closed, except if wet, when the technician must open it.",
        ):
            with self.subTest(text=text):
                self.assertEqual(
                    [row["text"] for row in paragraphs(compile_text(text)[0])], [text]
                )

    def test_repeated_verb_does_not_join_independent_objects(self):
        for first, second in (
            (
                "The unit shall transmit an alarm after restart;",
                "the unit shall transmit logs before shutdown.",
            ),
            (
                "After restart, the unit must send a report;",
                "before shutdown, the unit must send a sample.",
            ),
        ):
            with self.subTest(first=first):
                rows = paragraphs(compile_text(first + " " + second)[0])
                self.assertEqual([row["text"] for row in rows], [first, second])
                self.assertFalse(any(r.get("review_reason") for r in rows))
                self.assertEqual(
                    [row["split"] for row in rows],
                    [{"index": 1, "count": 2}, {"index": 2, "count": 2}],
                )
                self.assertLess(rows[0]["box"][2], rows[1]["box"][0])

    def test_repeated_object_and_paired_limits_do_not_multiply(self):
        for text in (
            "The unit shall send a log after startup and the unit shall send a log after reset.",
            "The level shall be at least 10 mm and the level shall be at most 30 mm.",
        ):
            self.assertEqual(
                [r["text"] for r in paragraphs(compile_text(text)[0])], [text]
            )

    def test_actor_before_guard_supplies_the_prohibition_subject(self):
        first = "设备应在 tKeep 内恢复，"
        second = "风机在机柜打开的情况下，不容许继续旋转。"
        items = paragraphs(compile_text(first + second)[0])
        self.assertEqual([i["text"] for i in items], [first, second])
        self.assertNotIn("context", items[1])
        self.assertNotIn("review_reason", items[1])
        # A trailing guard without a subject is not a separately stated action.
        single = "门锁应保持关闭，在检修过程中，不容许解除。"
        self.assertEqual(len(paragraphs(compile_text(single)[0])), 1)

    def test_small_kerning_at_a_delimiter_preserves_distinct_source_spans(self):
        from reqpilotx.application.extraction.program_obligations import (
            split_obligations,
        )

        first, second = "测试台必须支持变速，", "新程序应由主管批准。"
        for overlap, expected in ((0.12, 2), (1.8, 1)):
            with self.subTest(overlap=overlap), pymupdf.open() as pdf:
                page = pdf.new_page()
                page.insert_text((60, 140), first, fontsize=10, fontname="china-s")
                page.insert_text(
                    (60 + 10 * len(first) - overlap, 140),
                    second,
                    fontsize=10,
                    fontname="china-s",
                )
                box = list(page.get_text("dict")["blocks"][0]["bbox"])
                line = dict(text=first + second, box=box, refs=["a"])
                result = split_obligations(
                    page, dict(kind="正文", _source_lines=[line], **line)
                )
                self.assertEqual(len(result), expected)
                if expected == 2:
                    self.assertEqual([r["text"] for r in result], [first, second])
                    self.assertLessEqual(result[0]["box"][2], result[1]["box"][0])
                    self.assertAlmostEqual(
                        result[1]["box"][0], 60 + 10 * len(first) - overlap, places=2
                    )
                else:
                    self.assertIn("无法", result[0]["review_reason"])

    def test_sequence_of_state_observations_stays_with_dependent_action(self):
        parent = body("P", "a) Maintenance mode:")
        condition = body("A", "1) 电源处于备用档；", x=50)
        second = body("B", "2) 记录程序运行；", x=50)
        action = body("C", "3) 传感器必须发送报告。", 2, 50)
        other = body("D", "4) 若进入休眠，关闭输出。", 2, 50)
        bind_list_context([parent, condition, second, action, other])
        self.assertEqual(cited(action), [("P", 1), ("A", 1), ("B", 1)])
        self.assertNotIn("备用档", other.get("context", ""))

    def test_process_start_observation_does_not_drop_the_prior_state(self):
        for label in ("2) 自检过程开始；", "2) The calibration process begins;"):
            with self.subTest(label=label):
                parent = body("P", "a) Test mode:")
                trigger = body("A", "1) 开关切换到备用档；", x=50)
                start = body("B", label, x=50)
                result = body("C", "3) 完成后指示灯必须熄灭。", 2, 50)
                stop = body("D", "4) 若检修，保持常亮。", 2, 50)
                bind_list_context([parent, trigger, start, result, stop])
                self.assertEqual(cited(result), [("P", 1), ("A", 1), ("B", 1)])
                self.assertEqual(cited(stop), [("P", 1)])


class EffectiveConditions(TestCase):
    def test_list_guard_and_parameter_condition_are_compared_before_analysis(self):
        for condition, conflict in (
            ("仅限试验风道未接通", True),
            ("仅限试验风道接通", False),
        ):
            with self.subTest(condition=condition):
                parent = body("L", "仅在试验风道接通时：")
                action = body("A", "1) 风机必须等待 tHold 后启动。", 2, 50)
                table, row = parameter("G", 2, key="tHold", condition=condition)
                program = dict(items=[parent, action, row], tables={"G": table})
                bind_list_context(program["items"])
                bind_clause_links(program["items"], program["tables"])
                self.assertEqual("review_reason" in action, conflict)
                self.assertEqual(cited(action), [("L", 1), (row["id"], 2)])
                self.assertEqual(cited(row), [("A", 2)])
                self.assertEqual(
                    bool(action["references"][-1].get("navigation_only")), conflict
                )
                parent_record, projected, parameter_record = analysis_records(program)
                self.assertNotIn("analysis_gap", parent_record)
                self.assertNotIn("analysis_gap", parameter_record)
                self.assertEqual(condition in projected["context"], not conflict)
                results, sent = classify(program)
                self.assertEqual("A" in {r["id"] for r in sent}, not conflict)
                if conflict:
                    self.assertEqual(results["A"]["category"], "待判定")

    def test_ambiguous_parameter_cannot_be_resolved_by_page_distance(self):
        for explicit in (False, True):
            with self.subTest(explicit=explicit):
                g, near = parameter("G", 1, key="tHold", table_caption="Table 8 Timing")
                h, far = parameter("H", 3, key="tHold", table_caption="Table 12 Timing")
                g["cells"][5]["text"] = "12"
                near["text"] = near["text"].replace("30", "12")
                text = body(
                    "A",
                    "Wait tHold before recording the result"
                    + (" per Table 12." if explicit else "."),
                )
                items = [text, near, far]
                tables = {"G": g, "H": h}
                bind_media_references(items)
                bind_clause_links(items, tables)
                first = deepcopy(items)
                bind_clause_links(items, tables)
                self.assertEqual(items, first)
                self.assertFalse(cited(near))
                self.assertEqual(
                    text["references"][-1]["id"], far["id"] if explicit else ""
                )
                self.assertEqual("review_reason" in text, not explicit)
                self.assertEqual(
                    text.get("parameter_candidates", {}),
                    {} if explicit else {"tHold": [near["id"], far["id"]]},
                )
                projection = analysis_records({"items": items, "tables": tables})[0]
                self.assertNotIn(" | 12 |", projection.get("context", ""))
                self.assertEqual(" | 30 |" in projection.get("context", ""), explicit)

    def test_separate_media_conditions_are_scoped_to_the_citing_clause(self):
        for guard, conflict in (("hot", False), ("warm", True)):
            with self.subTest(guard=guard):
                text = body(
                    "A", "When cold, consult Figure 64. When hot, consult Figure 65."
                )
                cold = source(
                    "F", "图", "Condition: cold", caption="Figure 64 Mounting"
                )
                hot = source(
                    "H", "图", "Condition: " + guard, caption="Figure 65 Mounting"
                )
                items = [text, cold, hot]
                bind_media_references(items)
                bind_clause_links(items, {})
                self.assertEqual(cited(text), [("F", 1), ("H", 1)])
                self.assertEqual(bool(text.get("review_reason")), conflict)
                self.assertFalse(cited(cold))
                self.assertEqual(cited(hot), [("A", 1)] if conflict else [])
                for row in analysis_records({"items": items})[1:]:
                    self.assertNotIn("analysis_gap", row)

    def test_navigation_only_never_creates_a_gap_or_an_analysis_input(self):
        dest = body("A", "A disputed branch.", review_reason="范围待核")
        link = dict(id="A", kind="正文", page=1, label="条目回查", navigation_only=True)
        src = source("F", "图", "Test fixture", references=[link])
        program = dict(items=[dest, src])
        self.assertNotIn("analysis_gap", analysis_records(program)[1])
        del link["navigation_only"]
        self.assertIn("analysis_gap", analysis_records(program)[1])


class PageContinuation(TestCase):
    def test_continuation_follows_the_previous_child_across_three_pages(self):
        for punctuation in (".", ";"):
            with self.subTest(punctuation=punctuation):
                parent = body("P", "b) Service mode:")
                children = [
                    body(str(i), f"{i}) Record the voltage{punctuation}", page, 50)
                    for i, page in enumerate((1, 2, 2, 3), 1)
                ]
                items = [parent, *children]
                bind_list_context(items)
                before = deepcopy(items)
                bind_list_context(items)
                self.assertEqual(items, before)
                for child in children:
                    self.assertEqual(cited(child), [("P", 1)])
                    self.assertIn("Service mode", child["context"])
                self.assertEqual(
                    cited(parent), [(r["id"], r["page"]) for r in children]
                )

    def test_missing_ordinal_prompts_review_without_inheriting_across_pages(self):
        parent = body("P", "a) Sample mode:")
        first = body("C", "1) Capture the signal.", 1, 50)
        last = body("E", "3) Read the result.", 2, 50)
        bind_list_context([parent, first, last])
        self.assertFalse(cited(last))
        self.assertIn("待核", last.get("review_reason", ""))

    def test_seam_with_missing_page_is_not_silently_bound(self):
        parent = body("P", "a) Sample mode:")
        first = body("C", "1) Capture the signal.", 1, 50)
        last = body("E", "2) Read the result.", 3, 50)
        bind_list_context([parent, first, last])
        self.assertFalse(cited(last))
        self.assertIn("待核", last.get("review_reason", ""))


class SourceAnchors(TestCase):
    def uploaded(self, rotation=0):
        text = (
            "The device shall show yellow until the end of the calibration\n"
            "cycle; the clerk must log the voltage."
        )
        _, pdf = compile_text(text, rotation=rotation)
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        app = FastAPI()
        app.include_router(build(Path(tmp.name)))
        client = TestClient(app)
        self.addCleanup(client.close)
        job = client.post(
            "/api/v3/tasks", files={"pdf": ("lines.pdf", pdf, "application/pdf")}
        ).json()["id"]
        url = f"/api/v3/tasks/{job}"
        rows = paragraphs(client.get(url + "/items").json())
        self.assertEqual(len(rows), 2)
        self.assertEqual(len(rows[0]["parts"]), 2)
        self.task = Path(tmp.name) / job
        return client, url, rows, pdf

    def test_preview_marks_both_lines_without_highlighting_next_obligation(self):
        for rotation in (0, 90):
            with self.subTest(rotation=rotation):
                client, url, (first, second), pdf = self.uploaded(rotation)
                plain = pymupdf.Pixmap(client.get(url + "/page/1").content)
                marked = pymupdf.Pixmap(
                    client.get(url + "/page/1", params={"item": first["id"]}).content
                )
                with pymupdf.open(stream=pdf) as doc:
                    page = doc[0]
                    transform = page.rotation_matrix * page.rect.torect(plain.irect)

                    def changed(box):
                        rect = pymupdf.Rect(box) * transform
                        return sum(
                            plain.pixel(x, y) != marked.pixel(x, y)
                            for y in range(int(rect.y0) + 3, int(rect.y1) - 3)
                            for x in range(int(rect.x0) + 3, int(rect.x1) - 3)
                        )

                    for part in first["parts"]:
                        self.assertGreater(changed(part), 0)
                    self.assertEqual(changed(second["box"]), 0)

    def test_excel_retains_the_union_and_each_individual_anchor(self):
        client, url, (first, second), _ = self.uploaded()
        book = load_workbook(BytesIO(client.get(url + "/excel").content))
        anchors = book["原文定位"]
        cols = [c.value for c in anchors[4]]
        row = next(
            r
            for r in anchors.iter_rows(min_row=5, values_only=True)
            if r[0] == first["id"]
        )
        self.assertTrue(row[3])
        self.assertIn("逐行原文框", cols)
        parts = row[cols.index("逐行原文框")].splitlines()
        self.assertEqual(len(parts), 2)
        for part, box in zip(parts, first["parts"]):
            self.assertEqual(
                [float(v) for v in part.split(",")], [round(x, 2) for x in box]
            )
        self.assertEqual(anchors["A6"].hyperlink.location.split("!")[0], "'原文台账'")

    def test_offline_projection_keeps_rotated_line_targets_separate(self):
        _, _, (first, second), pdf = self.uploaded(90)
        exporter = (
            Path(__file__).resolve().parents[2] / "scripts/build_offline_review.py"
        )
        output = self.task.parent / "lines.html"
        runpy.run_path(str(exporter))["build"](self.task, output)
        html = output.read_text(encoding="utf-8")
        data = json.loads(
            html.split('<script type="application/json" id="data">')[1].split(
                "</script>"
            )[0]
        )
        items = {r["id"]: r for r in data["items"]}
        self.assertEqual(items[first["id"]]["split"], {"index": 1, "count": 2})
        self.assertNotIn("areas", items[second["id"]])
        targets = items[first["id"]]["areas"]
        self.assertEqual(len(targets), 2)
        with pymupdf.open(stream=pdf) as doc:
            page = doc[0]
            for area, part in zip(targets, first["parts"]):
                rect = pymupdf.Rect(part) * page.rotation_matrix
                expected = [
                    100 * v / dim
                    for v, dim in zip(
                        (rect.x0, rect.y0, rect.width, rect.height),
                        (page.rect.width, page.rect.height) * 2,
                    )
                ]
                for value, want in zip(area, expected):
                    self.assertAlmostEqual(value, want, places=5)
