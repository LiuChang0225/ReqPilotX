"""Independently authored fixtures for the model input boundary. No network."""

import unittest
from copy import deepcopy
from unittest.mock import patch

from reqpilotx_server.application import program_analysis as ai


def source(key, kind, text, page=1, section="", **fields):
    return dict(id=key, kind=kind, text=text, page=page, section=section, **fields)


def grid(page, labels, values, **fields):
    return {
        "page": page,
        "ref": f"grid{page}",
        "cols": len(labels),
        "rows": 2,
        "schema": {"mode": "index", "context": " | ".join(labels)},
        "cells": [
            dict(row=i, col=j, cs=1, rs=1, text=text)
            for i, values in enumerate((labels, values))
            for j, text in enumerate(values)
        ],
        **fields,
    }


def classify(program, evidence=()):
    """An overconfident fake exposes any record which escaped local checks."""
    original = deepcopy(program)
    results, requests = {}, []

    def answer(config, guide, group, assess):
        requests.extend((assess, x) for x in group)
        assert not assess, "no model assessment expected"
        return {
            "rows": [
                dict(id=x["id"], category="质量", reason="合成模拟") for x in group
            ]
        }

    with patch.object(ai, "invoke", side_effect=answer):
        ai.run_analysis(
            program, None, evidence, results, lambda x: None, lambda *x: None
        )
    assert original == program
    return results, [x for _, x in requests]


