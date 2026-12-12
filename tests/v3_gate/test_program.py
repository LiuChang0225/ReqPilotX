"""Private-free regression for the loopback application. No provider is contacted."""

import hashlib
import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import openpyxl
import pymupdf
from fastapi import FastAPI
from fastapi.testclient import TestClient
from reqpilotx.application.extraction.program_items import paragraphs
from reqpilotx_server.api.routers import program
from reqpilotx_server.application import program_analysis as ai
from reqpilotx_server.adapters.models import program_provider as provider


def sample():
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((54, 65), "1 Scope", fontsize=16)
        page.insert_text((54, 110), "The sensor shall support 24 V input.")
        page.insert_text((54, 150), "=1+2")
        page.insert_text((54, 178), "Table 1  Test parameters")
        for y in (195, 225, 255, 285):
            page.draw_line((45, y), (440, y))
        for x in (45, 130, 310, 440):
            page.draw_line((x, 195), (x, 285))
        for i, row in enumerate(
            [
                ("No", "Parameter", "Value"),
                ("1", "Input voltage", "24 V"),
                ("2", "Output", "5 V"),
            ]
        ):
            for x, t in zip((50, 140, 315), row):
                page.insert_text((x, 215 + i * 30), t)
        doc.new_page()
        return doc.tobytes()


class ProgramTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        app = FastAPI()
        app.include_router(program.build(self.root))
        self.client = TestClient(app)
        self.cfg = {
            "key": "fake-test-only",
            "provider": "qwen",
            "model": "m1",
            "analysis_model": "m2",
        }
        self.pdf = sample()

    def start(self, kb=True):
        files = {"pdf": ("example.pdf", self.pdf, "application/pdf")}
        if kb:
            files["knowledge"] = (
                "catalog.txt",
                b"The sensor shall support 24 V input.",
                "text/plain",
            )
        with patch.object(
            ai, "invoke", side_effect=AssertionError("no model in extraction")
        ):
            response = self.client.post("/api/v3/tasks", files=files)
        self.assertEqual(response.status_code, 200, response.text)
        self.job = response.json()["id"]
        self.url = "/api/v3/tasks/" + self.job
        self.assertEqual(self.state()["phase"], "ready", self.state())
        return self.client.get(self.url + "/items").json()

    def state(self):
        return self.client.get("/api/v3/tasks").json()[0]

    def fake(self, cfg, guide, payload, analysis):
        if type(payload) is dict:
            return {"ok": True}
        return {
            "rows": [
                {
                    "id": r["id"],
                    "status": "符合",
                    "reason": "valid evidence",
                    "ref": "K1",
                    "quote": "support 24 V input",
                }
                if analysis
                else {
                    "id": r["id"],
                    "category": "质量" if "sensor" in r["text"] else "非需求",
                    "reason": "source",
                }
                for r in payload
            ]
        }

    def test_local_delivery_and_analysis(self):
        original = self.start()
        first = self.state()["version"]
        rows = original["items"]
        self.assertEqual(self.state()["sha"], hashlib.sha256(self.pdf).hexdigest())
        self.assertEqual(self.client.get(self.url + "/source").content, self.pdf)
        self.assertEqual(len([r for r in rows if r["kind"] == "表"]), 2)
        self.assertFalse(any(r["page"] == 2 for r in rows))
        self.assertEqual(
            self.client.get(self.url + "/page/1?item=" + rows[0]["id"]).headers[
                "content-type"
            ],
            "image/png",
        )
        with patch.object(ai, "invoke", side_effect=self.fake):
            with patch.object(program, "invoke", side_effect=self.fake):
                self.assertEqual(
                    self.client.post("/api/v3/test", json=self.cfg).status_code, 200
                )
            self.client.post(self.url + "/run", json=self.cfg)
        self.assertEqual(self.state()["phase"], "done", self.state())
        updated = self.client.get(self.url + "/items").json()
        self.assertEqual(updated["items"], rows)
        self.assertEqual(len(updated["results"]), len(rows))
        self.assertEqual(
            len(
                [
                    v
                    for v in updated["results"].values()
                    if v.get("citation") == "catalog.txt · 正文"
                ]
            ),
            1,
        )
        self.assertEqual(
            self.client.get(self.url + "/items?version=" + first).json(), original
        )
        self.assertEqual(
            self.client.get(self.url + "/items?version=not-a-revision").status_code, 404
        )
        wb = openpyxl.load_workbook(
            BytesIO(self.client.get(self.url + "/excel").content)
        )
        self.assertEqual(len(wb.sheetnames), 7)
        self.assertEqual(wb.active.title, "需求矩阵")
        self.assertEqual(wb["交付概览"]["B7"].value, len(rows))
        self.assertTrue(
            any(
                r[4].value == "=1+2" and r[4].data_type == "s"
                for r in wb["原文台账"].iter_rows(min_row=5)
            )
        )
        self.assertEqual(wb["原文台账"].freeze_panes, "C5")
        self.assertTrue(wb["原文台账"]["A5"].hyperlink.location)
        self.assertTrue(wb["图表原件"]._images)
        self.assertTrue(
            all(
                b"fake-test-only" not in p.read_bytes()
                for p in self.root.rglob("*")
                if p.is_file()
            )
        )
        with patch.object(
            ai,
            "invoke",
            side_effect=AssertionError("completed work must not be submitted twice"),
        ):
            self.client.post(self.url + "/run", json=self.cfg)
        self.assertEqual(self.state()["phase"], "done")

    def test_replacing_knowledge_invalidates_verdict_but_keeps_classification(self):
        self.start()
        with patch.object(ai, "invoke", side_effect=self.fake):
            self.client.post(self.url + "/run", json=self.cfg)
        new = self.client.post(
            self.url + "/knowledge",
            files={"knowledge": ("new.txt", b"New sensor shall support 12 V input.")},
        ).json()
        url = "/api/v3/tasks/" + new["id"]

        def assess(cfg, guide, payload, analysis):
            self.assertTrue(analysis)
            return self.fake(cfg, guide, payload, analysis)

        with patch.object(ai, "invoke", side_effect=assess) as mock:
            self.client.post(url + "/run", json=self.cfg)
            self.assertEqual(mock.call_count, 1)
        results = self.client.get(url + "/items").json()["results"]
        self.assertEqual(
            [r["status"] for r in results.values() if "status" in r], ["证据不足"]
        )
        self.assertFalse(any("citation" in r for r in results.values()))

    def test_annotation_and_bullet_handling(self):
        from reqpilotx.application.extraction.program_ocr import render_annotations

        with pymupdf.open() as doc:
            page = doc.new_page()
            page.add_text_annot((30, 40), "Sticky note")
            self.assertFalse(render_annotations(page))
            page.add_highlight_annot(pymupdf.Rect(20, 30, 100, 60))
            self.assertTrue(render_annotations(page))
        lines = [
            {"text": "•", "box": [40, 30, 49, 42], "ref": "a"},
            {"text": "Condition", "box": [58, 31, 110, 42], "ref": "b"},
        ]
        self.assertEqual(paragraphs(lines, 500)[0]["text"], "• Condition")

    def test_failure_recovery(self):
        self.start(False)
        with patch.object(ai, "invoke", side_effect=RuntimeError("private text")):
            self.client.post(self.url + "/run", json=self.cfg)
        self.assertEqual(self.state()["phase"], "failed")
        self.assertNotIn("private text", self.state()["message"])
        self.assertEqual(self.client.get(self.url + "/excel").status_code, 200)
        with patch.object(ai, "invoke", side_effect=self.fake):
            self.client.post(self.url + "/run", json=self.cfg)
        self.assertEqual(self.state()["phase"], "done")
        self.assertFalse(
            any(
                "status" in v
                for v in self.client.get(self.url + "/items").json()["results"].values()
            )
        )

    def test_reject_wrong_ids_and_unverified_citations(self):
        pack = [{"id": "A", "evidence": {"K1": {"text": "valid source only"}}}]
        with (
            patch.object(ai, "invoke", return_value={"rows": [{"id": "B"}]}),
            self.assertRaises(ValueError),
        ):
            ai.decision(None, pack, False)
        with patch.object(
            ai,
            "invoke",
            return_value={
                "rows": [
                    {
                        "id": "A",
                        "status": "符合",
                        "reason": "fake",
                        "quote": "unsupported",
                        "ref": "K1",
                    }
                ]
            },
        ):
            self.assertEqual(ai.decision(None, pack, True)["A"]["status"], "证据不足")
        self.assertEqual(
            self.client.post(
                "/api/v3/test", json={**self.cfg, "provider": "unknown"}
            ).status_code,
            422,
        )

    def test_knowledge_revision(self):
        original = self.start(False)
        copy = self.client.post(
            self.url + "/knowledge", files={"knowledge": ("kb.md", b"24 V sensor test")}
        ).json()
        self.assertNotEqual(copy["id"], self.job)
        self.assertEqual(len(copy["knowledge"]), 1)
        new = "/api/v3/tasks/" + copy["id"]
        self.assertEqual(self.client.get(new + "/items").json(), original)
        self.assertEqual(self.client.get(new + "/source").content, self.pdf)
        self.assertEqual(self.client.get(self.url + "/items").json(), original)

    @patch.object(provider, "pair_installed", return_value=False)
    def test_model_transport_without_network(self, installed):
        class Stub:
            status_code = 200

            def json(self):
                return {"choices": [{"message": {"content": '{"ok":true}'}}]}

        with patch.object(provider.httpx, "post", return_value=Stub()) as mock:
            self.assertEqual(
                self.client.post("/api/v3/test", json=self.cfg).status_code, 200
            )
            self.assertEqual(
                [call.kwargs["json"]["model"] for call in mock.call_args_list],
                ["m1", "m2"],
            )
            self.assertFalse(mock.call_args_list[0].kwargs["follow_redirects"])
            self.assertNotIn(
                "fake-test-only", str(mock.call_args_list[0].kwargs["json"])
            )

    def test_list_ownership(self):
        def line(text, x, y):
            return {"text": text, "ref": str(x) + str(y), "box": [x, y, x + 10, y + 10]}

        result = paragraphs(
            [
                line("a)", 10, 10),
                line("First", 35, 10),
                line("b)", 10, 30),
                line("Second", 35, 30),
            ],
            500,
        )
        self.assertEqual([r["text"] for r in result], ["a) First", "b) Second"])


if __name__ == "__main__":
    unittest.main()
