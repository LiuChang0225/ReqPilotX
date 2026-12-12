"""The list in the reading view and the response sheet has one printed hierarchy."""

from copy import deepcopy
import unittest

from reqpilotx.application.extraction.program_list_hierarchy import with_list_hierarchy


def row(key, text, x=90, page=1, **fields):
    return (
        dict(
            id=key,
            text=text,
            box=[x, 100, 410, 120],
            method="PDF",
            kind="正文",
            page=page,
            section_path=["1 试验"],
        )
        | fields
    )


class PrintedListTest(unittest.TestCase):
    def test_same_alphabet_and_numbers_can_be_children(self):
        rows = [
            row("intro", "工作模式如下："),
            row("start", "a） 启动模式", 93),
            row("n1", "1) 上电；", 115),
            row("n2", "2) 初始化。", 115),
            row("run", "b） 运行状态", 93),
            row("a", "a） 检查；", 115),
            row("b", "b） 结束。", 115),
            row("fault", "c） 恢复模式", 91),
            row("c", "c） 恢复。", 115),
            row(
                "aside",
                "（附加条件）",
                135,
                references=[
                    {"label": "所属清单项", "id": "c", "navigation_only": True}
                ],
            ),
            row("outside", "下一段。"),
        ]
        before = deepcopy(rows)
        info = {r["id"]: r.get("list_item") for r in with_list_hierarchy(rows)}
        self.assertEqual(rows, before)
        for key in ("start", "run", "fault"):
            self.assertEqual(info[key]["depth"], 1)
            self.assertEqual(info[key]["parent_id"], "intro")
        self.assertEqual(info["n2"]["path"], ["a）", "2)"])
        self.assertEqual(info["a"]["parent_id"], "run")
        self.assertEqual(info["b"]["path"], ["b）", "b）"])
        self.assertEqual(info["c"]["path"], ["c）", "c）"])
        self.assertEqual(info["aside"]["parent_id"], "c")
        self.assertTrue(info["aside"]["continuation"])
        self.assertIsNone(info["outside"])

    def test_unnumbered_alternative_resumes_across_page_without_inheriting_opposite_condition(
        self,
    ):
        rows = [
            row("intro", "主要状态如下："),
            row("mode", "a） 保持模式\n如果有信号："),
            row("one", "1） 保持输出；", 112),
            row("two", "2） 继续。", 113, 2),
            row("other", "如果没有信号：", 90, 2),
            row(
                "three",
                "3） 退出；",
                112,
                2,
                references=[{"id": "other", "label": "所属状态"}],
            ),
            row("four", "4） 停止输出。", 112, 2),
            row("end", "b） 休眠模式", 91, 2),
        ]
        view = with_list_hierarchy(rows)
        self.assertEqual(view[3]["list_item"]["parent_id"], "mode")
        self.assertEqual(view[4]["list_item"]["parent_id"], "mode")
        for child in view[5:7]:
            self.assertEqual(child["list_item"]["parent_id"], "other")
            self.assertEqual(child["list_item"]["lead_id"], "intro")
        self.assertEqual(view[6]["list_item"]["path"], ["a）", "4）"])
        self.assertEqual(view[-1]["list_item"]["path"], ["b）"])

    def test_do_not_bridge_gaps_or_use_heading_numbers_as_markers(self):
        for following in (
            row("c", "3) 不连续", 115, 2),
            row("c", "2) 隔页", 115, 3),
            row("c", "2) 下一节", 115, section_path=["2 校准"]),
            row("c", "2) 对齐不确定", 103, 2),
            row("c", "2) 复核", 115, review_reason="待定"),
            row("c", "2.1 标定", 115),
            row("c", "1.2 V", 115),
        ):
            items = [row("a", "a) 供电模式"), row("b", "1) 开启", 115), following]
            self.assertNotIn(
                "parent_id", with_list_hierarchy(items)[2].get("list_item", {})
            )

    def test_unnamed_layout_levels_require_two_aligned_children(self):
        rows = [
            row("a", "a） 环境试验"),
            row("b", "1） 振动。", 115),
            row("c", "2） 冲击。", 116),
        ]
        self.assertEqual(
            with_list_hierarchy(rows)[2]["list_item"]["path"], ["a）", "2）"]
        )
        self.assertNotIn("parent_id", with_list_hierarchy(rows[:2])[1]["list_item"])

    def test_division_followed_by_sibling_definitions_then_narrative(self):
        view = with_list_hierarchy(
            [
                row("lead", "设备分为两类：甲和乙。", 70),
                row("a", "a) 甲设备。"),
                row("b", "b) 乙设备。"),
                row("end", "说明。"),
            ]
        )
        self.assertEqual(
            [r["list_item"]["parent_id"] for r in view[1:3]], ["lead", "lead"]
        )
        self.assertNotIn("list_item", view[3])
