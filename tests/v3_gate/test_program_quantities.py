"""Independent limits need a review slot even when the model skips them."""

from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import openpyxl
from fastapi import FastAPI
from fastapi.testclient import TestClient
from reqpilotx_server.api.routers import program
from reqpilotx_server.application import program_analysis as ai


def entry(text, **fields):
    return dict({"id": "x", "text": text, "kind": "正文", "page": 1}, **fields)


def classification(text, category="非需求", **fields):
    reply = {"rows": [dict(id="x", category=category, reason="来稿分类")]}
    with patch.object(ai, "invoke", return_value=reply):
        return ai.decision(None, [entry(text, **fields)], False)["x"]


def assess(text, quote, **fields):
    item = entry(
        text,
        evidence={"K1": dict(text=quote, file="evidence.md", loc="正文")},
        **fields,
    )
    reply = {
        "rows": [dict(id="x", status="符合", reason="达到要求", ref="K1", quote=quote)]
    }
    with patch.object(ai, "invoke", return_value=reply):
        return ai.decision(None, [item], True)["x"]


class QuantitativeDecision(TestCase):
    def test_protect_standalone_thresholds_without_a_shall_keyword(self):
        for value in [
            "采样间隔不大于 50 ms。",
            "数据延迟上限为 15 毫秒",
            "在 25 ℃ 下，采样周期不大于 50 ms。",
            "在环境温度低于 5 ℃ 时输出电流小于 80 μA。",
            "When tested at 10 °C, response time < 30 ms",
            "零点误差 ±0.4 °C",
            "反向间隙应为 1.0 至 2.0 mm",
            "零位偏差 ≤ 0.4 mm",
            "脉冲周期 50 ± 3 ms",
            "Response time shall not exceed 30 ms",
            "读数误差不得超过 3 %RH",
            "绝缘电阻至少 5 MΩ",
            "触点应在 10 ms 内闭合",
            "峰值电流 < 12 µA",
        ]:
            with self.subTest(value=value):
                result = classification(value)
                self.assertEqual(result["category"], "质量")
                self.assertIn("量化", result["classification"])
        self.assertEqual(
            classification("响应时间小于 5 ms", "功能")["category"], "功能"
        )
        self.assertEqual(
            classification("供方应在 3 h 内提交报告。", "项目")["category"], "项目"
        )

    def test_numeric_facts_and_context_are_not_independent_limits(self):
        for text in [
            "2.4.1 项目 2019-09",
            "按 ISO 1234-2:2020 执行",
            "图 3 位移 2 mm",
            "标注示例：偏差不大于 2 mm。",
            "上次试验实测偏差 ≤ 1 mm。",
            "在温度低于 5 °C 时，参考附录。",
            "硬件 B3，软件 2.4.0",
            "额定电压 24 V",
            "See table 4.1",
            "3.2 在温度低于 5 °C 时，参考附录。",
            "按修订记录，原阈值为 24 ± 1 V，已取消。",
            "例如，间距应为 20 ± 2 mm。",
        ]:
            with self.subTest(text=text):
                self.assertEqual(
                    classification(text, context="电流不得超过 8 mA")["category"],
                    "非需求",
                )
        self.assertEqual(
            classification("周期 1 ± 0.1 ms", kind="图")["category"], "非需求"
        )

    def test_case_counts_timing_definitions_and_conditioned_behaviour_stay_visible(
        self,
    ):
        for source in (
            "每项试验应使用 3 件样件，逐件判定。",
            "T05 的响应时间从湿度切换开始，计至输出首次达到 55 %RH。",
            "分别施加 9 V 和 16 V，各 5 min。两档电压下均不应出现复位或丢帧。",
            "施加扭矩不大于 4 daNm。",
        ):
            with self.subTest(source=source):
                self.assertEqual(classification(source)["category"], "待判定")

    def test_explicit_violation_is_not_hidden_by_an_extra_condition(self):
        result = assess(
            "T05 | 湿度从 30 %RH 切换至 70 %RH | 响应时间不大于 8.0 s",
            "T05 湿度从 30 %RH 切换至 70 %RH，计至 55 %RH，响应时间 7.6 s、9.4 s、7.8 s。",
            row_key="T05",
        )
        self.assertEqual(result["status"], "证据不足")
        self.assertIn("9.4", result["analysis"])
        self.assertIn("8.0", result["analysis"])

    def test_header_values_do_not_turn_into_facts_or_disappear(self):
        fields = {
            "kind": "表",
            "context": "表头 列1=参数 | 列2=最小值 | 列3=最大值 | 列4=单位\n第1页第2行 列1=间隙 | 列3=8 | 列4=mm",
        }
        self.assertEqual(classification("间隙 | 8 | mm", **fields)["category"], "质量")
        self.assertEqual(
            assess("间隙 | 8 | mm", "间隙实测为 9 mm", **fields)["status"], "证据不足"
        )
        self.assertEqual(
            assess("间隙 | 8 | mm", "间隙实测为 7 mm", **fields)["status"], "符合"
        )

    def test_reject_unsupported_positive_verdict_but_retain_original_citation(self):
        for source, quote in [
            ("响应时间不大于 8.0 s", "响应时间 7.6 s、9.4 s、7.8 s"),
            ("响应时间不大于 8.0 s", "响应时间为 7.6、9.4、7.8 s"),
            ("响应时间不大于 8.0 s", "响应时间为 9.4、7.8 s"),
            ("工作电压 12 V，响应时间≤8.0 s", "工作电压 12 V，响应时间 9.4 s"),
            ("周期 100 ± 5 ms", "周期最小值 97 ms，最大值 106 ms"),
            ("周期 500 ± 25 ms", "周期最小值 97 ms，最大值 103 ms"),
            ("峰值电流应不大于 80 μA", "峰值电流 61 μA、82 μA、68 μA"),
            ("温度范围应覆盖 −20 °C 至 60 °C", "温度范围测试点为 25 °C"),
            ("湿度范围应覆盖 10 %RH 至 90 %RH", "湿度范围 20 %RH 至 90 %RH"),
            ("湿度误差不超过 3 %RH", "湿度误差 1.7 %"),
            ("恢复应在 1.0 s 内完成", "恢复用时 2 s"),
            ("断开 2 s 后接通，应在 1 s 内恢复", "断开 2 s 后接通，恢复耗时未知"),
            ("接通时延 < 40 ms", "接通时延 ≤ 40 ms"),
            ("接通时延不大于 40 ms", "接通时延 ≥ 20 ms"),
            ("温度不低于 -10 ℃", "温度 -15 ℃"),
            ("额定电压为 12 V，备用电压为 5 V", "额定电压 12 V"),
            ("T12 | 响应时间应小于 10 ms", "T13 响应时间为 8 ms"),
            ("采样间隔不大于 50 ms", "采样间隔未记录，50 ms 仅为目标"),
            ("响应时间不得超过 500 毫秒", "响应时间达到 800 毫秒"),
            ("偏差 ±0.5 mm", "偏差 0.55 mm"),
            ("绝对误差不大于 0.5 °C", "测量误差 -2 °C"),
            ("绝对误差小于 0.5 °C", "测量误差 -0.5 °C"),
            ("响应时间 ≤ 0.5 秒", "响应时间 700 ms"),
            ("传感器输出误差不大于 5 %RH", "传感器输出误差 3 %RH 和 9 %RH"),
            ("传感器读数不得大于 3.5", "传感器读数 8.2"),
            ("休眠电流≤80μA", "启动电流 60μA，休眠电流未测"),
            ("电压工作范围为 9 至 16 V", "电压工作范围仅测 12 V"),
            ("电压输入为 12 V，电压输出为 5 V", "电压输入为 5 V，电压输出为 12 V"),
            ("输入为 5 V，输出应小于 10 V", "输入为 7 V，输出为 5 V"),
        ]:
            with self.subTest(source=source, quote=quote):
                result = assess(
                    source,
                    quote,
                    **({"row_key": "T12"} if source.startswith("T12") else {}),
                )
                self.assertEqual(result["status"], "证据不足")
                self.assertEqual(result["quote"], quote)

    def test_supported_readings_keep_the_model_verdict(self):
        for source, quote in [
            ("采样间隔不大于 50 ms", "采样间隔 0.05 s"),
            ("偏差 ±0.5 mm", "偏差 -0.3 mm"),
            ("绝对误差不大于 0.5 °C", "测量误差 -0.5 °C"),
            (
                "电压为 12 V，温度为 25 ℃，湿度为 50 %RH",
                "默认条件为 12 V、25 ℃、50 %RH",
            ),
            ("试验温度应为 25 ± 2 °C", "试验温度 24 ℃"),
            ("峰值电流不大于 80 μA", "峰值电流 61 µA、72 µA、68 µA"),
            ("报文周期应为 100 ± 5 ms", "报文周期最小值为 95 ms，最大值为 105 ms"),
            ("电源输入范围应覆盖 -20 至 60 °C", "电源输入范围 -25 至 65 ℃"),
            ("中心距应为 20 ± 2 mm", "参比中心距 20.1 mm"),
            ("湿度误差不大于 3 %RH", "湿度误差为 1.9 %RH、2.3 %RH、2.1 %RH"),
            (
                "温度 25 ℃，上电启动应在 500 ms 内完成",
                "温度 25 °C，上电启动 410 ms、435 ms、422 ms",
            ),
            ("采样间隔 < 50 ms", "采样间隔 ≤ 49 ms"),
            (
                "温度准确度 | -10 °C、25 °C、50 °C 稳定 10 min | 绝对误差不大于 0.5 °C",
                "温度准确度 -10 °C、25 °C、50 °C 稳定 10 min 后绝对误差 0.32 °C、0.41 °C、0.28 °C",
            ),
        ]:
            with self.subTest(source=source, quote=quote):
                self.assertEqual(assess(source, quote)["status"], "符合")

    def test_two_limit_columns_form_one_interval_and_keep_other_conditions(self):
        fields = {
            "kind": "表",
            "context": "表头 列1=项 | 列2=最小值 | 列3=最大值 | 列4=单位 | 列5=条件",
        }
        row = "间隙 | 3 | 8 | mm | 25 °C"
        self.assertEqual(classification(row, **fields)["category"], "质量")
        self.assertEqual(
            classification("间隙 | 8 | 3 | mm | 25 °C", **fields)["category"],
            "待判定",
        )
        self.assertEqual(
            assess(row, "25 °C，间隙实测为 6 mm", **fields)["status"], "符合"
        )
        for evidence in (
            "25 °C，间隙读数 6 mm、9 mm",
            "30 °C，间隙实测为 6 mm",
            "25 °C，间隙实测为 1 mm",
        ):
            self.assertEqual(assess(row, evidence, **fields)["status"], "证据不足")

    def test_partial_quote_cannot_hide_an_outlier_or_missing_reading_in_same_record(
        self,
    ):
        for tail in ("、9.4 s、7.8 s。", "，样件乙 9.4 s。", "，样件乙未记录。"):
            quote = "响应时间实测 7.6 s"
            item = entry(
                "响应时间≤8 s",
                evidence={"K1": dict(text=quote + tail, file="evidence.md", loc="1")},
            )
            reply = {
                "rows": [
                    dict(id="x", status="符合", reason="已满足", ref="K1", quote=quote)
                ]
            }
            with patch.object(ai, "invoke", return_value=reply):
                self.assertEqual(
                    ai.decision(None, [item], True)["x"]["status"], "证据不足"
                )

    def test_demo_suppressed_fragment_is_reviewed_and_exported(self):
        files = Path(__file__).resolve().parents[2] / "examples/program-v3"
        kb = "提交文件采样间隔实际为 80 ms。"
        assessed = []

        def reply(config, guide, group, analysis):
            if not analysis:
                return {
                    "rows": [
                        dict(id=x["id"], category="非需求", reason="背景")
                        for x in group
                    ]
                }
            assessed.extend(x["id"] for x in group)
            return {
                "rows": [
                    dict(
                        id=x["id"], status="符合", reason="合成测试", ref="K1", quote=kb
                    )
                    for x in group
                ]
            }

        with (
            TemporaryDirectory() as root,
            patch.object(ai, "invoke", side_effect=reply),
        ):
            app = FastAPI()
            app.include_router(program.build(Path(root)))
            client = TestClient(app)
            result = client.post(
                "/api/v3/tasks",
                files={
                    "pdf": ("example.pdf", (files / "Demo-Sensor.pdf").read_bytes()),
                    "knowledge": ("sample.md", kb.encode()),
                },
            )
            url = "/api/v3/tasks/" + result.json()["id"]
            client.post(
                url + "/run",
                json={
                    "provider": "go",
                    "key": "test-only",
                    "model": "deepseek-v4.1-flash",
                },
            )
            output = client.get(url + "/items").json()
            (rid,) = [x["id"] for x in output["items"] if "采样间隔不大于" in x["text"]]
            categories = {
                x.get("row_key") or x.get("label"): output["results"][x["id"]][
                    "category"
                ]
                for x in output["items"]
            }
            for label in ("T01", "T02", "T03", "T04", "T05", "T06", "T07", "4.1"):
                self.assertEqual(categories[label], "质量", label)
            for label in ("3.1", "3.3", "T08"):
                self.assertEqual(categories[label], "待判定", label)
            self.assertEqual(assessed.count(rid), 1)
            self.assertEqual(output["results"][rid]["category"], "质量")
            self.assertEqual(output["results"][rid]["status"], "证据不足")
            wb = openpyxl.load_workbook(BytesIO(client.get(url + "/excel").content))
            row = next(
                row
                for row in wb["原文台账"].iter_rows(min_row=5, values_only=True)
                if row[0] == rid
            )
            self.assertEqual((row[5], row[7]), ("质量", "证据不足"))
            self.assertEqual(output["meta"]["policy"], "program-assessment/5")
