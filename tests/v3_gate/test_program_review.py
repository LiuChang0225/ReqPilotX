"""Synthetic, offline, end-to-end review and version checks."""

import hashlib
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
import openpyxl
import pymupdf
from reqpilotx_server.api.routers import program
from reqpilotx_server.application import program_analysis


class ReviewVersions(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        storage = Path(directory.name)
        app = FastAPI()
        app.include_router(program.build(storage))
        self.client = TestClient(app)
        with pymupdf.open() as source:
            page = source.new_page()
            page.insert_text((45, 65), "1 Interface")
            page.insert_text(
                (45, 110), "The unit shall report a fresh result every 50 ms."
            )
            data = source.tobytes()
        task = self.client.post(
            "/api/v3/tasks", files={"pdf": ("test.pdf", data)}
        ).json()
        self.url = "/api/v3/tasks/" + task["id"]
        self.root = storage / task["id"]
        self.first = self.state()["version"]
        self.items = self.client.get(self.url + "/items").json()["items"]
        self.entry = dict(
            id=self.items[-1]["id"], version=self.first, decision="已核对", note="=1+2"
        )
        self.cfg = {"provider": "qwen", "model": "offline", "key": "synthetic-only"}

    def state(self):
        return self.client.get("/api/v3/tasks").json()[0]

    def save(self, **changes):
        return self.client.post(self.url + "/review", json=self.entry | changes)

    def excel(self, version):
        response = self.client.get(self.url + "/excel", params={"version": version})
        self.assertEqual(response.status_code, 200)
        return response.content

    def test_review_is_versioned_and_flows_into_excel(self):
        original_bytes = self.excel(self.first)
        result = self.save()
        self.assertEqual(result.status_code, 200, result.text)
        second = result.json()["version"]
        self.assertEqual(second, self.state()["version"])
        self.assertNotEqual(self.first, second)
        self.assertEqual(result.json()["items"], self.items)
        self.assertEqual(result.json()["results"], {})
        self.assertEqual(self.excel(self.first), original_bytes)
        first = self.client.get(self.url + "/items?version=" + self.first).json()
        self.assertFalse(first.get("reviews"))
        rid = self.entry["id"]
        wb = openpyxl.load_workbook(BytesIO(self.excel(second)))
        row = next(r for r in wb["原文台账"].iter_rows(min_row=5) if r[0].value == rid)
        self.assertEqual([row[11].value, row[12].value], ["已核对", "=1+2"])
        self.assertEqual(row[12].data_type, "s")
        self.assertEqual(self.save(note="overwrite").status_code, 409)
        self.assertEqual(self.save(version=second).json()["version"], second)
        cleared = self.save(version=second, decision="", note="").json()
        self.assertEqual(cleared["reviews"], {})
        self.assertEqual(len(self.state()["versions"]), 3)
        previous = self.client.get(self.url + "/items?version=" + second).json()
        self.assertEqual(previous["reviews"][rid]["note"], "=1+2")

    def test_model_rerun_does_not_overwrite_manual_review_or_forward_notes(self):
        self.assertEqual(self.save().status_code, 200)

        def answer(cfg, guide, payload, analysis):
            self.assertNotIn("=1+2", json.dumps(payload))
            return {
                "rows": [
                    {"id": r["id"], "category": "质量", "reason": "测试"}
                    for r in payload
                ]
            }

        with patch.object(program_analysis, "invoke", side_effect=answer):
            self.client.post(self.url + "/run", json=self.cfg)
        self.assertEqual(self.state()["phase"], "done")
        output = self.client.get(self.url + "/items").json()
        self.assertEqual(output["reviews"][self.entry["id"]]["decision"], "已核对")
        self.assertTrue(output["results"])

    def test_bad_inputs_and_busy_task_do_not_write(self):
        for changes, code in [
            ({"id": "SRC-787878"}, 404),
            ({"decision": "符合"}, 422),
            ({"note": "a" * 1001}, 422),
            ({"note": "ab\u0000c"}, 422),
        ]:
            self.assertEqual(self.save(**changes).status_code, code)
        with patch.object(program, "_active", {self.root}):
            self.assertEqual(self.save().status_code, 409)
        self.assertEqual(self.state()["versions"], [self.first])

    def test_export_failure_keeps_last_good_version(self):
        before = set(self.root.iterdir())
        with patch.object(program, "write_matrix", side_effect=OSError("private-name")):
            result = self.save()
        self.assertEqual(result.status_code, 500)
        self.assertNotIn("private-name", result.text)
        self.assertEqual(self.state()["versions"], [self.first])
        self.assertEqual(set(self.root.iterdir()), before)
        self.assertEqual(self.save().status_code, 200)

    def test_changed_program_blocks_analysis_before_upload(self):
        path = self.root / "program.json"
        doc = json.loads(path.read_text(encoding="utf-8"))
        doc["items"][0]["text"] = "not the original"
        path.write_text(json.dumps(doc), encoding="utf-8")
        with patch.object(program_analysis, "invoke") as invoke:
            self.client.post(self.url + "/run", json=self.cfg)
        invoke.assert_not_called()
        self.assertEqual(self.state()["phase"], "failed")
        self.assertEqual(self.save().status_code, 409)
        self.assertEqual(self.state()["version"], self.first)
        self.assertEqual(
            hashlib.sha256((self.root / "original.pdf").read_bytes()).hexdigest(),
            self.state()["sha"],
        )
