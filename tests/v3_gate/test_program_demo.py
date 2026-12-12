"""Full public synthetic sample, real extraction and simulated provider boundaries."""

import base64
import hashlib
from io import BytesIO
import json
import re
import runpy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import openpyxl
from fastapi import FastAPI
from fastapi.testclient import TestClient
from reqpilotx_server.api.routers import program
from reqpilotx_server.application import program_analysis as analysis


EXAMPLE = Path(__file__).resolve().parents[2] / "examples/program-v3"


offline = runpy.run_path(str(EXAMPLE.parents[1] / "scripts/build_offline_review.py"))


class DemoTest(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        app = FastAPI()
        app.include_router(program.build(root))
        self.client = TestClient(app)
        pdf = EXAMPLE / "Demo-Sensor.pdf"
        kb = EXAMPLE / "Demo-Evidence.md"
        files = {
            "pdf": (pdf.name, pdf.read_bytes(), "application/pdf"),
            "knowledge": (kb.name, kb.read_bytes(), "text/markdown"),
        }
        with patch.object(analysis, "invoke") as invoke:
            job = self.client.post("/api/v3/tasks", files=files).json()["id"]
        invoke.assert_not_called()
        self.url = "/api/v3/tasks/" + job
        self.dir = root / job
        self.program = json.loads((self.dir / "program.json").read_bytes())
        self.key = "standin-no-network"
        self.config = {"key": self.key, "provider": "qwen", "model": "local-simulation"}

    def state(self):
        return self.client.get("/api/v3/tasks").json()[0]

    def test_original_table_keeps_physical_coordinates(self):
        first, last = self.program["tables"]
        for key, continued in ((first, False), (last, True)):
            result = self.client.get(self.url + "/tables/" + key)
            self.assertEqual(result.status_code, 200)
            table = result.json()
            self.assertEqual(table["continues"], continued)
            self.assertEqual(table["cols"], 4)
            raw = self.program["tables"][key]
            self.assertEqual(table["page"], raw["page"])
            self.assertEqual(
                table["cells"],
                [
                    {k: c[k] for k in ("row", "col", "rs", "cs", "text")}
                    for c in raw["cells"]
                ],
            )
        self.assertEqual(
            self.client.get(self.url + "/tables/not-a-grid").status_code, 404
        )

    def test_real_layout_and_cross_page_keys(self):
        items = self.program["items"]
        first, last = self.program["tables"].values()
        self.assertEqual(self.program["pages"], 3)
        self.assertEqual(first["ref"], last["continues"])
        self.assertFalse(self.program["warnings"])
        trials = [x for x in items if x["kind"] == "表"]
        self.assertEqual(
            [x["row_key"] for x in trials], [f"T{i:02}" for i in range(1, 9)]
        )
        self.assertIn("8.0 s", trials[4]["text"])
        self.assertEqual(trials[4]["page"], 2)
        self.assertEqual(trials[5]["page"], 3)
        self.assertTrue(
            any(i["kind"] == "图" and "20 ± 2 mm" in i["text"] for i in items)
        )
        original = self.client.get(self.url + "/excel").content
        wb = openpyxl.load_workbook(BytesIO(original))
        self.assertEqual(
            [r[13].value for r in wb["原文台账"].iter_rows(min_row=5) if r[13].value],
            [r["row_key"] for r in trials],
        )

    def test_offline_review_contains_matching_files_and_escaped_notes(self):
        trial = next(i for i in self.program["items"] if i.get("row_key") == "T05")
        note = "</script><script>untrusted()</script>"
        saved = self.client.post(
            self.url + "/review",
            json={
                "version": self.state()["version"],
                "id": trial["id"],
                "decision": "待澄清",
                "note": note,
            },
        ).json()
        target = self.dir.parent / "review.html"
        offline["build"](
            self.dir, target, examples={"T05": "阶跃响应", "T07": "故障恢复"}
        )
        text = target.read_text(encoding="utf-8")
        self.assertNotIn(note, text)
        script = text.split("<script>", 1)[1].split("</script>")[0]
        self.assertIn(
            "sha256-"
            + base64.b64encode(hashlib.sha256(script.encode()).digest()).decode(),
            text,
        )
        payload = json.loads(
            text.split('<script type="application/json" id="data">')[1].split(
                "</script>"
            )[0]
        )
        self.assertEqual(payload["version"], saved["version"])
        self.assertEqual(payload["reviews"][trial["id"]]["note"], note)
        self.assertEqual(payload["examples"][0]["id"], trial["id"])
        self.assertEqual(len(payload["examples"]), 2)
        self.assertIn("9.4 s", payload["records"][0]["text"])
        self.assertTrue(all(item["area"] for item in payload["items"]))
        self.assertFalse(payload["assessments"])
        for name, route in [("pdf-part", "source"), ("excel-part", "excel")]:
            chunks = re.findall(
                f'<script type="application/octet-stream" class="{name}">(.*?)</script>',
                text,
            )
            self.assertEqual(
                b"".join(base64.b64decode(x, validate=True) for x in chunks),
                self.client.get(self.url + "/" + route).content,
            )

    def test_offline_review_rejects_changed_inputs(self):
        target = self.dir.parent / "review.html"
        for name in ("program.json", "original.pdf", "knowledge-0.md"):
            with self.subTest(name=name):
                path = self.dir / name
                old = path.read_bytes()
                path.write_bytes(old + b" ")
                with self.assertRaises(ValueError):
                    offline["build"](self.dir, target)
                self.assertFalse(target.exists())
                path.write_bytes(old)

    def test_pause_resume_review_and_evidence(self):
        trial = next(i for i in self.program["items"] if i.get("row_key") == "T05")
        revision = self.state()["version"]
        review = {
            "id": trial["id"],
            "decision": "需修订",
            "note": "审阅备注保持本地",
            "version": revision,
        }
        response = self.client.post(self.url + "/review", json=review)
        self.assertEqual(response.status_code, 200)
        reviewed = response.json()["version"]
        old_bytes = self.client.get(self.url + "/excel?version=" + reviewed).content
        classified = []
        query_batches = []

        def reply(config, guide, group, check):
            self.assertNotIn(review["note"], json.dumps(group, ensure_ascii=False))
            rows = []
            query_batches.append(len(group))
            if len(query_batches) == 1:
                self.client.post(self.url + "/stop")
            for r in group:
                if not check:
                    classified.append(r["id"])
                    rows.append(
                        {
                            "id": r["id"],
                            "reason": "合成测试",
                            "category": "质量" if r["id"] == trial["id"] else "待判定",
                        }
                    )
                else:
                    self.assertEqual(r["id"], trial["id"])
                    ref = next(
                        k
                        for k, hit in r["evidence"].items()
                        if "样件 B 为 9.4 s" in hit["text"]
                    )
                    rows.append(
                        {
                            "id": r["id"],
                            "status": "不符合",
                            "reason": "样件超出上限",
                            "ref": ref,
                            "quote": "样件 B 为 9.4 s",
                        }
                    )
            return {"rows": rows}

        with patch.object(analysis, "invoke", side_effect=reply):
            self.client.post(self.url + "/run", json=self.config)
            self.assertEqual(self.state()["phase"], "paused")
            self.assertEqual(len(query_batches), 1)
            self.assertEqual(self.state()["version"], reviewed)
            self.client.post(self.url + "/run", json=self.config)
        self.assertEqual(self.state()["phase"], "done")
        self.assertEqual(len(set(classified)), len(classified))
        output = self.client.get(self.url + "/items").json()
        self.assertEqual(output["items"], self.program["items"])
        self.assertEqual(output["reviews"][trial["id"]]["note"], review["note"])
        self.assertEqual(output["results"][trial["id"]]["status"], "不符合")
        self.assertIn("Demo-Evidence.md", output["results"][trial["id"]]["citation"])
        self.assertEqual(
            old_bytes, self.client.get(self.url + "/excel?version=" + reviewed).content
        )
        wb = openpyxl.load_workbook(
            BytesIO(self.client.get(self.url + "/excel").content)
        )
        main = next(
            r for r in wb["原文台账"].iter_rows(min_row=5) if r[0].value == trial["id"]
        )
        self.assertEqual(
            [main[j].value for j in (7, 11, 12, 13)],
            ["不符合", "需修订", review["note"], "T05"],
        )
        self.assertFalse(
            any(self.key.encode() in p.read_bytes() for p in self.dir.glob("*.json"))
        )

    def test_reextract_copies_only_verified_originals_to_a_fresh_local_task(self):
        initial = self.client.get(self.url + "/items").json()
        initial_book = self.client.get(self.url + "/excel").content
        knowledge = self.state()["knowledge"]
        with patch.object(analysis, "invoke", side_effect=AssertionError("no model")):
            res = self.client.post(self.url + "/reextract")
            self.assertEqual(res.status_code, 200)
            next_task = res.json()
            self.assertNotEqual(next_task["id"], self.dir.name)
            base = "/api/v3/tasks/" + next_task["id"]
            copy = self.client.get(base + "/items").json()
            self.assertEqual(copy["results"], {})
            self.assertEqual(copy["reviews"], {})
            self.assertNotEqual(initial["version"], copy["version"])
            self.assertEqual(next_task["knowledge"], knowledge)
            self.assertEqual(
                (self.dir.parent / next_task["id"] / "knowledge-0.md").read_bytes(),
                (EXAMPLE / "Demo-Evidence.md").read_bytes(),
            )
            self.assertEqual(
                self.client.get(base + "/source").content,
                self.client.get(self.url + "/source").content,
            )
            self.assertEqual(self.client.get(self.url + "/items").json(), initial)
            self.assertEqual(self.client.get(self.url + "/excel").content, initial_book)
            self.assertFalse(copy["outdated_extraction"])
            (self.dir / "knowledge-0.md").write_text("changed")
            self.assertEqual(self.client.post(self.url + "/reextract").status_code, 409)
            self.assertEqual(len(self.client.get("/api/v3/tasks").json()), 2)
