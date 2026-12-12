"""Offline regression checks for the V3 model and evidence boundary."""

import copy
import json
import unittest
from unittest.mock import Mock, patch

from reqpilotx_server.application import program_analysis as ai
from reqpilotx_server.adapters.models import program_provider as provider


def item(rid="A", text="传感器输入电压应为 24 V", **extra):
    return dict(id=rid, text=text, kind="正文", page=1, section="", **extra)


def row(rid="A", **extra):
    return dict(id=rid, reason="按原文核查", **extra)


class ModelReplyTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(provider, 'pair_installed', return_value=False))
        self.config = ai.ModelConfig(provider="qwen", model="m", key="test-only")
        post = patch.object(provider.httpx, "post")
        self.http = post.start()
        self.addCleanup(post.stop)
        self.http.return_value.status_code = 200

    def reply(self, content, finish="stop"):
        self.http.return_value.json.return_value = {
            "choices": [{"message": {"content": content}, "finish_reason": finish}]
        }
        return ai.invoke(self.config, "test", {})

    def test_text_blocks_and_fenced_json(self):
        blocks = [
            {"type": "text", "text": '```JSON\n{"ok":'},
            {"type": "text", "text": "true}\n```"},
        ]
        self.assertEqual(self.reply(blocks), {"ok": True})
        self.assertEqual(self.reply('\ufeff{"ok":true}'), {"ok": True})

    def test_reject_incomplete_ambiguous_and_mixed_replies(self):
        for value, finish in [
            ('{"ok":true}', "length"),
            ('{"ok":true}', "content_filter"),
            ('{"rows":[{"id":"B","id":"A"}]}', "stop"),
            ('{"ok":true} other text', "stop"),
            ([{"type": "refusal", "text": '{"ok":true}'}], "stop"),
        ]:
            with (
                self.subTest(value=value, finish=finish),
                self.assertRaises((ValueError, RuntimeError)),
            ):
                self.reply(value, finish)

    def test_transport_errors_are_actionable_without_echoing_private_data(self):
        self.http.return_value.json.return_value = {"error": {"message": "private"}}
        for code, word in ((401, "密钥"), (404, "部署"), (429, "限流"), (503, "稍后")):
            self.http.return_value.status_code = code
            with self.subTest(code=code), self.assertRaises(RuntimeError) as caught:
                ai.invoke(self.config, "test", {})
            self.assertIn(word, str(caught.exception))
            self.assertNotIn("private", str(caught.exception))

    def test_context_length_error_retries_smaller_intact_batches(self):
        error = Mock(status_code=400)
        error.json.return_value = {"error": {"code": "context_length_exceeded"}}
        first, second = Mock(status_code=200), Mock(status_code=200)
        for rid, reply in (("A", first), ("B", second)):
            reply.json.return_value = {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps({"rows": [row(rid, category="功能")]})
                        }
                    }
                ]
            }
        self.http.side_effect = [error, first, second]
        results = {}
        ai.run_analysis(
            {"items": [item(), item("B")]},
            self.config,
            [],
            results,
            lambda x: None,
            lambda *x: None,
        )
        self.assertEqual(set(results), {"A", "B"})
        self.assertEqual(self.http.call_count, 3)


