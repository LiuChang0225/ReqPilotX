"""Evidence should be visible only on the correct page, task and saved version."""

import json
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

import pymupdf
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from reqpilotx_server.api.routers import program


class SourceViews(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name)
        app = FastAPI()
        app.include_router(program.build(base))
        self.client = TestClient(app)
        with pymupdf.open() as pdf:
            page = pdf.new_page(width=240, height=420)
            page.insert_text((20, 65), "The sensor shall report every 5 ms.")
            page.insert_text((23, 311), "The indicator shall remain green.")
            page.set_rotation(90)
            pdf.new_page()
            data = pdf.tobytes()
        with patch.object(program, "invoke") as model:
            response = self.client.post(
                "/api/v3/tasks", files={"pdf": ("view.pdf", data)}
            )
        model.assert_not_called()
        self.root = base / response.json()["id"]
        self.url = "/api/v3/tasks/" + self.root.name
        self.state = json.loads((self.root / "state.json").read_text())
        self.doc = json.loads((self.root / "program.json").read_text())
        self.row = next(r for r in self.doc["items"] if "5 ms" in r["text"])
        self.req = {
            "version": self.state["version"],
            "id": self.row["id"],
            "decision": "待澄清",
        }
        self.crop = self.url + "/crop/" + self.row["id"]

    def test_crop_of_rotated_page_preserves_display_orientation(self):
        response = self.client.get(self.crop)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], "image/png")
        self.assertIn("no-store", response.headers["cache-control"])
        img = Image.open(BytesIO(response.content))
        self.assertGreater(img.height, 3 * img.width)
        self.assertLess(img.convert("L").getextrema()[0], 190)
        self.assertEqual(self.client.get(self.url + "/crop/SRC-99999").status_code, 404)
        self.assertEqual(
            self.client.get(
                self.url + "/page/2", params={"item": self.row["id"]}
            ).status_code,
            404,
        )

    def test_absent_pages_and_rule_id_survive_review(self):
        first = self.client.get(self.url + "/items").json()
        reviewed = self.client.post(self.url + "/review", json=self.req).json()
        for contents in (first, reviewed):
            self.assertEqual(contents["excluded"], [[2, "空白页"]])
            self.assertEqual(contents["extraction_version"], self.doc["version"])
            self.assertEqual(contents["items"], self.doc["items"])
        self.assertNotEqual(first["version"], reviewed["version"])

    def test_swapped_workbook_is_not_the_reviewed_version(self):
        version = self.client.post(self.url + "/review", json=self.req).json()[
            "version"
        ]
        previous = self.root / (self.req["version"] + ".xlsx")
        (self.root / (version + ".xlsx")).write_bytes(previous.read_bytes())
        self.assertEqual(
            self.client.get(
                self.url + "/excel", params={"version": version}
            ).status_code,
            409,
        )
        self.assertEqual(
            self.client.get(
                self.url + "/excel", params={"version": self.req["version"]}
            ).content,
            previous.read_bytes(),
        )

    def test_changed_sidecar_is_rejected_before_preview_copy_review_or_model(self):
        f = self.root / (self.state["version"] + ".json")
        v = json.loads(f.read_bytes())
        v["reviews"] = {
            self.row["id"]: {"decision": "已核对", "note": "changed on disk"}
        }
        f.write_text(json.dumps(v))
        for path in ("/items", "/excel"):
            self.assertEqual(self.client.get(self.url + path).status_code, 409)
        self.assertEqual(
            self.client.post(self.url + "/review", json=self.req).status_code, 409
        )
        reply = self.client.post(
            self.url + "/knowledge", files={"knowledge": ("k.md", b"abc")}
        )
        self.assertEqual(reply.status_code, 409)
        with patch.object(program, "run_analysis") as run:
            self.client.post(
                self.url + "/run",
                json={"provider": "qwen", "model": "unit", "key": "fake"},
            )
        run.assert_not_called()

    def test_nested_child_ranges_round_trip_through_original_table(self):
        cell = dict(
            row=0,
            col=0,
            rs=2,
            cs=1,
            text="20",
            source_text="2 0",
            scripts=[dict(kind="superscript", start=1, end=2)],
        )
        grid = dict(cells=[cell], rows=2, cols=1)
        self.doc["tables"]["T01"] = dict(
            grid,
            page=1,
            header_bands=[[1, 1]],
            children=[dict(grid, owner=[0, 0, 2, 1])],
        )
        program.save(self.root / "program.json", self.doc)
        program.update(
            self.root, program_sha=program.file_hash(self.root / "program.json")
        )
        data = self.client.get(self.url + "/tables/T01").json()
        self.assertEqual(data["header_bands"], [[1, 1]])
        child = data["children"][0]
        self.assertEqual(child["cells"][0], cell)
        self.assertEqual(child["owner"], [0, 0, 2, 1])

    def test_all_new_views_reject_replaced_source(self):
        with (self.root / "original.pdf").open("ab") as out:
            out.write(b"changed")
        for view in [
            self.crop,
            self.url + "/page/1",
            self.url + "/source",
            self.url + "/items",
            self.url + "/excel",
        ]:
            self.assertEqual(self.client.get(view).status_code, 409, view)
        response = self.client.post(
            self.url + "/knowledge", files={"knowledge": ("e.md", b"new")}
        )
        self.assertEqual(response.status_code, 409)
