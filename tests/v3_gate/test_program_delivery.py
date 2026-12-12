"""Synthetic V3 startup and workbook regression. No private files or online calls."""

import asyncio
import errno
import hashlib
import importlib.util
import os
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import openpyxl
import pymupdf
from reqpilotx.services.program_matrix import write_matrix

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "start_program", ROOT / "scripts/start_program.py"
)
launcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launcher)


class LocalStart(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="V3 本机测试 ")
        self.addCleanup(temporary.cleanup)
        self.project = Path(temporary.name)
        self.frontend = self.project / "apps/web/dist"
        (self.frontend / "assets").mkdir(parents=True)
        (self.frontend / "index.html").write_text(
            '<script src="/assets/main.js"></script>'
        )
        (self.frontend / "assets/main.js").write_text("void 0")
        self.storage = self.project / "local-data/program-v3"
        self.storage.mkdir(parents=True)
        env = patch.dict(os.environ, {})
        env.start()
        self.addCleanup(env.stop)
        for key in ("REQPILOT_V3_PORT", "REQPILOT_STORAGE_DIR"):
            os.environ.pop(key, None)

    def test_preflight_and_storage_priority(self):
        self.assertEqual(launcher.settings(self.project), (self.storage, 8263))
        os.environ["REQPILOT_STORAGE_DIR"] = str(self.project / "数据 A")
        self.assertEqual(
            launcher.settings(self.project)[0], self.project / "数据 A/program-v3"
        )
        os.environ["REQPILOT_STORAGE_DIR"] = "relative"
        with self.assertRaisesRegex(SystemExit, "REQPILOT_STORAGE_DIR"):
            launcher.settings(self.project)
        del os.environ["REQPILOT_STORAGE_DIR"]
        (self.frontend / "assets/main.js").unlink()
        (self.frontend / "assets/stale.js").write_text("void 0")
        with self.assertRaisesRegex(SystemExit, "前端"):
            launcher.settings(self.project)
        for port in ("bogus", "0", "-1", "65536", ""):
            os.environ["REQPILOT_V3_PORT"] = port
            with self.assertRaisesRegex(SystemExit, "REQPILOT_V3_PORT"):
                launcher.settings(self.project)

    def test_port_denial_is_not_a_port_collision(self):
        args = SimpleNamespace(no_browser=True, check=True, use_system=True)
        for code, message in [
            (errno.EPERM, "无权监听"),
            (errno.EACCES, "无权监听"),
            (errno.EADDRINUSE, "已被占用"),
            (errno.EADDRNOTAVAIL, "无法监听"),
        ]:
            with patch.object(launcher.socket, "socket") as socket:
                listener = socket.return_value.__enter__.return_value
                listener.bind.side_effect = OSError(code, "local")
                with self.assertRaisesRegex(SystemExit, message):
                    launcher.serve(self.storage, 8264, args)
                listener.listen.assert_not_called()

    @patch.object(launcher.webbrowser, "open")
    @patch.object(launcher, "dependencies")
    def test_busy_port_and_duplicate_launch_never_open_browser(
        self, dependencies, browser
    ):
        args = SimpleNamespace(no_browser=False, check=False, use_system=True)
        with patch.object(launcher.socket, "socket") as socket:
            other = socket.return_value.__enter__.return_value
            other.bind.side_effect = OSError("busy")
            with self.assertRaisesRegex(SystemExit, "端口"):
                launcher.serve(self.storage, 8263, args)
            other.bind.assert_called_once_with(("127.0.0.1", 8263))
        with launcher.exclusive(self.storage / ".v3.lock", "busy"):
            with self.assertRaisesRegex(SystemExit, "已有工作台"):
                launcher.serve(self.storage, 0, args)
        dependencies.assert_not_called()
        browser.assert_not_called()
        # OS releases the lock on process exit, even with the lock file still there.
        with launcher.exclusive(self.storage / ".v3.lock", "busy"):
            pass

    @patch.object(launcher.webbrowser, "open")
    @patch.object(launcher, "dependencies")
    def test_check_does_not_start_server(self, dependencies, browser):
        uvicorn, app = unittest.mock.Mock(), unittest.mock.Mock()
        dependencies.return_value = uvicorn, app
        args = SimpleNamespace(no_browser=False, check=True, use_system=True)
        with patch.object(launcher.socket, "socket"):
            launcher.serve(self.storage, 8263, args)
        app.assert_called_once_with()
        uvicorn.Server.assert_not_called()
        browser.assert_not_called()

    @patch.object(launcher, "socket")
    @patch.object(launcher, "dependencies")
    @patch.object(launcher.threading, "Thread")
    def test_browser_only_opens_after_this_server_starts(self, thread, deps, network):
        args = SimpleNamespace(no_browser=False, check=False, use_system=True)
        listener = network.socket.return_value.__enter__.return_value
        started = False

        class Server:
            def __init__(self, config):
                self.started = False

            async def startup(self, sockets):
                self.started = started

            def run(server, sockets):
                self.assertEqual(sockets, [listener])
                asyncio.run(server.startup(sockets))

        deps.return_value = (
            SimpleNamespace(Server=Server, Config=unittest.mock.Mock()),
            unittest.mock.Mock(),
        )
        with self.assertRaisesRegex(SystemExit, "未能启动"):
            launcher.serve(self.storage, 8384, args)
        thread.assert_not_called()
        started = True
        args.no_browser = True
        launcher.serve(self.storage, 8384, args)
        thread.assert_not_called()
        args.no_browser = False
        launcher.serve(self.storage, 8384, args)
        thread.assert_called_once_with(
            target=launcher.webbrowser.open,
            args=("http://127.0.0.1:8384/v3",),
            daemon=True,
        )
        thread.return_value.start.assert_called_once_with()

    @patch.object(launcher.subprocess, "run")
    def test_offline_preparation_handles_spaces_pin_changes_and_failed_retry(self, run):
        requirements = self.project / "apps/server/requirements-program.txt"
        requirements.parent.mkdir(parents=True)
        requirements.write_text("sample==1\n")
        engine = self.project / "packages/engine/pyproject.toml"
        engine.parent.mkdir(parents=True)
        engine.write_text('[project]\ndependencies = ["engine-dep==1"]\n')
        wheels = self.project / "wheelhouse"
        wheels.mkdir()
        python = Path(launcher.prepare(self.project))
        self.assertEqual(run.call_count, 2)
        args = run.call_args.args[0]
        self.assertIn(str(wheels), args)
        self.assertIn("--no-index", args)
        self.assertIn(str(requirements), args)
        self.assertIn("engine-dep==1", args)
        python.parent.mkdir(exist_ok=True)
        python.touch()
        launcher.prepare(self.project)
        self.assertEqual(run.call_count, 2)
        engine.write_text('[project]\ndependencies = ["engine-dep==2"]\n')
        run.side_effect = subprocess.CalledProcessError(1, [])
        with self.assertRaises(subprocess.CalledProcessError):
            launcher.prepare(self.project)
        run.side_effect = None
        launcher.prepare(self.project)
        self.assertEqual(run.call_count, 4)
        self.assertIn("engine-dep==2", run.call_args.args[0])
        requirements.write_text("sample==2\n")
        launcher.prepare(self.project)
        self.assertEqual(run.call_count, 5)


class MatrixTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.pdf = Path(temporary.name) / "演示 文件.pdf"
        with pymupdf.open() as document:
            document.new_page()
            document.new_page()
            document.save(self.pdf)
        self.main = {
            "page": 1,
            "id": "A",
            "kind": "表",
            "section": "1",
            "box": [0, 0, 130, 60],
            "method": "原生",
            "refs": ["text-1"],
            "text": "=1+2",
            "row_key": "001",
            "context": "工况仅限室温",
        }
        self.tail = dict(
            self.main, page=2, id="B", text="续段", continuation_of="A", row_key=""
        )
        self.program = {
            "sha256": hashlib.sha256(self.pdf.read_bytes()).hexdigest(),
            "pages": 2,
            "items": [self.main, self.tail],
            "tables": {},
            "warnings": [],
        }

    def export(self, decisions=None, meta=None, reviews=None):
        dest = self.pdf.with_suffix(".xlsx")
        write_matrix(
            dest, self.program, self.pdf, self.pdf.name, decisions, meta, reviews
        )
        book = openpyxl.load_workbook(dest)
        self.addCleanup(book.close)
        self.assertEqual(
            book.sheetnames,
            [
                "需求矩阵",
                "交付概览",
                "原文台账",
                "图表原件",
                "原表数据",
                "原文定位",
                "复核清单",
            ],
        )
        for page in book:
            self.assertIn("草稿", page["A2"].value)
            self.assertIn("工程师", page["A2"].value)
        return book

    def test_preliminary_sheet_uses_printed_clauses_and_exact_trace_links(self):
        rows = [
            ("封面", "控制器规范"),
            ("目录", "第 1 章"),
            ("章节", "1.1 工作模式"),
            ("正文", "主要状态如下："),
            ("正文", "a） 运行状态"),
            ("正文", "1) 开启；"),
            ("正文", "2) 输出上限为 15 V。"),
            ("表题", "表 1 参数"),
            ("正文", "b） 休眠状态"),
            ("正文", "a） 仅限下电。"),
            ("正文", "b） 禁止唤醒。"),
        ]
        self.program["items"] = [
            dict(
                self.main,
                kind=kind,
                text=text,
                id=f"SRC-{j}",
                section_path=["1 技术要求", "1.1 工作模式"],
                box=[110 if j in (5, 6, 9, 10) else 90, 100, 410, 118],
                row_key="",
                method="PDF",
                context="",
            )
            for j, (kind, text) in enumerate(rows)
        ]
        self.program["items"][6]["references"] = [
            {"id": "SRC-5", "page": 1, "kind": "正文", "label": "同组前文"}
        ]
        book = self.export(reviews={"SRC-6": {"decision": "待澄清", "note": "=1+2"}})
        sheet = book.active
        self.assertEqual(sheet.title, "需求矩阵")
        self.assertEqual(sheet.max_column, 6)
        self.assertIn("未分类", sheet["A2"].value)
        self.assertIn("预审", sheet["A3"].value)
        self.assertEqual(
            [c.value for c in sheet[4]],
            [
                "条款",
                "待核条款",
                "适用条件与关联参数",
                "工程师决定",
                "回复与措施",
                "原页",
            ],
        )
        self.assertEqual(sheet.freeze_panes, "B5")
        self.assertEqual(sheet["A5"].value, "1.1 a） 2)")
        self.assertEqual(sheet["A5"].hyperlink.location, "'原文台账'!A11")
        self.assertEqual(sheet["B5"].value, "2) 输出上限为 15 V。")
        self.assertEqual(sheet["C5"].value, "a） 运行状态\n1) 开启；")
        self.assertEqual(sheet["D5"].value, "待澄清")
        self.assertEqual(sheet["E5"].data_type, "s")
        self.assertEqual(sheet["F5"].value, "P1")
        self.assertEqual(sheet["F5"].hyperlink.location, "'原文定位'!A11")
        self.assertFalse(any("SRC-" in str(c.value) for row in sheet for c in row))
        self.assertEqual(book["原文台账"].max_row, len(rows) + 4)

    def test_only_classified_requirements_have_one_response_including_continuations(
        self,
    ):
        for key in ("C", "D", "E"):
            self.program["items"].append(dict(self.main, id=key, text=f"other-{key}"))
        book = self.export(
            {
                "A": {
                    "category": "质量",
                    "status": "符合",
                    "analysis": "读数符合限值。",
                    "citation": "样品记录 P1",
                    "quote": "样品读数 7 V",
                },
                "C": {"category": "非需求"},
                "D": {"category": "待判定"},
            },
            {"kb": "demo", "analysis_model": "test"},
        )
        sheet = book.active
        self.assertEqual(sheet.max_column, 7)
        self.assertEqual(sheet.max_row, 5)
        self.assertIn("未分类 2 项", sheet["A3"].value)
        self.assertEqual(sheet["B5"].value, "=1+2\n续段")
        self.assertEqual(sheet["B5"].data_type, "s")
        self.assertEqual(sheet["C5"].value, "工况仅限室温")
        self.assertEqual(sheet["G5"].value, "P1–P2")
        self.assertIn("样品读数 7 V", sheet["D5"].value)
        self.assertIn("质量 · 符合", sheet["D5"].value)
        self.assertIsNone(sheet["E5"].value)
        self.assertIsNone(sheet["F5"].value)
        self.assertEqual(book["原文台账"].max_row, 9)

    def test_no_requirements_never_falls_back_to_unclassified_source_list(self):
        book = self.export({"A": {"category": "非需求"}}, {"model": "fake"})
        self.assertIn("暂无", book.active["A5"].value)
        self.assertIsNone(book.active["B5"].value)
        self.assertEqual(len(book.active.data_validations.dataValidation), 0)

    def test_draft_and_column_alignment(self):
        book = self.export()
        sheet = book["原文台账"]
        self.assertEqual(sheet["E5"].data_type, "s")
        self.assertEqual(sheet["F5"].value, "未分类")
        self.assertEqual(sheet["H5"].value, "未分析")
        self.assertEqual(
            [sheet[f"{col}5"].value for col in "LMNOP"],
            [None, None, "001", "工况仅限室温", None],
        )
        self.assertIsNone(sheet["L6"].value)
        self.assertIsNone(sheet["M6"].value)
        self.assertIsNone(sheet["N6"].value)
        self.assertEqual(sheet["O6"].value, "工况仅限室温")
        self.assertEqual(sheet["P6"].hyperlink.location, "'原文台账'!A5")
        self.assertEqual(book["交付概览"]["B7"].value, 2)
        self.assertEqual(book["交付概览"]["B10"].value, 0)
        self.assertEqual(book["交付概览"]["B11"].value, 0)

    def test_classification_only_is_explicit(self):
        book = self.export({"A": {"category": "约束"}}, {"model": "test"})
        self.assertIn("未使用知识库", book["交付概览"]["A2"].value)
        self.assertEqual(book["原文台账"]["H5"].value, "未分析")
        self.assertEqual(book["原文台账"]["F6"].value, "约束")
        self.assertEqual(book["交付概览"]["B10"].value, 1)
        self.assertEqual(book["交付概览"]["B11"].value, 0)

    def test_reviews_are_text_apply_to_main_items_only_and_count_decisions(self):
        self.main["text"] = "a" * 600
        self.program["items"].append(dict(self.main, id="C", text="{=2+2}"))
        reviews = {
            "A": {"decision": "需修订", "note": "{=1+2}"},
            "C": {"decision": "", "note": "=1+2"},
        }
        book = self.export(reviews=reviews)
        sheet = book["原文台账"]
        self.assertEqual(sheet["L5"].value, "需修订")
        self.assertEqual(sheet["M5"].value, "{=1+2}")
        self.assertEqual(book["复核清单"]["C5"].value, "工程师决定 · 需修订")
        self.assertEqual(book["复核清单"]["D5"].value, "{=1+2}")
        self.assertEqual(book["复核清单"]["D5"].data_type, "s")
        for location in ("M5", "M8", "E8"):
            self.assertEqual(sheet[location].data_type, "s")
        for location in ("L6", "M6", "L7", "M7", "L8"):
            self.assertIsNone(sheet[location].value)
        validation = book["需求矩阵"].data_validations.dataValidation
        self.assertEqual([str(v.sqref) for v in validation], ["D5", "D7"])
        self.assertIn("已核对,需修订,待澄清", validation[0].formula1)
        self.assertEqual(book["交付概览"]["B13"].data_type, "f")
        cached = openpyxl.load_workbook(self.pdf.with_suffix(".xlsx"), data_only=True)
        self.addCleanup(cached.close)
        self.assertEqual(cached["交付概览"]["B13"].value, 1)
        with self.assertRaisesRegex(ValueError, "Unbound"):
            self.export(reviews={"B": reviews["A"]})

    def test_continuation_inherits_evidence_but_is_not_counted_twice(self):
        book = self.export(
            {
                "A": {
                    "category": "约束",
                    "status": "符合",
                    "citation": "示例 · P1",
                    "quote": "工况仅限室温",
                }
            },
            {"kb": "test", "analysis_model": "local"},
        )
        sheet = book["原文台账"]
        self.assertEqual(
            [sheet[f"{col}6"].value for col in "FHJK"],
            ["约束", "符合", "示例 · P1", "工况仅限室温"],
        )
        self.assertEqual(book["交付概览"]["B10"].value, 1)
        self.assertEqual(book["交付概览"]["B11"].value, 1)

    def test_unanchored_positive_and_uncertain_items_are_flagged(self):
        self.program["items"].append(
            dict(self.main, id="C", review_reason="请核对识别结果")
        )
        decisions = {
            "A": {"category": "功能", "status": "符合", "analysis": "不应采信"},
            "C": {"category": "待判定"},
        }
        book = self.export(decisions, {"kb": "test", "analysis_model": "demo"})
        self.assertEqual(decisions["A"]["status"], "符合")
        self.assertEqual(book["原文台账"]["H5"].value, "证据不足")
        self.assertIn("证据不足", book.active["D5"].value)
        self.assertEqual(book["原文台账"]["H7"].value, "待复核")
        self.assertEqual(book["交付概览"]["B12"].value, 1)
        self.assertEqual(book["复核清单"]["C6"].value, "请核对识别结果")
        self.assertEqual(book["复核清单"]["B6"].hyperlink.location, "'原文台账'!A7")


if __name__ == "__main__":
    unittest.main()