class EvidenceTest(unittest.TestCase):
    def verdict(self, source, quote, *, filename="规范.txt", text=None, status="符合"):
        evidence = {"file": filename, "loc": "正文", "text": text or quote}
        source["evidence"] = {"K1": evidence}
        reply = row(status=status, ref="K1", quote=quote)
        with patch.object(ai, "invoke", return_value={"rows": [reply]}):
            return ai.decision(None, [source], True)["A"]

    def test_positive_requires_relevant_substantive_evidence(self):
        for quote in (
            "传感器输入电压",
            "传感器输入电压为 12 V",
            "传感器输入电压为 24 mV",
            "传感器输入电压 24 V 尚未验证",
            "电机绕组额定值为 24 V",
            "输出电流满足标准要求",
        ):
            with self.subTest(quote=quote):
                result = self.verdict(item(), quote)
                self.assertEqual(result["status"], "证据不足")
        result = self.verdict(item(text="外壳应防止进水"), "屏幕显示正常")
        self.assertEqual(result["status"], "证据不足")

    def test_single_measurement_violating_an_explicit_limit(self):
        for requirement, quote in [
            ("响应时间不得超过 50 ms", "响应时间实测 60 ms"),
            ("响应时间 < 50 ms", "响应时间实测 50 ms"),
            ("绝缘电阻 ≥ 10 MΩ", "实测绝缘电阻为 2 MΩ"),
            ("工作温度 ≤ -20 ℃", "工作温度实测 20 ℃"),
            ("响应时间 ≤ 50 ms", "响应时间要求 ≥ 50 ms"),
            ("绝缘电阻不得低于 10 MΩ", "实测绝缘电阻为 2 MΩ"),
        ]:
            with self.subTest(requirement=requirement):
                result = self.verdict(item(text=requirement), quote)
                self.assertEqual(result["status"], "证据不足")

    def test_distinguish_limits_identifiers_and_disagreement(self):
        for requirement, quote, expected in [
            ("3.4 传感器输入电压应为 24 V", "供电输入电压 24V", "符合"),
            ("响应时间不得超过 50 ms", "响应时间实测 40 ms", "符合"),
            ("响应时间 < 50 ms", "响应时间 < 50 ms", "符合"),
            ("绝缘电阻不得低于 10 MΩ", "实测绝缘电阻为 12 MΩ", "符合"),
            ("传感器输入电压应为 24 V", "传感器输入电压为 12 V", "不符合"),
        ]:
            with self.subTest(requirement=requirement):
                result = self.verdict(item(text=requirement), quote, status=expected)
                self.assertEqual(result["status"], expected)
                self.assertEqual(result["quote"], quote)

    def test_no_cross_item_or_approximate_citations(self):
        ev = {"file": "a.md", "loc": "正文", "text": "传感器输入电压 24 V"}
        a = item(evidence={"K1": ev})
        b = item("B", evidence={"K2": ev})
        rows = [
            row(status="符合", ref="K1", quote="传感器输入电压 24V"),
            row("B", status="符合", ref="K1", quote=ev["text"]),
        ]
        with patch.object(ai, "invoke", return_value={"rows": rows}):
            out = ai.decision(None, [a, b], True)
        for value in out.values():
            self.assertEqual(value["status"], "证据不足")
            self.assertNotIn("citation", value)

    def test_edition_in_section_and_filename_and_undated_source(self):
        request = item()
        request["section"] = "GB/T 1234.2—2024"
        for filename in ("GB_T_1234.2-2020.pdf", "GB_T_1234.2.pdf"):
            with self.subTest(filename=filename):
                result = self.verdict(request, "传感器输入电压 24 V", filename=filename)
                self.assertEqual(result["status"], "证据不足")
                self.assertIn("2024", result["analysis"])
        result = self.verdict(
            request, "传感器输入电压 24 V", filename="GB_T_1234.2-2024.pdf"
        )
        self.assertEqual(result["status"], "符合")

    def test_wrong_year_with_edition_on_both_sides(self):
        request = item(text="遵循 Q/EX J55.2—2024 的耐压测试规范")
        quote = "耐压测试规范执行 Q_EX_J55.2-2021"
        result = self.verdict(request, quote)
        self.assertEqual(result["status"], "证据不足")
        self.assertIn("2021", result["analysis"])
        self.assertEqual(result["quote"], quote)


class BatchTest(unittest.TestCase):
    @patch.object(ai, "invoke")
    def test_exact_string_ids_only(self, invoke):
        for ids in ([1], ["1", "1"], [], [" 1"]):
            invoke.return_value = {"rows": [row(i, category="质量") for i in ids]}
            with self.subTest(ids=ids), self.assertRaises(ValueError):
                ai.decision(None, [item("1")], False)
        with self.assertRaises(ValueError):
            ai.analysis_records({"items": [item(), item()]})

    @patch.object(ai, "invoke")
    def test_recover_omission_without_partial_or_duplicate_writes(self, invoke):
        invoke.side_effect = [
            {"rows": [row("A", category="功能")]},
            {"rows": [row("A", category="质量")]},
            {"rows": [row("B", category="约束")]},
        ]
        results = {}
        ai.run_analysis(
            {"items": [item(), item("B")]},
            None,
            [],
            results,
            lambda x: None,
            lambda *x: None,
        )
        self.assertEqual(results["A"]["category"], "质量")
        self.assertEqual(results["B"]["category"], "约束")

    @patch.object(ai, "invoke", side_effect=AssertionError("no model call expected"))
    def test_uncertain_continuation_holds_parent_and_unmatched_skips_model(
        self, invoke
    ):
        parent = {**item(), "kind": "表"}
        tail = dict(
            parent, id="B", page=2, continuation_of="A", review_reason="核对识别"
        )
        program = {"items": [parent, tail, item("C")]}
        original = copy.deepcopy(program)
        results = {"C": {"category": "质量", "classification": "有效"}}
        kb = [{"file": "a.md", "loc": "正文", "text": "无关说明"}]
        ai.run_analysis(program, None, kb, results, lambda x: None, lambda *x: None)
        self.assertEqual(results["A"]["classification"], "核对识别")
        self.assertEqual(results["A"]["category"], "待判定")
        self.assertNotIn("B", results)
        self.assertEqual(results["C"]["status"], "证据不足")
        self.assertEqual(program, original)


if __name__ == "__main__":
    unittest.main()
