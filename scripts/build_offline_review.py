"""Freeze one completed V3 task as a self-contained, read-only Edge review.

From v3: python3 scripts/build_offline_review.py --task DIR --out review.html
The result includes the entire original PDF, selected Excel and review evidence.
Only distribute it to readers allowed to see all those materials.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import sys
import tempfile
import zipfile
from collections import defaultdict
from pathlib import Path

import pymupdf

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "packages" / "engine" / "src"))

from reqpilotx.application.extraction.program_ocr import render_annotations  # noqa: E402

TEMPLATE = HERE / "templates" / "offline_review.html"


def digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def markdown_records(task, state):
    """Include only task-bound Markdown records. Never execute embedded markup."""
    records = []
    for entry in state.get("knowledge", []):
        key = entry["key"]
        if not key.endswith(".md"):
            continue
        if not re.fullmatch(r"knowledge-\d+\.md", key) or (task / key).is_symlink():
            raise ValueError("知识文件路径无效。")
        raw = (task / key).read_bytes()
        if hashlib.sha256(raw).hexdigest() != entry["sha"]:
            raise ValueError("知识文件与任务指纹不一致。")
        records.append({"name": entry["name"], "text": raw.decode("utf-8")})
    return records


def project_table(table):
    """Keep physical coordinates, including merged and nested cells."""
    return {
        "rows": table["rows"],
        "cols": table["cols"],
        "embedded": len(table.get("embedded", [])),
        "children": [project_table(g) for g in table.get("children", [])],
        "cells": [
            [c["row"], c["col"], c["rs"], c["cs"], c["text"]] for c in table["cells"]
        ],
    }


def snapshot(task):
    state = read(task / "state.json")
    version = state.get("version", "")
    if (
        state["phase"] not in ("ready", "done")
        or not re.fullmatch("[a-f0-9]{32}", version)
        or version not in state["versions"]
    ):
        raise ValueError("请选择已完成拆解或分析并生成版本的任务。")
    program_bytes = (task / "program.json").read_bytes()
    program_sha = hashlib.sha256(program_bytes).hexdigest()
    if state.get("program_sha") and state["program_sha"] != program_sha:
        raise ValueError("拆解内容与任务保存的 SHA-256 不一致。")
    program = json.loads(program_bytes)
    pdf = task / "original.pdf"
    if not digest(pdf) == state["sha"] == program["sha256"]:
        raise ValueError("PDF 与任务或拆解结果的 SHA-256 不一致。")
    excel = task / (version + ".xlsx")
    with zipfile.ZipFile(excel) as book:
        if (
            book.testzip()
            or "xl/workbook.xml" not in book.namelist()
            or state["sha"].encode() not in book.read("docProps/core.xml")
        ):
            raise ValueError("Excel 损坏或原件指纹不一致。")
    record = task / (version + ".json")
    expected = state.get("delivery_hashes", {}).get(version)
    if expected and digest(record) != expected:
        raise ValueError("复核信息与所选版本不一致。")
    delivery = read(record)
    if delivery.get("program_sha", program_sha) not in (None, program_sha):
        raise ValueError("复核信息与本次拆解不一致。")
    if delivery.get("version", version) != version or (
        delivery.get("workbook_sha") and digest(excel) != delivery["workbook_sha"]
    ):
        raise ValueError("工作簿与所选版本不一致。")
    meta, results = delivery["meta"], delivery["results"]
    reviews = delivery.get("reviews", {})
    if (results or meta) and meta.get("snapshot") != program_sha:
        raise ValueError("分类或分析结果与本次拆解不一致。")
    items = program["items"]
    main_ids = {r["id"] for r in items if not r.get("continuation_of")}
    if (
        not items
        or len({r["id"] for r in items}) != len(items)
        or not (results.keys() | reviews.keys()) <= main_ids
        or any((r.get("continuation_of") or r["id"]) not in main_ids for r in items)
        or any(not 1 <= r["page"] <= program["pages"] for r in items)
    ):
        raise ValueError("条目、页码或判断归属无效。")
    # Share the matrix's treatment of incomplete evidence and unclassified rows.
    assessments = {}
    if results:
        from reqpilotx.services.program_matrix import _assessment

        for r in items:
            if r["id"] in main_ids:
                assessments[r["id"]] = _assessment(
                    r, results.get(r["id"], {}), bool(meta.get("kb"))
                )
    fields = (
        "id",
        "kind",
        "text",
        "page",
        "box",
        "section",
        "method",
        "table",
        "rows",
        "row_key",
        "header_from",
        "context",
        "continuation_of",
        "pending_binding",
        "review_reason",
        "label",
    )
    return (
        pdf,
        excel,
        {
            "name": state["name"],
            "sha": state["sha"],
            "version": version,
            "pages": program["pages"],
            "items": [{k: r[k] for k in fields if k in r} for r in items],
            "tables": {k: project_table(g) for k, g in program["tables"].items()},
            "warnings": list(dict.fromkeys((p, msg) for p, msg in program["warnings"])),
            "reviews": reviews,
            "assessments": assessments,
            "model": meta.get("model", ""),
            "analysis_model": meta.get("analysis_model", ""),
            "records": markdown_records(task, state),
        },
    )


def page_assets(out, source, data):
    by_page = defaultdict(list)
    for r in data["items"]:
        by_page[r["page"]].append(r)
    with pymupdf.open(source) as pdf:
        if len(pdf) != data["pages"]:
            raise ValueError("PDF 页数与拆解版本不一致。")
        for n, page in enumerate(pdf, 1):
            bounds = page.rect
            for item in by_page[n]:
                # program.json uses unrotated crop-relative coordinates. The
                # pixmap already includes PDF rotation. Clip in display space.
                rect = (pymupdf.Rect(item["box"]) * page.rotation_matrix) & bounds
                if rect.is_empty:
                    item["area"] = None
                    continue
                item["area"] = [
                    round(100 * x / span, 6)
                    for x, span in zip(
                        (
                            rect.x0 - bounds.x0,
                            rect.y0 - bounds.y0,
                            rect.width,
                            rect.height,
                        ),
                        (bounds.width, bounds.height) * 2,
                    )
                ]
            scale = min(3, 2100 / max(bounds.width, bounds.height))
            pix = page.get_pixmap(
                matrix=pymupdf.Matrix(scale, scale), annots=render_annotations(page)
            )
            image = pix.tobytes("png")
            mime = "png"
            if len(image) > 320_000:
                jpeg = pix.tobytes("jpeg", jpg_quality=92)
                if len(jpeg) < len(image):
                    image, mime = jpeg, "jpeg"
            out.write(f'<script type="application/octet-stream" id="p{n}" ')
            out.write(
                f'data-w="{pix.width}" data-h="{pix.height}">data:image/{mime};base64,'
            )
            out.write(base64.b64encode(image).decode("ascii"))
            out.write("</script>\n")


def file_asset(out, name, path):
    # Chunks avoid decoding a large base64 string all at once on download.
    with path.open("rb") as stream:
        while chunk := stream.read(768 * 1024):
            out.write(f'<script type="application/octet-stream" class="{name}">')
            out.write(base64.b64encode(chunk).decode("ascii"))
            out.write("</script>\n")


def build(task, destination, *, examples=None):
    if destination.suffix.lower() != ".html" or destination.resolve() == TEMPLATE:
        raise ValueError("请选择独立的 .html 输出文件。")
    pdf, excel, data = snapshot(task)
    if examples:
        data["examples"] = []
        for key, label in examples.items():
            (item,) = [r for r in data["items"] if r.get("row_key") == key]
            data["examples"].append({"id": item["id"], "label": f"{key} {label}"})
    template = TEMPLATE.read_text(encoding="utf-8")
    script = template.split("<script>", 1)[1].split("</script>", 1)[0]
    script_hash = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    head, tail = template.replace("__SCRIPT_HASH__", script_hash).split("<!--DATA-->")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        newline="\n",
        dir=destination.parent,
        suffix=".tmp",
        delete=False,
    ) as out:
        temp = Path(out.name)
        try:
            out.write(head)
            page_assets(out, pdf, data)
            file_asset(out, "pdf-part", pdf)
            file_asset(out, "excel-part", excel)
            out.write('<script type="application/json" id="data">')
            # A PDF line or a model reply must never terminate a script tag.
            payload = json.dumps(
                data, ensure_ascii=False, allow_nan=False, separators=(",", ":")
            )
            out.write(payload.replace("<", "\\u003c"))
            out.write("</script>\n")
            out.write(tail)
            out.close()
            temp.replace(destination)
        finally:
            out.close()
            temp.unlink(missing_ok=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="将一个既有的 ReqPilotX V3 任务打包为离线审阅版。"
    )
    parser.add_argument("--task", type=Path, required=True, help="单个任务目录")
    parser.add_argument("--out", type=Path, required=True, help="输出 .html 文件")
    args = parser.parse_args()
    build(args.task, args.out)
    print(f"{args.out}  ({args.out.stat().st_size / 1024**2:.1f} MiB)")
