"""Coordinate projection and recovery of a clause swallowed by a caption node."""

from unittest import TestCase

from reqpilotx.application.extraction.program_items import _page_records
from reqpilotx.application.extraction.program_sections import Outline
import test_program_mac_acceptance as fixtures


class ReviewProjection(TestCase):
    uploaded = fixtures.SourceAnchors.uploaded

    def test_clickable_regions_remain_separate_and_match_the_rotated_raster(self):
        import pymupdf

        for angle in (0, 90, 180, 270):
            client, url, rows, pdf = self.uploaded(angle)
            data = client.get(url + "/items").json()
            with pymupdf.open(stream=pdf) as source:
                page = source[0]
                for row in rows:
                    self.assertNotIn("regions", row)
                    parts = row.get("parts") or [row["box"]]
                    areas = data["regions"][row["id"]]
                    self.assertEqual(len(areas), len(parts))
                    for part, area in zip(parts, areas, strict=True):
                        rect = (pymupdf.Rect(part) * page.rotation_matrix) & page.rect
                        expected = (rect.x0, rect.y0, rect.width, rect.height)
                        for actual, value, scale in zip(
                            area,
                            expected,
                            (page.rect.width, page.rect.height) * 2,
                            strict=True,
                        ):
                            self.assertAlmostEqual(
                                actual, 100 * value / scale, places=5
                            )
            updated = client.post(
                url + "/review",
                json={
                    "version": data["version"],
                    "id": rows[0]["id"],
                    "decision": "已核对",
                },
            ).json()
            self.assertEqual(updated["regions"], data["regions"])

    def test_clause_in_a_caption_block_needs_a_contiguous_sibling_and_obligation(self):
        def under_caption(text, ref="block"):
            outline = Outline()
            outline.assign(dict(kind="章节", label="6", text="6 Controls"))
            outline.assign(dict(kind="正文", label="6.2", text="6.2 Item"))
            rows = [
                dict(
                    kind="图",
                    caption="Figure 5",
                    text="Figure 5",
                    box=[0, 0, 20, 30],
                    refs=["block"],
                ),
                dict(kind="正文", text=text, box=[0, 35, 150, 50], refs=[ref]),
            ]
            return list(_page_records(rows, outline, None, display_layout=False))[-1]

        self.assertEqual(
            under_caption("6.3  Change requests must be logged.")["section_path"],
            ["6 Controls", "6.3"],
        )
        self.assertEqual(under_caption("6.3  更改后应保留记录。")["label"], "6.3")
        for sample in (
            "6.3 mm shall be maintained.",
            "6.5  更改后应保留记录。",
            "6.3  另见示例",
        ):
            self.assertFalse(under_caption(sample).get("label"))
        self.assertFalse(
            under_caption("6.3  更改后应保留记录。", ref="other").get("label")
        )

    def test_real_checklist_requires_both_content_hashes_and_matching_positions(self):
        from pathlib import Path
        import json
        import hashlib
        import runpy

        client, url, rows, _ = self.uploaded(0)
        doc = json.loads((self.task / "program.json").read_bytes())
        report = self.task.parent / "accuracy.json"
        canonical = json.dumps(
            doc, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )
        check = dict(
            id="R1",
            page=1,
            source_ids=[rows[0]["id"]],
            type="requirement",
            status="partial",
            section="1",
            tags=["归属"],
            reason="待核对",
        )
        audit = dict(
            sha256=doc["sha256"],
            snapshot=hashlib.sha256(canonical.encode()).hexdigest(),
            pages=doc["pages"],
            version=doc["version"],
            checks=[check],
            summary={},
        )

        def fetch(**overrides):
            report.write_text(json.dumps({"documents": [{**audit, **overrides}]}))
            return client.get(url + "/items").json()["accuracy"]

        self.assertEqual(fetch(), audit)
        for stale in (
            dict(snapshot="stale"),
            dict(sha256="wrong"),
            dict(version="old"),
            dict(checked=False),
            dict(checks=[dict(check, tags=None)]),
            dict(checks=[dict(check, page=2)]),
            dict(checks=[dict(check, source_ids=["lost"])]),
        ):
            self.assertIsNone(fetch(**stale))
        report.write_text("{")
        self.assertIsNone(client.get(url + "/items").json()["accuracy"])
        report.unlink()
        builder = runpy.run_path(
            str(
                Path(__file__).resolve().parents[2]
                / "scripts/build_program_snapshot.py"
            )
        )
        packed = builder["snapshot"](self.task.parent, [self.task.name])
        self.assertTrue(packed["records"]["/api/v3/tasks"][0]["offline"])
        self.assertEqual(packed["assets"][url + "/source"][0], "application/pdf")
        self.assertEqual(packed["assets"][url + "/page/1"][0], "image/png")
        self.assertFalse(
            any("?" in name for name in packed["assets"] if "/page/" in name)
        )

    def test_private_excerpt_requires_an_independently_locked_checklist(self):
        import hashlib
        import json
        from pathlib import Path
        import runpy
        from tempfile import TemporaryDirectory

        attach = runpy.run_path(
            str(
                Path(__file__).resolve().parents[2] / "scripts/prepare_program_audit.py"
            )
        )["attach_evidence"]
        with TemporaryDirectory() as folder:
            r = Path(folder) / "refs.json"
            suite = Path(folder) / "cases.json"
            r.write_text(
                json.dumps([dict(id="A", source="Example only", sha256="pdf")])
            )
            digest = hashlib.sha256(r.read_bytes()).hexdigest()
            suite.write_text(
                json.dumps(
                    dict(cases=[dict(reference=r.name, reference_sha256=digest)])
                )
            )
            document = dict(
                reference_sha256=digest,
                sha256="pdf",
                checks=[dict(id="A"), dict(id="S")],
                summary=dict(expected=1),
            )
            data = dict(documents=[document])
            attach(data, [suite])
            self.assertEqual(document["checks"][0]["excerpt"], "Example only")
            self.assertNotIn("excerpt", document["checks"][1])
            document["sha256"] = "different"
            with self.assertRaisesRegex(ValueError, "原件"):
                attach(data, [suite])
            r.write_text("[]")
            with self.assertRaisesRegex(ValueError, "指纹"):
                attach(data, [suite])