class RecordProjection(unittest.TestCase):
    def test_navigation_stays_local_and_clauses_stay_visible(self):
        items = [
            source("A", "封面", "<工艺手册> 第三版"),
            source("B", "目录", "2.7 操作员必须报告偏差 …… 9"),
            source("C", "文档标题", "实验室计量规范"),
            source("D", "章节", "2.7 校准记录"),
            source("E", "表题", "表 3 校准项目\nTable 3 Required equipment"),
            source("F", "正文", "试验结束后应存档。", section="目录"),
            source("G", "封面", "未获授权不得公开参数。"),
            source("H", "章节", "2.8 The operator shall archive the log."),
            source("I", "正文", "计数器应复位。", section_path=["采样", "复位"]),
        ]
        results, sent = classify({"items": items})
        self.assertEqual([r["id"] for r in sent], list("FGHI"))
        self.assertEqual(sent[0]["section"], "")
        self.assertEqual(sent[-1]["section"], "采样 / 复位")
        self.assertEqual(
            [k for k, v in results.items() if v["category"] == "非需求"], list("ABCDE")
        )
        self.assertFalse(any("status" in v for v in results.values()))

    def test_continuation_retains_its_own_conditions_without_spreading(self):
        first = source(
            "A", "表", "校准 | 采样", row_key="R8", context="编号 | 步骤\n每班一次"
        )
        second = source(
            "B",
            "表",
            "加倍采样",
            2,
            continuation_of="A",
            context="编号 | 步骤\n承接前页条目 A\n仅限夜班",
        )
        other = source("C", "表", "封存", 2, context="编号 | 步骤")
        results, sent = classify({"items": [first, second, other]})
        self.assertEqual(set(results), {"A", "C"})
        self.assertEqual(sent[0]["text"], "校准 | 采样\n加倍采样")
        self.assertEqual(sent[0]["context"].count("编号 | 步骤"), 1)
        self.assertIn("仅限夜班", sent[0]["context"])
        self.assertNotIn("仅限夜班", sent[1]["context"])
        self.assertNotIn("承接前页条目", sent[0]["context"])
        second["review_reason"] = "续页列含义有争议"
        results, sent = classify({"items": [first, second, other]})
        self.assertEqual(results["A"]["category"], "待判定")
        self.assertEqual([r["id"] for r in sent], ["C"])

    def test_preface_credits_and_history_are_local_but_not_real_obligations(self):
        items = [
            source("A", "正文", "本文件主要起草人：试验组。", section_path=["前言"]),
            source("B", "正文", "——更新测量章节。", section_path=["前言"]),
            source("C", "正文", "供方须按批次归档。", section_path=["前言"]),
            source("D", "正文", "——更新记录不得删除。", section_path=["前言"]),
            source("E", "正文", "更新测量章节。", section_path=["执行步骤"]),
        ]
        _, sent = classify({"items": items})
        self.assertEqual([x["id"] for x in sent], ["C", "D", "E"])

    def test_column_roles_caption_and_note_are_scoped_once(self):
        labels = ["编号", "最小值", "最大值", "单位"]
        g = grid(1, labels, ["A3", "", "8", "mm"], header_rows=[1, 1])
        note = source(
            "N",
            "表注",
            "注：仅在湿态下使用。",
            2,
            table="H",
            logical_table="G",
            rows=[4, 4],
            table_role="note",
            shared_with=["A"],
        )
        linked = {k: note[k] for k in ("id", "text", "page", "rows", "table")}
        main = source(
            "A",
            "表",
            "A3 | 8 | mm",
            rows=[2, 2],
            table="G",
            logical_table="G",
            table_caption="表 6 间隙控制",
            row_key="A3",
            shared_notes=[linked],
            context="编号 | 最小值 | 最大值 | 单位\n" + note["text"],
        )
        other = source("B", "表", "B4 | 4 | mm", table="U", rows=[2, 2])
        results, sent = classify({"items": [main, other, note], "tables": {"G": g}})
        self.assertEqual(results["N"]["category"], "非需求")
        self.assertEqual(sent[0]["row_key"], "A3")
        ctx = sent[0]["context"]
        self.assertEqual(ctx.count("最大值"), 1)
        self.assertIn("列3=最大值", ctx)
        self.assertIn("列3=8", ctx)
        self.assertIn(main["table_caption"], ctx)
        self.assertEqual(ctx.count(note["text"]), 1)
        self.assertNotIn(note["text"], sent[1]["context"])
        linked["text"] = "不相符的内容"
        results, sent = classify({"items": [main, other, note], "tables": {"G": g}})
        self.assertEqual(results["A"]["category"], "待判定")
        self.assertEqual([r["id"] for r in sent], ["B"])

    def test_previous_page_prefix_belongs_to_next_row_once(self):
        lead = source(
            "L",
            "表",
            "仅限湿态",
            continuation_of="M",
            continuation_side="before",
            context="温度 | 频次\n仅限甲区\n承接后页条目 M",
            logical_table="G",
        )
        main = source(
            "M",
            "表",
            "每班采样",
            2,
            row_key="4",
            logical_table="G",
            context="温度 | 频次",
        )
        tail = source("T", "表", "首班加倍", 3, continuation_of="M")
        other = source("N", "表", "每周采样", 2)
        program = {"items": [lead, main, other, tail]}
        results, sent = classify(program)
        self.assertEqual(set(results), {"M", "N"})
        self.assertEqual(sent[0]["text"], "仅限湿态\n每班采样\n首班加倍")
        self.assertEqual(sent[0]["page"], 2)
        self.assertEqual(sent[0]["row_key"], "4")
        self.assertEqual(sent[0]["context"], "温度 | 频次\n仅限甲区")
        self.assertNotIn("甲区", sent[1]["context"])
        lead["review_reason"] = "前页条件不明"
        self.assertEqual(classify(program)[0]["M"]["classification"], "前页条件不明")
        for change in (
            dict(page=3),
            dict(logical_table="H"),
            dict(continuation_side="after"),
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                ai.analysis_records({"items": [dict(lead, **change), main]})

    def test_merged_clauses_are_not_replaced_by_the_entire_cell(self):
        g = grid(1, ["编号", "判据"], ["记录应存档。\n仪器应校准。", ""])
        g["cells"][2]["cs"] = 2
        roles = {
            "section": "3 操作要求",
            "header": "编号 | 判据",
            "section_figure": "见原图",
            "section_content": "仪器应校准。",
        }
        items = [
            source(k, "表", text, table_role=k, table="G", rows=[2, 2])
            for k, text in roles.items()
        ]
        results, sent = classify({"items": items, "tables": {"G": g}})
        self.assertEqual([x["id"] for x in sent], ["section_content"])
        self.assertEqual(sent[0]["text"], "仪器应校准。")
        self.assertNotIn("记录应存档", sent[0]["context"])
        self.assertEqual(results["header"]["category"], "非需求")
        self.assertEqual(results["section"]["category"], "非需求")
        self.assertEqual(results["section_figure"]["category"], "待判定")

    def test_only_the_declared_target_can_supply_a_shared_condition(self):
        clause = source(
            "A",
            "正文",
            "指示灯应符合表 7 的颜色规定。",
            references=[dict(kind="表", label="表7", id="B", page=3)],
        )
        target = source("B", "表", "颜色规定", 3, review_reason="列头冲突")
        unrelated = source("C", "表", "颜色规定", 4, review_reason="核对原页")
        kb = [
            {
                "file": "internal.md",
                "loc": "正文",
                "text": "指示灯应符合表 7 的颜色规定。",
            }
        ]
        results, sent = classify({"items": [clause, target, unrelated]}, kb)
        self.assertEqual([r["id"] for r in sent], ["A"])
        self.assertEqual(results["A"]["category"], "质量")
        self.assertEqual(results["A"]["status"], "证据不足")
        self.assertNotIn("citation", results["A"])
        clause["references"][0].update(id="", page=None)
        results, _ = classify({"items": [clause, target, unrelated]}, kb)
        self.assertEqual(results["A"]["status"], "证据不足")

    def test_row_specific_header_beats_other_sections_and_stale_context(self):
        g = grid(1, ["编号", "限值"], ["3", "7"], header_rows=[3, 3])
        g["cells"].extend(
            dict(row=2, col=j, cs=1, rs=1, text=t)
            for j, t in enumerate(("编号", "时长"))
        )
        g["rows"] = 3
        main = source(
            "A",
            "表",
            "3 | 7",
            table="G",
            rows=[2, 2],
            header_from="G",
            header_rows=[1, 1],
            context="编号 | 限值",
            row_key="3",
        )
        program = {"items": [main], "tables": {"G": g}}
        _, sent = classify(program)
        self.assertIn("列2=限值", sent[0]["context"])
        self.assertNotIn("时长", sent[0]["context"])
        main["context"] = "编号 | 时长\n其他条件 | 8秒"
        results, sent = classify(program)
        self.assertEqual(sent, [])
        self.assertEqual(results["A"]["category"], "待判定")

    def test_carried_heading_maps_visible_edges_to_current_grid(self):
        old = grid(1, ["编号", "长度"], ["3", "5"], header_rows=[1, 1])
        old["cols"] = 4
        for c in old["cells"]:
            c["col"] *= 2
            c["cs"] = 2
            c["box"] = [c["col"] * 10, 0, (c["col"] + 2) * 10, 10]
        new = grid(2, ["4", "9"], ["编号", "时长"], header_rows=[2, 2])
        for c in new["cells"]:
            c["box"] = [c["col"] * 20, 0, (c["col"] + 1) * 20, 10]
        main = source(
            "A",
            "表",
            "4 | 9",
            page=2,
            table="H",
            rows=[1, 1],
            header_from="G",
            context="编号 | 长度",
            row_key="4",
            binding_basis="index_and_visible_edges",
        )
        program = {"items": [main], "tables": {"G": old, "H": new}}
        _, sent = classify(program)
        self.assertEqual(sent[0]["context"], "表头 列1=编号 | 列2=长度")
        new["cells"][1]["box"][0] += 4
        self.assertEqual(classify(program)[1], [])

    def test_explicit_repeated_header_dispute_in_legacy_snapshot(self):
        def check(second, linked=True):
            labels = ["编号", "仪器", "上限见表 11"]
            tables = {
                "G": grid(1, labels, ["1", "甲", "低量程"]),
                "H": grid(
                    2,
                    [*labels[:2], second],
                    ["2", "乙", "高量程"],
                    continues="grid1" if linked else None,
                ),
            }
            items = [
                source(
                    k,
                    "表",
                    f"{i} | 台架",
                    i,
                    table=k,
                    rows=[2, 2],
                    row_key=str(i),
                    context=tables[k]["schema"]["context"],
                )
                for i, k in enumerate(("G", "H"), 1)
            ]
            return classify(
                {"version": "program-items/3", "tables": tables, "items": items}
            )

        results, sent = check("上限见表 12")
        self.assertEqual(sent, [])
        self.assertTrue(all(r["category"] == "待判定" for r in results.values()))
        self.assertEqual(len(check("上限见表 11")[1]), 2)
        self.assertEqual(len(check("上限见表 12", False)[1]), 2)


class ParameterLinks(unittest.TestCase):
    @staticmethod
    def fixture(key="tHold", section="测量", table="G", page=1):
        labels = ["参数", "最小值", "最大值", "单位"]
        values = [key, "", "25", "ms"]
        g = grid(page, labels, values, header_rows=[1, 1])
        g["schema"].update(mode="parameter", col=0)
        r = source(
            table,
            "表",
            f"{key} | 25 | ms",
            page,
            section,
            rows=[2, 2],
            table=table,
            row_key=key,
            context=" | ".join(labels),
        )
        return g, r

    def bind(self, items, tables):
        from reqpilotx.application.extraction.program_clause_links import (
            bind_clause_links,
        )

        original = deepcopy(items)
        bind_clause_links(items, tables)
        bind_clause_links(items, tables)
        self.assertEqual(
            [(x["id"], x["text"]) for x in items],
            [(x["id"], x["text"]) for x in original],
        )
        return {"items": items, "tables": tables}

    def test_exact_key_and_reverse_reference_keep_header_and_original_positions(self):
        g, first = self.fixture()
        h, longer = self.fixture("tHoldMax", table="H")
        clause = source(
            "A",
            "正文",
            "仪器应在tHoldMax内复位。",
            section="测量",
            references=[dict(kind="图", id="F", page=1, label="图 1")],
        )
        other = source("B", "正文", "xtHold、tHold_1 和 THOLD。", section="测量")
        program = self.bind([clause, first, longer, other], {"G": g, "H": h})
        self.assertEqual([x["id"] for x in clause["references"]], ["F", "H"])
        edge = clause["references"][1]
        self.assertEqual(clause["text"][slice(*edge["span"])], "tHoldMax")
        self.assertEqual(longer["references"][0]["id"], "A")
        self.assertNotIn("references", first)
        self.assertNotIn("references", other)
        _, sent = classify(program)
        self.assertIn("列3=最大值", sent[0]["context"])
        self.assertIn("列3=25", sent[0]["context"])
        self.assertNotIn("复位", sent[2]["context"])

    def test_duplicate_keys_are_not_chosen_by_source_order_or_across_sections(self):
        for scope, page, expected in [
            ("测量", 1, ""),
            ("测量", 3, ""),  # Distance alone cannot select a physical row.
            ("复查", 1, "G"),
        ]:
            with self.subTest(scope=scope, page=page):
                g, first = self.fixture()
                h, second = self.fixture(section=scope, table="H", page=page)
                text = source("A", "正文", "等待tHold后重启。", section="测量")
                self.bind([text, first, second], {"G": g, "H": h})
                self.assertEqual(text["references"][0]["id"], expected)
                self.assertNotIn("references", second)
                if not expected:
                    self.assertNotIn("references", first)
        h, second = self.fixture(section="复查", table="H")
        text = source("A", "正文", "等待tHold后重启。", section="测量")
        self.bind([text, second], {"H": h})
        self.assertNotIn("references", text)

    def test_only_parameter_scope_can_receive_a_conditional_footnote(self):
        g, row = self.fixture()
        note = source(
            "N",
            "表注",
            "仅限湿态",
            table="G",
            rows=[3, 3],
            table_role="note",
            shared_with=["G"],
        )
        row["shared_notes"] = [
            {k: note[k] for k in ("text", "page", "table", "rows", "id")}
        ]
        mixed = source("A", "正文", "等待tHold后重启，仪器不得漏记。", section="测量")
        single = source("B", "正文", "等待tHold后重启。", section="测量")
        program = self.bind([mixed, single, row, note], {"G": g})
        self.assertEqual(mixed["references"][0]["id"], "G")
        self.assertEqual([r["id"] for r in row["references"]], ["A", "B"])
        _, sent = classify(program)
        self.assertNotIn("仅限湿态", sent[0]["context"])
        self.assertEqual(sent[1]["context"].count("仅限湿态"), 1)
        self.assertNotIn("漏记", sent[2]["context"])
        row["review_reason"] = "表头有争议"
        viewed = ai.analysis_records(program)
        self.assertTrue(all(x.get("analysis_gap") for x in viewed[:2]))

    def test_named_table_overrides_a_nearer_homonym_and_rejects_wrong_cells(self):
        g, near = self.fixture()
        h, named = self.fixture(table="H", page=2)
        text = source(
            "A",
            "正文",
            "按表 8 的 tHold 执行。",
            section="测量",
            references=[dict(kind="表", id="H", page=2, label="表8")],
        )
        self.bind([text, near, named], {"G": g, "H": h})
        self.assertEqual(text["references"][-1]["id"], "H")
        self.assertNotIn("references", near)
        other = source("B", "正文", "按 tHold 执行。", section="测量")
        g["cells"][4]["text"] = "tHoldOther"
        self.bind([other, near], {"G": g})
        self.assertNotIn("references", other)


if __name__ == "__main__":
    unittest.main()
